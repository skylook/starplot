"""Recheck the 5,000-point ordinary chart using each checkout's stock worker."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

from benchmarks import interactive_scene_pipeline as pipeline
from benchmarks import paired_navigation_recheck as paired

POINTS = 5000
METRIC = "legacy_renderer_total_seconds"
LIMIT = pipeline.PERFORMANCE_GATES["ordinary_chart_regression_ratio_max"]
WORKER = "benchmarks/interactive_scene_pipeline.py"
BASELINE = "3ed49800259e2b59bb0f6380fcbe59eab0b6aac8"


def source(root):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    if git("status", "--porcelain", "--", "src", WORKER):
        raise ValueError(f"dirty product or measurement worker: {root}")
    return {
        "revision": git("rev-parse", "HEAD"),
        "product_tree": git("rev-parse", "HEAD:src"),
        "worker_sha256": paired.digest(root / WORKER),
    }


def worker(root, *mode):
    command = [sys.executable, str(root / WORKER), *mode, "--points", str(POINTS)]
    return json.loads(
        subprocess.check_output(
            command,
            cwd=root,
            timeout=300,
            text=True,
            env={
                **os.environ,
                "PYTHONPATH": str(root / "src"),
                "PYTHONDONTWRITEBYTECODE": "1",
                "STARPLOT_DATA_PATH": str(root),
            },
        )
    )


def check_sample(sample, fixture):
    if (
        sample["point_count"] != POINTS
        or sample["arrow_payload_bytes"] != fixture["arrow_payload_bytes"]
    ):
        raise ValueError("ordinary workload drift")
    for field in (
        METRIC,
        "legacy_renderer_preparation_seconds",
        "plotly_construction_seconds",
    ):
        value = sample[field]
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"invalid duration: {field}")
    if (
        sample[METRIC]
        != sample["legacy_renderer_preparation_seconds"]
        + sample["plotly_construction_seconds"]
    ):
        raise ValueError("ordinary chart must time compile + Figure construction")


def adjudicate(records, fixture):
    raw = {}
    for v in paired.VERSIONS:
        rows = records[v]
        if [row["pair"] for row in rows] != list(range(1, paired.REPEATS + 1)):
            raise ValueError("incomplete or duplicate ordinary pairing")
        for row in rows:
            check_sample(row["sample"], fixture)
        raw[v] = [row["sample"][METRIC] for row in rows]
    stable = all(
        paired.cool(r["before"])
        and paired.cool(r["after"])
        and r["before"]["load"][0] <= 4
        for v in paired.VERSIONS
        for r in records[v]
    )
    medians = {v: statistics.median(samples) for v, samples in raw.items()}
    ratio = medians["v023"] / medians["v021"]
    return {
        "raw_seconds": raw,
        "median_seconds": medians,
        "p95_seconds": {
            v: pipeline.percentile(samples, 95) for v, samples in raw.items()
        },
        "ratio": ratio,
        "threshold": LIMIT,
        "cool_before_and_after": stable,
        "verdict": ("BLOCKED" if not stable else "PASS" if ratio <= LIMIT else "FAIL"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_worktree", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    roots = {
        "v021": args.old_worktree.resolve(),
        "v023": Path(__file__).resolve().parents[1],
    }
    sources = {v: source(root) for v, root in roots.items()}
    if sources["v021"]["revision"] != BASELINE:
        parser.error("old checkout must be the frozen 0.21 baseline")
    # The stock timed worker reports byte counts only. Its browser-fixture
    # sibling compiles the same _renderer_inputs and exposes the Scene hash.
    fixtures = {}
    for v, root in roots.items():
        with tempfile.TemporaryDirectory(dir=roots["v023"] / ".artifacts") as tmp:
            fixtures[v] = worker(
                root, "--browser-fixture-worker", "--browser-fixture-output", tmp
            )
    fixture = fixtures["v021"]
    if not fixture.get("scene_hash") or fixture != fixtures["v023"]:
        raise ValueError("old/new compiled Scene or Arrow byte count differs")
    environment = pipeline._environment({})
    environment.pop("captured_at_utc")
    plan = {
        "workload": "ordinary_chart",
        "points": POINTS,
        "seed": pipeline._SEED,
        "measurement": METRIC,
        "threshold": LIMIT,
        "fixture": fixture,
        "sources": sources,
        "python": sys.executable,
        "environment": environment,
        "driver_sha256": paired.digest(Path(__file__)),
        "warmup": "one unmeasured --python-worker per version per active session",
    }
    warmups = {}

    def warmup():
        for version, root in roots.items():
            warmups[version] = worker(root, "--python-worker")
            check_sample(warmups[version], fixture)

    def measure(v):
        if source(roots[v]) != sources[v]:
            raise ValueError("source changed before measurement")
        sample = worker(roots[v], "--python-worker")
        sample["session_warmups"] = warmups
        return sample

    records = paired.run_pairs(
        args.output, plan, measure, resume=args.resume, warmup=warmup
    )
    if sources != {v: source(root) for v, root in roots.items()}:
        raise ValueError("source changed during measurement")
    result = adjudicate(records, fixture)
    paired.publish(
        args.output / "receipt.json",
        {"plan": plan, "records": records, "ordinary_chart": result},
    )
    print(json.dumps(result, indent=2))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
