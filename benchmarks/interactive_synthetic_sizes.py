"""Supplemental 10k/100k/974153 synthetic benchmark, not a release gate artifact.

Run the existing synthetic workers without repeating the real-catalog or
five-family workloads. The original pipeline's gate implementation provides
the applicable absolute/in-run gates; historical cross-release ratios and
catalog/family coverage remain outside this artifact's scope.

For a separate old-source control, use the same interpreter and pass
--source-root /absolute/old/worktree with its STARPLOT_DATA_PATH. That
worktree is read-only; retain its report separately and compare only matching
workload/footprint/environment evidence. No historical gate is replaced.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIZES = (10_000, 100_000, 974_153)
SCHEMA = "starplot-synthetic-size-v1"
IDENTITY_GATES = (
    "early_hover_identity",
    "early_click_identity",
    "first_hover_identity",
    "first_click_identity",
    "post_pan_pick_identity",
    "post_zoom_pick_identity",
)
GATES = frozenset(
    {
        "arrow_payload_bytes",
        "external_html_bytes",
        "browser_complete_render",
        "browser_complete_render_p95",
        "browser_cold_start_p95",
        "viewport_warm_median",
        "viewport_warm_p95",
        "native_peak_rss",
        "native_arrow_payload",
        "native_browser_transport",
        "native_browser_complete_render_p95",
        "browser_engine_consistency",
        "native_interaction_identity_ready_p95",
        "native_interaction_early_hover_median",
        "native_interaction_early_click_median",
        "native_interaction_post_pan_pick_p95",
        "native_interaction_post_zoom_pick_p95",
        *(f"native_interaction_{flag}" for flag in IDENTITY_GATES),
    }
)


def load_pipeline(root: Path):
    """Bind both coordinator and subprocess imports to one selected source."""
    root = root.resolve()
    script = root / "benchmarks/interactive_scene_pipeline.py"
    if not script.is_file() or not (root / "src/starplot/__init__.py").is_file():
        raise ValueError("source root is not a Starplot benchmark checkout")
    if any(name == "starplot" or name.startswith("starplot.") for name in sys.modules):
        raise RuntimeError("source selection requires a fresh interpreter")
    sys.path[:0] = [str(root / "src"), str(root), str(root / "benchmarks")]
    os.environ["PYTHONPATH"] = str(root / "src")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("interactive_scene_pipeline", script)
    if spec is None or spec.loader is None:
        raise ValueError("cannot load selected benchmark")
    pipeline = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pipeline
    spec.loader.exec_module(pipeline)
    return pipeline


def _raw_count(raw, repeats, label):
    if not isinstance(raw, list) or len(raw) != repeats:
        raise ValueError(f"{label} must contain exactly {repeats} repetitions")


def _validate_render_series(pipeline, series, repeats, label):
    for field in ("raw_cold_repeats_ms", "raw_warm_repeats_ms"):
        expected = pipeline._BROWSER_COLD_SAMPLES if "cold" in field else repeats
        _raw_count(series.get(field), expected, f"{label}.{field}")
    for phase, field in (
        ("cold_start", "raw_cold_repeats_ms"),
        ("complete_render", "raw_warm_repeats_ms"),
    ):
        raw = pipeline._raw_floats(
            [{"ms": value} for value in series[field]], "ms", label
        )
        for statistic, pct in (("median", 50), ("p95", 95)):
            if series.get(f"{phase}_{statistic}_ms") != pipeline.percentile(raw, pct):
                raise ValueError(f"{label} {phase} {statistic} differs from raw")


def validate_measurements(pipeline, result, repeats):
    """Reject undercounted or inconsistent evidence before evaluating gates."""
    pipeline._validate_environment(result["environment"])
    pipeline._validate_primary_browser(result["browser"])
    pipeline._validate_candidate_aggregates(result, repeats)
    native = result["native_pipeline"]
    pipeline._validate_native_pipeline(native)
    if native["point_count"] != result["point_count"]:
        raise ValueError("native point count differs from workload")
    for mode, block in native["delivery_modes"].items():
        raw = block["raw_repetitions"]
        _raw_count(raw, repeats, f"native.{mode}")
        if any(
            item.get("point_count") != result["point_count"]
            or item.get("measurement_contract") != block["measurement_contract"]
            for item in raw
        ):
            raise ValueError(f"native.{mode} workload differs across samples")
        reconstructed = pipeline._native_delivery_block(raw)
        if any(block.get(key) != value for key, value in reconstructed.items()):
            raise ValueError(f"native.{mode} aggregate differs from raw")
    external = native["delivery_modes"]["external"]
    for key, value in external.items():
        if native.get(key) != value:
            raise ValueError(f"native aggregate {key} differs from external samples")
    for item in external["raw_repetitions"]:
        for key in ("arrow_payload_bytes", "external_html_bytes", "bundle_total_bytes"):
            if item.get(key) != native.get(key):
                raise ValueError(f"native {key} differs from raw")
    inline = native["delivery_modes"]["inline"]
    if inline["inline_html_bytes"] != native["inline_html_bytes"] or any(
        item.get("inline_html_bytes") != native["inline_html_bytes"]
        for item in inline["raw_repetitions"]
    ):
        raise ValueError("native inline_html_bytes differs from raw")
    control = result["external_control"]
    _raw_count(control["raw_repetitions"], repeats, "external control")
    if any(
        item.get("measurement_contract") != control["measurement_contract"]
        for item in control["raw_repetitions"]
    ):
        raise ValueError("external control contract differs across samples")
    if control != pipeline._external_control_block(control["raw_repetitions"]):
        raise ValueError("external control aggregate differs from raw")
    for label, browser in (
        ("browser", result["browser"]),
        ("native browser", native["browser"]),
    ):
        if browser.get("status") != "measured":
            continue  # The existing gate records an explicit measurement FAIL.
        pipeline._require_nonempty_string(
            browser, "engine_version", f"{label}.engine_version"
        )
        _validate_render_series(pipeline, browser, repeats, label)
        paired = browser["legacy_same_scene"]
        if paired.get("status") != "unsupported":
            _validate_render_series(pipeline, paired, repeats, f"{label} paired")
    browser = native["browser"]
    if browser.get("status") == "measured":
        raw = browser.get("raw_interaction_samples")
        _raw_count(raw, repeats, "native browser interactions")
        if browser.get("interaction") != pipeline._summarize_interaction(raw):
            raise ValueError("native browser interaction aggregate differs from raw")
        if browser.get("completion_signal") != "starplot-product-promise":
            raise ValueError("native browser did not use product completion signal")


def scoped_gates(pipeline, result):
    """Reuse the release gate decisions, explicitly excluding unrelated gates."""
    _, all_gates = pipeline._evaluate_gates({}, result)
    selected = [entry for entry in all_gates if entry["gate"] in GATES]
    names = {entry["gate"] for entry in selected}
    missing = GATES - names
    # Missing dependent metrics must not disappear from the scope on failure.
    selected.extend(
        {"gate": gate, "verdict": "FAIL", "reason": "gate not evaluated"}
        for gate in sorted(missing)
    )
    if len({entry["gate"] for entry in selected}) != len(selected):
        raise ValueError("duplicate synthetic gate decision")
    verdicts = {entry["verdict"] for entry in selected}
    verdict = (
        "FAIL"
        if verdicts - {"PASS", "BLOCKED"}
        else ("BLOCKED" if "BLOCKED" in verdicts else "PASS")
    )
    return {
        "scope": "synthetic-size-only",
        "verdict": verdict,
        "gates": selected,
        "outside_scope": [
            "historical scene_compile/peak_rss/ordinary_chart ratios",
            "native_catalog and catalog browser/interaction",
            "plot_type_coverage",
        ],
    }


def run(pipeline, points, repeats, timeout, evidence):
    if points not in SIZES or repeats < 5 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError(
            "10k/100k/974153, at least five repeats and positive timeout required"
        )
    source = pipeline._current_source_provenance()
    if source["tracked_dirty"]:
        raise ValueError("benchmark requires clean committed source")
    driver_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    browser = pipeline.run_browser_benchmark(
        points, repeats, fixture_timeout_seconds=timeout
    )
    native = pipeline._native_pipeline_result(
        points, repeats, timeout, oracle_evidence_root=evidence / "native"
    )
    measured = pipeline._run_python_samples(
        points, repeats, timeout, label="Synthetic Python"
    )
    control_raw = [
        pipeline._run_subprocess_json(
            [
                sys.executable,
                str(Path(pipeline.__file__).resolve()),
                "--external-control-worker",
                "--points",
                str(points),
            ],
            timeout,
            "Isolated external control",
        )
        for _ in range(repeats + 1)
    ][1:]
    control = pipeline._external_control_block(control_raw)
    summarize = pipeline._summarize_worker_results
    preparation = summarize(measured, "legacy_renderer_preparation_seconds")
    viewport = [value for item in measured for value in item["viewport_warm_ms"]]
    result = {
        "schema": SCHEMA,
        "scope": "synthetic-size-only, not a release gate artifact",
        "sampling": "fresh Python workers; browser launches use fresh cold contexts",
        "point_count": points,
        "environment": pipeline._environment(browser),
        "measurement_contracts": {
            name: {
                **pipeline._delivery_contract(points, native=False),
                "lifecycle": [
                    "compile",
                    "figure",
                    "external_export",
                    "provider_cache",
                    "figure_json",
                ],
            }
            for name in ("scene_compile", "peak_rss")
        },
        "provenance": {
            "source": source,
            "workload": pipeline._workload_provenance(points, None, repeats),
            "driver_sha256": driver_hash,
            "source_root": str(pipeline._REPOSITORY_ROOT),
        },
        "browser": browser,
        "native_pipeline": native,
        "external_control": control,
        "raw_repetitions": measured,
        "scene_compile": {
            **preparation,
            "semantics": pipeline._SCENE_COMPILE_SEMANTICS,
        },
        "legacy_renderer_preparation": preparation,
        "legacy_renderer_total": summarize(measured, "legacy_renderer_total_seconds"),
        "plotly_construction": summarize(measured, "plotly_construction_seconds"),
        "peak_rss_mb": max(item["peak_rss_mb"] for item in measured),
        "viewport_warm": {
            "median_ms": pipeline.percentile(viewport, 50),
            "p95_ms": pipeline.percentile(viewport, 95),
        },
        **{
            key: measured[0][key]
            for key in (
                "arrow_payload_bytes",
                "external_html_bytes",
                "payload_bytes",
            )
        },
    }
    after = pipeline._current_source_provenance()
    if (
        source != after
        or driver_hash != hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    ):
        raise RuntimeError("source or benchmark driver changed during measurement")
    try:
        validate_measurements(pipeline, result, repeats)
        result["gate_report"] = scoped_gates(pipeline, result)
    except (KeyError, TypeError, ValueError) as error:
        # Retain the raw receipt for review, but never award a gate PASS.
        result["gate_report"] = {
            "scope": "synthetic-size-only",
            "verdict": "FAIL",
            "validation_error": str(error),
            "gates": [],
        }
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--points", required=True, choices=SIZES, type=int)
    parser.add_argument("--repeats", default=5, type=int)
    parser.add_argument("--repeat-timeout-seconds", default=300, type=float)
    parser.add_argument("--source-root", default=ROOT, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if (
        args.repeats < 5
        or not math.isfinite(args.repeat_timeout_seconds)
        or args.repeat_timeout_seconds <= 0
    ):
        parser.error("at least five repeats and positive timeout required")
    root = args.source_root.resolve()
    output = args.output.resolve()
    if root != ROOT and output.is_relative_to(root):
        parser.error("old control output must not write to the source checkout")
    evidence = output.parent / (output.stem + ".sources")
    if output.exists() or evidence.exists():
        parser.error("refusing stale output or evidence path")
    pipeline = load_pipeline(root)
    output.parent.mkdir(parents=True, exist_ok=True)
    result = run(
        pipeline, args.points, args.repeats, args.repeat_timeout_seconds, evidence
    )
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    print(f"{output}: {result['gate_report']['verdict']} (synthetic scope only)")
    return int(result["gate_report"]["verdict"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
