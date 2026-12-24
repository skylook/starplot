"""Recheck navigation tails on verified, retained v0.21/v0.23 fixtures."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from benchmarks import interactive_scene_pipeline as p
from starplot.cli import create_server

VERSIONS = ("v021", "v023")
FIELDS = ("scene_hash", "arrow_payload_bytes", "oracle_sha256", "oracle_json_sha256")
FIXTURE_FILES = {
    "native.html": "html_sha256",
    "native.scene/manifest.json": "manifest_sha256",
    "source-oracle.npz": "oracle_sha256",
    "source-oracle.json": "oracle_json_sha256",
}
REPEATS = 5
RATIO_MAX = 1.2


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def host():
    info = subprocess.check_output(["pmset", "-g", "therm"], text=True)
    limits = {
        key: int(n)
        for key, n in re.findall(r"(CPU_(?:Speed_Limit|Scheduler_Limit))\s*=\s*(\d+)", info)
    }
    return {"thermal": info, "limits": limits, "load": os.getloadavg()}


def cool(sample):
    return sample["limits"] == {"CPU_Speed_Limit": 100, "CPU_Scheduler_Limit": 100}


def wait_host():
    consecutive = 0
    previous = None
    while True:
        sample = host()
        consecutive = consecutive + 1 if cool(sample) and sample["load"][0] <= 4 else 0
        if consecutive == 2:
            sample["previous"] = previous
            return sample
        previous = sample
        time.sleep(10)


def publish(path, data):
    """Atomically publish a complete record without replacing an earlier one."""
    import tempfile

    with tempfile.NamedTemporaryFile("w", dir=path.parent) as temp:
        json.dump(data, temp, indent=2, allow_nan=False)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path)


def run_pairs(output, plan, measure, resume=False, warmup=None, cooldown=0):
    if type(cooldown) is not int or cooldown < 0:
        raise ValueError("invalid cooldown")
    order = [(i + 1, v) for i in range(REPEATS)
             for v in VERSIONS[::1 if i % 2 == 0 else -1]]
    env = p._environment({"engine": "chromium", "engine_version": plan.get("browser_version", "none")})
    env.pop("captured_at_utc", None)
    binding = json.loads(json.dumps({
        "plan": plan, "environment": env, "order": order, "cooldown_seconds": cooldown,
        "drivers": {name: digest(Path(__file__).with_name(name)) for name in (
            "paired_navigation_recheck.py", "interactive_scene_pipeline.py", "interactive_early_input.py")},
    }, allow_nan=False))
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with Path(__file__).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = output / "plan.json"
        if resume:
            if json.loads(path.read_text()) != binding:
                raise ValueError("pairing plan drift")
        else:
            publish(path, binding)
        fingerprint = digest(path)
        records = {v: [] for v in VERSIONS}
        files = [output / f"{i}-{v}.json" for i, v in order]
        retained = set(output.glob("[0-9]*-v*.json"))
        if retained != set(files[:len(retained)]) or (output / "receipt.json").exists():
            raise ValueError("duplicate, missing or finalized records")
        for index, (pair, version) in enumerate(order):
            file = files[index]
            if file in retained:
                row = json.loads(file.read_text())
                if (row["pair"], row["version"], row["binding"]) != (pair, version, fingerprint):
                    raise ValueError("invalid resumed sample")
            else:
                if warmup is not None:
                    wait_host()
                    warmup()
                    warmup = None
                if cooldown:
                    time.sleep(cooldown)
                before = wait_host()
                sample = measure(version)
                row = dict(pair=pair, version=version, binding=fingerprint,
                           before=before, after=host(), sample=sample)
                publish(file, row)
                print(file.name, row["after"]["limits"], flush=True)
            if not all(cool(t) and t["load"][0] <= 4 for t in
                       (row["before"], row["before"]["previous"])):
                raise ValueError("invalid preflight")
            records[version].append(row)
        return records


@contextlib.contextmanager
def serve(directory):
    server = create_server(directory, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/native.html"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def metric(samples, phase):
    key = f"post_{phase}_pick"
    for version in VERSIONS:
        if [r["pair"] for r in samples[version]] != list(range(1, REPEATS + 1)):
            raise ValueError("missing or duplicate pair")
    raw = {v: [r["sample"][key + "_ms"] for r in samples[v]] for v in VERSIONS}
    if any(type(n) not in (int, float) or not math.isfinite(n) or n <= 0
           for series in raw.values() for n in series):
        raise ValueError("invalid navigation time")
    p95 = {v: p.percentile(raw[v], 95) for v in VERSIONS}
    ratio = p95["v023"] / p95["v021"]
    identities = all(r["sample"].get(key + "_identity") is True for s in samples.values() for r in s)
    stable = all(cool(r[t]) for s in samples.values() for r in s for t in ("before", "after"))
    return {
        "raw": raw, "p95": p95, "ratio": ratio, "limit": RATIO_MAX,
        "identity": identities, "cool_before_and_after": stable,
        "verdict": "PASS" if ratio <= RATIO_MAX and stable and identities
        and p95["v023"] <= p.PERFORMANCE_GATES["native_post_navigation_pick_p95_ms_max"] else "FAIL",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prior", type=Path, help="source-bound paired-tail receipt")
    parser.add_argument("output", type=Path, help="new output directory")
    parser.add_argument("--size", type=int, choices=(100000, 974153), required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--direct-read", action="store_true",
                        help="fetch already-emitted events without an extra polling RPC")
    parser.add_argument("--cooldown", type=int, default=0,
                        help="additional idle seconds before every preflight")
    args = parser.parse_args()
    prior = json.loads(args.prior.read_text())
    fixtures = prior["fixture_receipts"][str(args.size)]
    directories = {v: Path(fixtures[v]["directory"]) for v in VERSIONS}
    for field in FIELDS:
        if fixtures["v021"][field] != fixtures["v023"][field]:
            parser.error(f"fixture mismatch: {field}")
    for version, directory in directories.items():
        for name, field in FIXTURE_FILES.items():
            if digest(directory / name) != fixtures[version][field]:
                parser.error(f"fixture changed: {directory / name}")
    receipt = {
        "prior_receipt_sha256": digest(args.prior),
        "fixture_revisions": prior["revisions"], "fixtures": fixtures,
        "size": args.size, "viewport": {"width": 1000, "height": 500},
        "assets": {v: {str(f.relative_to(d)): digest(f) for f in sorted((d / "native.scene").rglob("*"))
                       if f.is_file()} for v, d in directories.items()},
    }
    if args.direct_read:
        receipt["event_transport"] = "direct-read-with-wait-fallback-v1"
    with sync_playwright() as playwright, contextlib.ExitStack() as resources:
        urls = {v: resources.enter_context(serve(d)) for v, d in directories.items()}
        oracles = {v: p._load_source_oracle(d) for v, d in directories.items()}
        with contextlib.closing(p._launch_browser(playwright)) as browser:
            receipt["browser_version"] = browser.version

        def measure(v):
            with contextlib.closing(p._launch_browser(playwright)) as browser:
                if browser.version != receipt["browser_version"]:
                    raise RuntimeError("mixed Chromium versions")
                with contextlib.closing(browser.new_context(viewport=receipt["viewport"])) as context:
                    return p._measure_interaction(
                        context.new_page(), urls[v], p._BROWSER_TIMEOUT_MS, oracles[v],
                        direct_read=args.direct_read,
                    )

        records = run_pairs(args.output, receipt, measure, args.resume, cooldown=args.cooldown)
        receipt["records"] = records
    receipt["metrics"] = {phase: metric(records, phase) for phase in ("pan", "zoom")}
    publish(args.output / "receipt.json", receipt)
    print(json.dumps(receipt["metrics"], indent=2), flush=True)
    return 0 if all(m["verdict"] == "PASS" for m in receipt["metrics"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
