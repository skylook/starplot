"""Pure controls for the supplemental synthetic benchmark (no heavy runs)."""

import copy

import pytest

from benchmarks import interactive_synthetic_sizes as sizes
from tests.test_interactive.test_benchmark_gate_report import (
    _base_after,
    _five_cold_candidate,
    pipeline,
)


@pytest.fixture(params=[10_000, 974_153])
def measured(monkeypatch, tmp_path, request):
    """Run the coordinator with the existing reducers on fake worker receipts."""
    points, repeats = request.param, 5
    contract = pipeline._matched_rss_contract(points)
    footprint = {"sha256": "shared footprint"}
    primary = _five_cold_candidate()
    native_browser = _five_cold_candidate()
    native_browser["raw_interaction_samples"] = [
        {
            **{flag: True for flag in sizes.IDENTITY_GATES},
            "identity_ready_ms": 100.0,
            "early_hover_ms": 100.0,
            "early_click_ms": 100.0,
            "post_pan_pick_ms": 100.0,
            "post_zoom_pick_ms": 100.0,
        }
        for _ in range(repeats)
    ]
    native_browser["interaction"] = pipeline._summarize_interaction(
        native_browser["raw_interaction_samples"]
    )
    native_row = {
        "measurement_contract": contract,
        "logical_footprint": footprint,
        "peak_rss_mb": 120.0,
        "point_count": points,
        "scene_record_seconds": 1.0,
        "scene_compile_seconds": 1.0,
        "scene_export_seconds": 1.0,
        "scene_total_seconds": 3.0,
        "stage_peak_rss_mb": {"record": 100.0, "compile": 110.0, "export": 120.0},
    }
    external = pipeline._native_delivery_block(
        [
            {
                **native_row,
                "delivery_mode": "external",
                "arrow_payload_bytes": 1024,
                "external_html_bytes": 1024,
                "bundle_total_bytes": 2048,
            }
            for _ in range(repeats)
        ]
    )
    inline = pipeline._native_delivery_block(
        [
            {
                **native_row,
                "delivery_mode": "inline",
                "inline_html_bytes": 2048,
                "measurement_contract": pipeline._delivery_contract(
                    points, native=True, delivery="inline"
                ),
            }
            for _ in range(repeats)
        ]
    )
    inline["inline_html_bytes"] = 2048
    native = {
        **external,
        "point_count": points,
        "delivery_modes": {"external": external, "inline": inline},
        "browser": native_browser,
        "arrow_payload_bytes": 1024,
        "external_html_bytes": 1024,
        "bundle_total_bytes": 2048,
        "inline_html_bytes": 2048,
    }
    python_row = {
        "point_count": points,
        "legacy_renderer_preparation_seconds": 1.0,
        "legacy_renderer_total_seconds": 2.0,
        "plotly_construction_seconds": 1.0,
        "payload_bytes": 2048,
        "arrow_payload_bytes": 1024,
        "external_html_bytes": 1024,
        "peak_rss_mb": 100.0,
        "viewport_warm_ms": [5.0] * 5,
    }
    control_row = {
        "measurement_contract": contract,
        "logical_footprint": footprint,
        "arrow_payload_bytes": 1024,
        "peak_rss_mb": 100.0,
        "scene_total_seconds": 2.0,
    }
    calls = []
    monkeypatch.setattr(
        pipeline,
        "_current_source_provenance",
        lambda: {"tracked_dirty": False, "fingerprint": "fixture"},
    )
    monkeypatch.setattr(
        pipeline, "_environment", lambda _: _base_after()["environment"]
    )
    monkeypatch.setattr(pipeline, "run_browser_benchmark", lambda *a, **kw: primary)
    monkeypatch.setattr(pipeline, "_native_pipeline_result", lambda *a, **kw: native)
    monkeypatch.setattr(
        pipeline,
        "_run_python_samples",
        lambda *a, **kw: [copy.deepcopy(python_row) for _ in range(repeats)],
    )

    def control_worker(command, timeout, label):
        calls.append(command)
        return copy.deepcopy(control_row)

    monkeypatch.setattr(pipeline, "_run_subprocess_json", control_worker)
    for name in (
        "_run_catalog_samples",
        "run_recorded_plot_type_coverage",
        "run_recorded_plot_type_browser_diagnostics",
    ):
        monkeypatch.setattr(
            pipeline, name, lambda *a, **kw: pytest.fail("outside synthetic scope")
        )
    result = sizes.run(pipeline, points, repeats, 300, tmp_path)
    assert len(calls) == 6  # one warm-up plus five measured processes
    assert all(
        call[-3:] == ["--external-control-worker", "--points", str(points)]
        for call in calls
    )
    return result


def test_synthetic_scope_persists_all_measured_repeats(measured):
    assert measured["schema"] == sizes.SCHEMA
    assert "native_catalog" not in measured
    assert "plot_type_coverage" not in measured
    assert len(measured["raw_repetitions"]) == 5
    assert len(measured["external_control"]["raw_repetitions"]) == 5
    assert (
        len(measured["native_pipeline"]["delivery_modes"]["inline"]["raw_repetitions"])
        == 5
    )
    report = measured["gate_report"]
    assert report["verdict"] == "PASS", report
    assert {gate["gate"] for gate in report["gates"]} == sizes.GATES
    assert all(gate["verdict"] == "PASS" for gate in report["gates"])
    assert report["outside_scope"]


def test_structurally_unrepresentable_figure_stays_blocked(measured):
    measured["native_pipeline"]["browser"]["legacy_same_scene"] = {
        "status": "unsupported",
        "error": "dense subpixel markers",
    }
    report = sizes.scoped_gates(pipeline, measured)
    assert report["verdict"] == "BLOCKED"
    assert [g["gate"] for g in report["gates"] if g["verdict"] == "BLOCKED"] == [
        "native_browser_transport"
    ]


def test_missing_identity_summary_does_not_disappear_from_scope(measured):
    del measured["native_pipeline"]["browser"]["interaction"]
    report = sizes.scoped_gates(pipeline, measured)
    assert report["verdict"] == "FAIL"
    assert any(
        gate["gate"] == "native_interaction_first_hover_identity"
        and gate["verdict"] == "FAIL"
        for gate in report["gates"]
    )


def test_original_absolute_and_ratio_thresholds_are_reused(measured):
    measured["browser"]["complete_render_p95_ms"] = 5001
    measured["native_pipeline"]["peak_rss_mb"] = 121.0
    report = sizes.scoped_gates(pipeline, measured)
    gates = {g["gate"]: g for g in report["gates"]}
    assert gates["browser_complete_render_p95"]["threshold"] == 5000
    assert gates["browser_complete_render_p95"]["verdict"] == "FAIL"
    assert gates["native_peak_rss"]["threshold"] == 1.2
    assert gates["native_peak_rss"]["verdict"] == "FAIL"


@pytest.mark.parametrize(
    "mutation,match",
    [
        (lambda r: r["raw_repetitions"].pop(), "exactly 5"),
        (lambda r: r["external_control"]["raw_repetitions"].pop(), "exactly 5"),
        (
            lambda r: r["native_pipeline"]["delivery_modes"]["inline"][
                "raw_repetitions"
            ].pop(),
            "exactly 5",
        ),
        (
            lambda r: r["native_pipeline"]["browser"]["raw_interaction_samples"].pop(),
            "exactly 5",
        ),
        (
            lambda r: r["native_pipeline"]["browser"].update(
                complete_render_p95_ms=1234
            ),
            "differs from raw",
        ),
    ],
)
def test_rejects_incomplete_or_tampered_measurements(measured, mutation, match):
    mutation(measured)
    with pytest.raises(ValueError, match=match):
        sizes.validate_measurements(pipeline, measured, 5)


def test_refuses_under_sampled_or_dirty_source(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="at least five"):
        sizes.run(pipeline, 10_000, 4, 300, tmp_path)
    monkeypatch.setattr(
        pipeline,
        "_current_source_provenance",
        lambda: {
            "tracked_dirty": True,
        },
    )
    with pytest.raises(ValueError, match="clean committed source"):
        sizes.run(pipeline, 10_000, 5, 300, tmp_path)
