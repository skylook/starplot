"""Replay retained paired clicks without trusting summary identity flags."""

import json
import math
import sys
from pathlib import Path

from benchmarks import interactive_scene_pipeline as pipeline
from benchmarks import paired_navigation_recheck as pairs


def verify(sample, oracle):
    for phase in ("pan", "zoom"):
        elapsed = sample[phase + "_relayout_ms"]
        if (
            type(elapsed) not in (int, float)
            or not math.isfinite(elapsed)
            or elapsed <= 0
        ):
            raise ValueError("missing relayout: " + phase)
    clicks = sample["oracle_verifications"][-3:]
    initial, pan, zoom = [c["geometry"] for c in clicks]
    for axis, drag in (("x", 40), ("y", 15)):
        origin, scale = initial[axis]
        shifted, after = pan[axis]
        if not math.isclose(scale, after) or not math.isclose(
            shifted - origin, drag, abs_tol=0.1
        ):
            raise ValueError("invalid pan")
        if not abs(zoom[axis][1]) > abs(after):
            raise ValueError("invalid zoom")
    for click in clicks:
        actual = click["actual"]
        expected = pipeline._source_oracle_pick(
            oracle, click["geometry"], click["pointer"]
        )
        if (
            actual["type"] != "click"
            or click["verified"] is not True
            or expected != click["expected"]
            or pipeline._source_identity_match(expected, actual) is not True
        ):
            raise ValueError("click disagrees with source")


def audit(root):
    path = root / "receipt.json"
    receipt = json.loads(path.read_text())
    records = receipt["records"]
    for version in pairs.VERSIONS:
        fixture = receipt["fixtures"][version]
        directory = Path(fixture["directory"])
        for name, key in pairs.FIXTURE_FILES.items():
            if pairs.digest(directory / name) != fixture[key]:
                raise ValueError("fixture changed: " + name)
        oracle = pipeline._load_source_oracle(directory)
        for i, row in enumerate(records[version], 1):
            if row != json.loads((root / f"{i}-{version}.json").read_text()):
                raise ValueError("record differs from raw sample")
            verify(row["sample"], oracle)
    for phase in ("pan", "zoom"):
        metric = pairs.metric(records, phase)
        if any(
            receipt["metrics"][phase][k] != metric[k]
            for k in ("raw", "p95", "ratio", "verdict")
        ):
            raise ValueError("metric mismatch: " + phase)
    return {
        "sha256": pairs.digest(path),
        "verified_navigation_clicks": 20,
        "metrics": receipt["metrics"],
    }


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1])), allow_nan=False))
