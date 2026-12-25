"""Replay retained paired clicks without trusting summary identity flags."""

import json
import math
import sys
from pathlib import Path

from benchmarks import interactive_scene_pipeline as pipeline
from benchmarks import paired_navigation_recheck as pairs


def verify_transport(sample):
    stages = sample["event_roundtrips"]
    if [s["kind"] for s in stages] != ["hover", "click", "click", "click"]:
        raise ValueError("incomplete gesture sequence")
    for stage, key in zip(
        stages,
        ("first_hover_ms", "first_click_ms", "post_pan_pick_ms", "post_zoom_pick_ms"),
        strict=True,
    ):
        if not (
            0 <= stage["dispatch_ms"] <= stage["total_ms"] == sample[key]
            and math.isfinite(stage["total_ms"])
            and type(stage["waited"]) is bool
        ):
            raise ValueError("invalid timing boundary")
    previous = 0
    for stage, record in zip(
        stages[1:], sample["oracle_verifications"][-3:], strict=True
    ):
        event = record["actual"]
        down = event["down"]
        if not (
            down["trusted"] is True
            and down["seq"] == stage["press_before"] + 1
            and down["seq"] > previous
            and down["xy"] == event["origin"] == record["pointer"]
            and down["at"] <= event["originAt"] <= event["emittedAt"]
        ):
            raise ValueError("unbound click")
        previous = down["seq"]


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
    direct = receipt.get("event_transport") == "direct-read-with-wait-fallback-v1"
    fallbacks = {}
    for version in pairs.VERSIONS:
        fallbacks[version] = 0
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
            if direct:
                verify_transport(row["sample"])
                fallbacks[version] += sum(
                    s["waited"] for s in row["sample"]["event_roundtrips"]
                )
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
        "fallbacks": fallbacks if direct else None,
        "metrics": receipt["metrics"],
    }


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1])), allow_nan=False))
