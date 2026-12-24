"""Recheck 10k early-input medians using real target-layer readiness."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from benchmarks import interactive_scene_pipeline as pipeline
from benchmarks.interactive_early_input import (
    evaluate_target_layer_input,
    measure_early_input,
)
from benchmarks.paired_navigation_recheck import (
    RATIO_MAX,
    REPEATS,
    VERSIONS,
    cool,
    digest,
    publish,
    run_pairs,
    serve,
)


def revision(root, ref):
    return subprocess.check_output(["git", "rev-parse", ref], cwd=root, text=True).strip()


def export(root, output, prior):
    prior_data = json.loads(prior.read_text())
    source = prior_data["provenance"]["source"]
    if prior_data["point_count"] != 10000 or source["tracked_dirty"] is not False:
        raise ValueError("expected a clean 10k baseline receipt")
    tree = revision(root, "HEAD:src")
    # Allow the two independently scoped v0.23 product follow-ups only. Their
    # exact Scene and Oracle must still equal the archived 10k proof.
    allowed = {revision(root, source["git_revision"] + ":src")}
    if prior_data["environment"]["starplot"] == "0.23.1":
        allowed.add(revision(root, "2c3d69b:src"))
    if tree not in allowed:
        raise ValueError("unbound product revision")
    if subprocess.check_output(["git", "status", "--porcelain", "--", "src"], cwd=root):
        raise ValueError("product sources are dirty")
    output.mkdir()
    metadata = json.loads(subprocess.check_output(
        [sys.executable, str(root / "benchmarks/interactive_scene_pipeline.py"),
         "--native-fixture-worker", "--browser-fixture-output", str(output), "--points", "10000"],
        cwd=root, text=True, timeout=180,
        env={**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONDONTWRITEBYTECODE": "1",
             "STARPLOT_DATA_PATH": str(root)},
    ))
    native = prior_data["native_pipeline"]
    oracle = pipeline._retain_source_oracle(output, None)["sha256"]
    if (metadata["scene_hash"], metadata["arrow_payload_bytes"], oracle) != (
        native["browser"]["scene_hash"], native["arrow_payload_bytes"],
        native["browser"]["source_oracle_provenance"]["sha256"],
    ):
        raise ValueError("10k fixture does not reproduce the archived scene, payload and oracle")
    return {
        "scene_hash": metadata["scene_hash"], "arrow_payload_bytes": metadata["arrow_payload_bytes"],
        "oracle": oracle, "product_tree": revision(root, "HEAD:src"),
        "revision": revision(root, "HEAD"), "prior_report_sha256": digest(prior),
        "files": {str(p.relative_to(output)): digest(p) for p in sorted(output.rglob("*")) if p.is_file()},
    }


def sample_gestures(context, url, oracle):
    results = {}
    for kind in ("hover", "click"):
        source = {}

        def verify(page, _aim, event, pointer, source=source):
            geometry = pipeline._source_oracle_geometry(page)
            expected = pipeline._source_oracle_pick(oracle, geometry, pointer["client"])
            source.update(geometry=geometry, client=pointer["client"], expected=expected)
            return pipeline._source_identity_match(expected, event)

        with contextlib.closing(context.new_page()) as page:
            result = measure_early_input(
                page, url, kind, 30_000, lambda _: pipeline._source_oracle_aim(None, oracle),
                verify, target_layer_readiness=True,
            )
        results[kind] = {"source_verification": source, **result}
    return results


def adjudicate(rows, kind):
    raw = {version: [] for version in VERSIONS}
    unverified = []
    for version in VERSIONS:
        for row in rows[version]:
            sample = row["sample"][kind]
            evidence = sample.get("target_layer_evidence", {})
            expected = sample["source_verification"].get("expected")
            if not (
                isinstance(expected, dict)
                and evidence.get("identity") is True
                and evidence.get("driver_elapsed_ms") == sample["timing"].get("driver_elapsed_ms")
                and pipeline._source_identity_match(expected, evidence.get("event")) is True
                and evaluate_target_layer_input(sample["timing"], expected["layerId"])["status"] == "measured"
                and cool(row["before"]) and cool(row["after"])
            ):
                unverified.append([version, row["pair"]])
                raw[version].append(None)
            else:
                raw[version].append(evidence["driver_elapsed_ms"])
    cap = pipeline.PERFORMANCE_GATES["native_early_input_median_ms_max"]
    missing = unverified or any(len(series) != REPEATS for series in raw.values())
    medians = None if missing else {v: statistics.median(times) for v, times in raw.items()}
    ratio = medians["v023"] / medians["v021"] if medians and medians["v021"] > 0 else None
    return {
        "raw": raw, "median_ms": medians, "ratio": ratio, "ratio_max": RATIO_MAX,
        "absolute_ms_max": cap, "unverified": unverified,
        "verdict": ("BLOCKED" if ratio is None else
                    "PASS" if ratio <= RATIO_MAX and medians["v023"] <= cap else "FAIL"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_worktree", type=Path)
    parser.add_argument("old_receipt", type=Path)
    parser.add_argument("new_receipt", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=args.resume)
    roots = {"v021": args.old_worktree.resolve(), "v023": Path(__file__).resolve().parents[1]}
    prior = {"v021": args.old_receipt, "v023": args.new_receipt}
    directories = {v: args.output / v for v in VERSIONS}
    if args.resume:
        fixtures = json.loads((args.output / "plan.json").read_text())["plan"]["fixtures"]
        for v, directory in directories.items():
            files = {str(f.relative_to(directory)): digest(f) for f in directory.rglob("*") if f.is_file()}
            if (files != fixtures[v]["files"] or digest(prior[v]) != fixtures[v]["prior_report_sha256"]
                    or revision(roots[v], "HEAD:src") != fixtures[v]["product_tree"]):
                raise ValueError("fixture or source drift")
    else:
        fixtures = {v: export(roots[v], directories[v], prior[v]) for v in VERSIONS}
    if any(fixtures["v021"][key] != fixtures["v023"][key]
           for key in ("scene_hash", "arrow_payload_bytes", "oracle")):
        raise ValueError("old/new fixtures are not comparable")
    result = {"fixtures": fixtures, "probe_sha256": digest(Path(__file__)),
              "viewport": {"width": 1000, "height": 500}}
    with sync_playwright() as playwright, contextlib.ExitStack() as resources:
        urls = {v: resources.enter_context(serve(d)) for v, d in directories.items()}
        oracles = {v: pipeline._load_source_oracle(d) for v, d in directories.items()}
        with contextlib.closing(pipeline._launch_browser(playwright)) as browser:
            result["browser_version"] = browser.version

        def measure(v):
            with contextlib.closing(pipeline._launch_browser(playwright)) as browser:
                if result["browser_version"] != browser.version:
                    raise RuntimeError("mixed Chromium versions")
                with contextlib.closing(browser.new_context(viewport=result["viewport"])) as context:
                    return sample_gestures(context, urls[v], oracles[v])

        rows = run_pairs(args.output, result, measure, args.resume)
        result["rows"] = rows
    result["metrics"] = {kind: adjudicate(rows, kind) for kind in ("hover", "click")}
    publish(args.output / "receipt.json", result)
    return 0 if all(m["verdict"] == "PASS" for m in result["metrics"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
