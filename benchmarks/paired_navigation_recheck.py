"""Recheck navigation tails on verified, retained v0.21/v0.23 fixtures."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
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
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        sample = host()
        consecutive = consecutive + 1 if cool(sample) and sample["load"][0] <= 4 else 0
        if consecutive == 2:
            return sample
        time.sleep(10)
    raise RuntimeError("host never reached the predeclared cool, low-load condition")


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
    raw = {v: [r["sample"][key + "_ms"] for r in samples[v]] for v in VERSIONS}
    p95 = {v: p.percentile(raw[v], 95) for v in VERSIONS}
    ratio = p95["v023"] / p95["v021"]
    identities = all(r["sample"].get(key + "_identity") is True for s in samples.values() for r in s)
    stable = all(cool(r[t]) for s in samples.values() for r in s for t in ("before", "after"))
    return {
        "raw": raw, "p95": p95, "ratio": ratio, "limit": RATIO_MAX,
        "identity": identities, "cool_before_and_after": stable,
        "verdict": "PASS" if ratio <= RATIO_MAX and stable and identities else "FAIL",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prior", type=Path, help="source-bound paired-tail receipt")
    parser.add_argument("output", type=Path, help="new output directory")
    parser.add_argument("--size", type=int, choices=(100000, 974153), required=True)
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
    args.output.mkdir(parents=True, exist_ok=False)
    records = {v: [] for v in VERSIONS}
    receipt = {
        "prior_receipt_sha256": digest(args.prior),
        "fixture_revisions": prior["revisions"], "fixtures": fixtures,
        "size": args.size, "records": records,
    }
    with sync_playwright() as playwright, contextlib.ExitStack() as resources:
        urls = {v: resources.enter_context(serve(d)) for v, d in directories.items()}
        oracles = {v: p._load_source_oracle(d) for v, d in directories.items()}
        for pair in range(REPEATS):
            for v in VERSIONS[::1 if pair % 2 == 0 else -1]:
                before = wait_host()
                with contextlib.closing(p._launch_browser(playwright)) as browser:
                    engine = browser.version
                    if receipt.setdefault("browser_version", engine) != engine:
                        raise RuntimeError("mixed Chromium versions")
                    with contextlib.closing(browser.new_context(
                        viewport={"width": 1000, "height": 500},
                    )) as context:
                        sample = p._measure_interaction(
                            context.new_page(), urls[v], p._BROWSER_TIMEOUT_MS, oracles[v]
                        )
                row = {"pair": pair + 1, "sample": sample, "before": before, "after": host()}
                records[v].append(row)
                with (args.output / f"{pair + 1}-{v}.json").open("x") as file:
                    json.dump(row, file, indent=2, allow_nan=False)
                print(args.size, pair + 1, v, sample["post_pan_pick_ms"],
                      sample["post_zoom_pick_ms"], row["after"]["limits"], flush=True)
    receipt["metrics"] = {phase: metric(records, phase) for phase in ("pan", "zoom")}
    with (args.output / "receipt.json").open("x") as file:
        json.dump(receipt, file, indent=2, allow_nan=False)
    print(json.dumps(receipt["metrics"], indent=2), flush=True)
    return 0 if all(m["verdict"] == "PASS" for m in receipt["metrics"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
