"""Structured gate-report coverage for benchmarks/interactive_scene_pipeline.py.

The structured sidecar is the auditable surface: every gate must record an
entry (including missing/unsupported/BLOCKED outcomes), and the shared
comparability evaluator must produce the same verdicts for
``compare_results`` and ``build_gate_report``.
"""

import importlib.util
import json
import re
import sys
from pathlib import Path

import numpy as np
import pytest

_MODULE_PATH = (
    Path(__file__).resolve().parents[2] / "benchmarks" / "interactive_scene_pipeline.py"
)
_spec = importlib.util.spec_from_file_location(
    "interactive_scene_pipeline", _MODULE_PATH
)
pipeline = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("interactive_scene_pipeline", pipeline)
_spec.loader.exec_module(pipeline)


def test_paired_figure_fixture_keeps_synchronous_pinned_plotly(tmp_path):
    """Directory export may defer its scripts, the old inline Figure cannot."""
    pipeline._run_browser_fixture_worker(16, tmp_path)
    scene = (tmp_path / "scene.html").read_text()
    legacy = (tmp_path / "legacy.html").read_text()
    pattern = r'<script src="[^"]*plotly[^"]*"[^>]* integrity="[^"]+"[^>]*></script>'
    candidate = re.search(pattern, scene).group(0)
    direct = re.search(pattern, legacy).group(0)
    assert candidate.endswith(" defer></script>")
    # Preserve precisely the same pinned library, nonce and SRI. The only
    # difference is removing the export-only deferred execution attribute.
    assert direct == candidate.replace(" defer></script>", "></script>")
    assert legacy.index(direct) < legacy.index("Plotly.newPlot(")


def _base_after():
    """Minimal `after` artifact exercising every gate path."""
    return {
        "artifact_role": "candidate",
        "arrow_payload_bytes": 1024,
        "browser": {
            "status": "measured",
            "complete_render_median_ms": 100.0,
            "complete_render_p95_ms": 120.0,
            "cold_start_p95_ms": 300.0,
            "scene_hash": "sha256:" + "a" * 64,
            "engine_version": "154.0.0",
            "legacy_same_scene": {
                "complete_render_median_ms": 100.0,
                "scene_hash": "sha256:" + "a" * 64,
            },
        },
        "environment": {
            "browser": "154.0.0",
            "host_fingerprint": "host",
            "cpu": "cpu",
            "cpu_count": 8,
            "machine": "arm64",
            "os": "macOS",
            "python": "3.12",
            "numpy": "2",
            "playwright": "1",
            "plotly": "6",
            "pyarrow": "20",
            "shapely": "2",
            "starplot": "0.21",
            "captured_at_utc": "t",
        },
        "external_html_bytes": 1024,
        "native_catalog": {
            "status": "unsupported",
            "catalog": "BIG_SKY",
            "error": "figure subset exceeded",
            "row_count": 974_153,
            "raw_repetitions": [{"row_count": 974_153}] * 5,
            "browser": {"status": "unsupported"},
        },
        "native_pipeline": {
            "peak_rss_mb": 100.0,
            "arrow_payload_bytes": 1024,
            "browser": {
                "status": "measured",
                "complete_render_median_ms": 110.0,
                "complete_render_p95_ms": 130.0,
                "scene_hash": "sha256:" + "b" * 64,
                "engine_version": "154.0.0",
                "interaction": {
                    "samples": 5,
                    "identity_ready_ms_p95": 1000.0,
                    "early_hover_ms_median": 50.0,
                    "early_click_ms_median": 60.0,
                    "post_pan_pick_ms_p95": 20.0,
                    "post_zoom_pick_ms_p95": 25.0,
                    "early_hover_identity_pass": 5,
                    "early_hover_identity_fail": 0,
                    "early_hover_identity_unmeasured": 0,
                    "early_click_identity_pass": 5,
                    "early_click_identity_fail": 0,
                    "early_click_identity_unmeasured": 0,
                    "first_hover_identity_pass": 5,
                    "first_hover_identity_fail": 0,
                    "first_hover_identity_unmeasured": 0,
                    "first_click_identity_pass": 5,
                    "first_click_identity_fail": 0,
                    "first_click_identity_unmeasured": 0,
                    "post_pan_pick_identity_pass": 5,
                    "post_pan_pick_identity_fail": 0,
                    "post_pan_pick_identity_unmeasured": 0,
                    "post_zoom_pick_identity_pass": 5,
                    "post_zoom_pick_identity_fail": 0,
                    "post_zoom_pick_identity_unmeasured": 0,
                },
                "legacy_same_scene": {
                    "complete_render_median_ms": 100.0,
                    "scene_hash": "sha256:" + "b" * 64,
                },
            },
        },
        "ordinary_chart": {"median_seconds": 1.0, "point_count": 100},
        "peak_rss_mb": 100.0,
        "plot_type_coverage": {"browser": {"status": "measured"}},
        "point_count": 1000,
        "provenance": {"source": {"tracked_dirty": False}},
        "measurement_contracts": {
            name: {
                "route": "scene-compiler",
                "point_count": 1000,
                "seed": 1,
                "projection": "Miller",
                "style_distribution": "matched",
                "viewport": "1000x500",
                "identity_fields": ["object_id"],
                "delivery": "external",
                "lifecycle": ["compile", "export"],
            }
            for name in ("scene_compile", "peak_rss", "ordinary_chart")
        },
        "schema_version": pipeline.BENCHMARK_SCHEMA_VERSION,
        "scene_compile": {"median_seconds": 1.0},
        "viewport_warm": {"median_ms": 10.0, "p95_ms": 20.0},
    }


def _base_before():
    return {
        "measurement_contracts": _base_after()["measurement_contracts"],
        "artifact_role": "legacy_baseline",
        "environment": dict(_base_after()["environment"]),
        "ordinary_chart": {"median_seconds": 1.0, "point_count": 100},
        "peak_rss_mb": 120.0,
        "point_count": 1000,
        "scene_compile": {"median_seconds": 1.0},
        "schema_version": pipeline.BENCHMARK_SCHEMA_VERSION,
    }


def _gate(report_log, name):
    return [entry for entry in report_log if entry.get("gate") == name]


def _cold_browser_series(cold_count, *, signal, source_kind):
    """Candidate browser fixture with summaries derived from every raw sample."""
    cold = [600.0 + 50 * index for index in range(cold_count)]
    warm = [100.0, 110.0, 120.0, 130.0, 140.0]
    navigation = [{
        "completion_signal": signal,
        "navigation_timings": [{
            "startTime": 0.0, "duration": duration, "domComplete": duration,
            "loadEventEnd": duration, "responseEnd": duration / 2,
        }],
    } for duration in cold + warm]
    return {
        "status": "measured", "source_kind": source_kind,
        "engine": "chromium", "engine_version": "154.0.0",
        "arrow_payload_bytes": 1024, "scene_hash": "sha256:" + "a" * 64,
        "completion_signal": signal,
        "raw_cold_repeats_ms": cold, "raw_warm_repeats_ms": warm,
        "cold_start_ms": cold[0],
        "cold_start_median_ms": pipeline.percentile(cold, 50),
        "cold_start_p95_ms": pipeline.percentile(cold, 95),
        "complete_render_median_ms": pipeline.percentile(warm, 50),
        "complete_render_p95_ms": pipeline.percentile(warm, 95),
        "all_navigation_timings": navigation,
        "all_completion_signals": [signal] * len(navigation),
    }


def _five_cold_candidate(cold_count=5, paired_count=5):
    browser = _cold_browser_series(
        cold_count, signal="starplot-product-promise", source_kind="external-arrow-http",
    )
    browser["legacy_same_scene"] = _cold_browser_series(
        paired_count, signal="plotly-fallback", source_kind="direct-plotly-same-scene-http",
    )
    return browser


class TestFiveColdBrowserSamples:
    def test_existing_primary_warm_exclusion_policy_is_preserved(self):
        browser = _five_cold_candidate()
        browser["raw_warm_repeats_ms"][0] = browser["cold_start_ms"]
        browser["complete_render_median_ms"] = pipeline.percentile(browser["raw_warm_repeats_ms"], 50)
        browser["complete_render_p95_ms"] = pipeline.percentile(browser["raw_warm_repeats_ms"], 95)
        with pytest.raises(ValueError, match="must not be present in raw_warm_repeats_ms"):
            pipeline._validate_primary_browser(browser)

    def test_complete_five_sample_candidate_is_accepted(self):
        pipeline._validate_primary_browser(_five_cold_candidate())

    @pytest.mark.parametrize("count", [3, 4, 6])
    @pytest.mark.parametrize("paired", [False, True])
    def test_incomplete_or_extra_cold_series_is_rejected(self, count, paired):
        browser = _five_cold_candidate(**{
            "paired_count" if paired else "cold_count": count,
        })
        with pytest.raises(ValueError, match="must contain exactly 5 repeats"):
            pipeline._validate_primary_browser(browser)

    @pytest.mark.parametrize("paired", [False, True])
    @pytest.mark.parametrize("field", ["cold_start_median_ms", "cold_start_p95_ms"])
    def test_five_samples_cannot_hide_a_corrupt_cold_summary(self, field, paired):
        browser = _five_cold_candidate()
        series = browser["legacy_same_scene"] if paired else browser
        series[field] += 1
        with pytest.raises(ValueError, match="cold summary timings do not match"):
            pipeline._validate_primary_browser(browser)


def _cold_product_artifact(kind, cold_count=5, paired_count=5):
    """Valid staged product fixture; numbers are unit inputs, not measurements."""
    stages = ("scene_record", "scene_compile", "scene_export", "scene_total")
    summaries = {stage: {"median_seconds": 1.0, "p95_seconds": 1.0} for stage in stages}
    browser = _five_cold_candidate(cold_count, paired_count)
    if kind == "native":
        modes = {mode: {
            **summaries, "peak_rss_mb": 100.0,
            "raw_repetitions": [{
                "delivery_mode": mode, "stage_peak_rss_mb": {"record": 100.0},
            }],
        } for mode in ("external", "inline")}
        modes["inline"]["inline_html_bytes"] = 1024
        return {
            **summaries, "peak_rss_mb": 100.0, "arrow_payload_bytes": 1024,
            "point_count": 1001, "delivery_modes": modes, "browser": browser,
        }
    return {
        **summaries, "status": "measured", "catalog": "BIG_SKY",
        "row_count": 974_565, "peak_rss_mb": 100.0, "arrow_payload_bytes": 1024,
        "raw_repetitions": [{
            **{stage + "_seconds": 1.0 for stage in stages},
            "peak_rss_mb": 100.0, "row_count": 974_565,
        } for _ in range(5)], "browser": browser,
    }


def _validate_cold_product(kind, artifact):
    validator = pipeline._validate_native_pipeline if kind == "native" else pipeline._validate_native_catalog
    validator(artifact)


class TestProductColdBrowserSamples:
    @pytest.mark.parametrize("error", [None, "", "   ", 0])
    def test_unsupported_native_pair_requires_an_explicit_reason(self, error):
        artifact = _cold_product_artifact("native")
        artifact["browser"]["legacy_same_scene"] = {
            "status": "unsupported", "error": error,
        }
        with pytest.raises(ValueError, match="legacy_same_scene.error"):
            _validate_cold_product("native", artifact)

    @pytest.mark.parametrize("paired", [None, [], "missing", 0])
    def test_measured_native_requires_a_pair_record_or_explicit_refusal(self, paired):
        artifact = _cold_product_artifact("native")
        if paired is None:
            del artifact["browser"]["legacy_same_scene"]
        else:
            artifact["browser"]["legacy_same_scene"] = paired
        with pytest.raises(TypeError, match="legacy_same_scene must be a mapping"):
            _validate_cold_product("native", artifact)

    @pytest.mark.parametrize("kind", ["native", "catalog"])
    def test_independent_cold_and_warm_samples_may_have_equal_durations(self, kind):
        artifact = _cold_product_artifact(kind)
        browser = artifact["browser"]
        browser["raw_warm_repeats_ms"][0] = browser["cold_start_ms"]
        browser["complete_render_median_ms"] = pipeline.percentile(
            browser["raw_warm_repeats_ms"], 50,
        )
        browser["complete_render_p95_ms"] = pipeline.percentile(
            browser["raw_warm_repeats_ms"], 95,
        )
        _validate_cold_product(kind, artifact)

    @pytest.mark.parametrize("kind", ["native", "catalog"])
    def test_valid_five_sample_product_is_accepted(self, kind):
        _validate_cold_product(kind, _cold_product_artifact(kind))

    @pytest.mark.parametrize("kind", ["native", "catalog"])
    @pytest.mark.parametrize("paired", [False, True])
    @pytest.mark.parametrize("count", [3, 4, 6])
    def test_wrong_product_or_paired_count_is_rejected(self, kind, paired, count):
        artifact = _cold_product_artifact(kind, **{
            "paired_count" if paired else "cold_count": count,
        })
        with pytest.raises(ValueError, match="must contain exactly 5 repeats"):
            _validate_cold_product(kind, artifact)

    @pytest.mark.parametrize("kind", ["native", "catalog"])
    @pytest.mark.parametrize("paired", [False, True])
    @pytest.mark.parametrize("field", ["cold_start_ms", "cold_start_median_ms", "cold_start_p95_ms"])
    def test_corrupt_product_or_paired_cold_values_are_rejected(self, kind, paired, field):
        artifact = _cold_product_artifact(kind)
        series = artifact["browser"]
        if paired:
            series = series["legacy_same_scene"]
        series[field] += 1
        with pytest.raises(ValueError, match="first raw cold|cold summary timings do not match"):
            _validate_cold_product(kind, artifact)

    @pytest.mark.parametrize("kind", ["native", "catalog"])
    def test_unsupported_pair_does_not_invent_cold_samples(self, kind):
        artifact = _cold_product_artifact(kind)
        artifact["browser"]["legacy_same_scene"] = {
            "status": "unsupported", "error": "Figure subset refusal",
        }
        _validate_cold_product(kind, artifact)


class TestPairedBrowserGateEntries:
    """The paired branch must emit a gate entry for every outcome."""

    def test_paired_pass_records_entry(self):
        failures, log = pipeline._evaluate_gates(_base_before(), _base_after())
        entries = _gate(log, "browser_complete_render")
        assert len(entries) == 1
        assert entries[0]["verdict"] == "PASS"
        assert entries[0]["ratio"] == pytest.approx(1.0)
        assert "browser_complete_render" not in " ".join(failures)

    def test_paired_hash_mismatch_records_entry(self):
        after = _base_after()
        after["browser"]["legacy_same_scene"]["scene_hash"] = "sha256:" + "c" * 64
        failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "browser_complete_render")
        assert len(entries) == 1
        assert entries[0]["verdict"] == "FAIL"
        assert entries[0]["reason"] == "paired scene_hash differs"
        assert any("scene_hash" in failure for failure in failures)

    def test_paired_missing_baseline_records_entry(self):
        after = _base_after()
        del after["browser"]["legacy_same_scene"]["complete_render_median_ms"]
        _failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "browser_complete_render")
        assert entries[0]["verdict"] == "FAIL"
        assert entries[0]["reason"] == "paired baseline missing"

    def test_paired_ratio_fail_records_entry(self):
        after = _base_after()
        after["browser"]["complete_render_median_ms"] = 200.0
        _failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "browser_complete_render")
        assert entries[0]["verdict"] == "FAIL"
        assert entries[0]["ratio"] == pytest.approx(2.0)


class TestNativeTransportPairing:
    @staticmethod
    def _matched_payload_after():
        after = _base_after()
        contract = after["measurement_contracts"]["peak_rss"]
        proof = {"sha256": "same", "viewport": "same"}
        after["external_control"] = {
            "arrow_payload_bytes": 1000,
            "measurement_contract": contract,
            "logical_footprint": proof,
        }
        after["native_pipeline"].update(
            measurement_contract=contract,
            logical_footprint=proof,
            arrow_payload_bytes=1200,
        )
        return after

    @pytest.mark.parametrize("primary_bytes", [1, 9999])
    def test_native_payload_uses_matched_control_not_primary(self, primary_bytes):
        after = self._matched_payload_after()
        after["arrow_payload_bytes"] = primary_bytes
        _, log = pipeline._evaluate_gates(_base_before(), after)
        entry = _gate(log, "native_arrow_payload")[0]
        assert entry["baseline"] == 1000
        assert entry["ratio"] == pytest.approx(1.2)
        assert entry["verdict"] == "PASS"

    def test_native_payload_matched_regression_is_a_real_failure(self):
        after = self._matched_payload_after()
        after["native_pipeline"]["arrow_payload_bytes"] = 1201
        _, log = pipeline._evaluate_gates(_base_before(), after)
        assert _gate(log, "native_arrow_payload")[0]["verdict"] == "FAIL"

    @pytest.mark.parametrize(
        "defect",
        ["missing_contract", "different_contract", "missing_proof", "different_proof"],
    )
    def test_native_payload_requires_matching_contract_and_footprint(self, defect):
        after = self._matched_payload_after()
        if defect == "missing_contract":
            del after["external_control"]["measurement_contract"]
        elif defect == "different_contract":
            after["external_control"]["measurement_contract"] = {
                **after["external_control"]["measurement_contract"],
                "delivery": "inline",
            }
        elif defect == "missing_proof":
            del after["external_control"]["logical_footprint"]
        else:
            after["native_pipeline"]["logical_footprint"] = {"sha256": "different"}
        _, log = pipeline._evaluate_gates(_base_before(), after)
        assert _gate(log, "native_arrow_payload")[0]["verdict"] == "BLOCKED"

    def test_external_control_aggregate_retains_consistent_raw_arrow_bytes(self):
        sample = {
            "arrow_payload_bytes": 1234,
            "measurement_contract": {},
            "logical_footprint": {"sha256": "same"},
            "peak_rss_mb": 20,
            "scene_total_seconds": 0.5,
        }
        result = pipeline._external_control_block(
            [sample, {**sample, "peak_rss_mb": 25}]
        )
        assert result["arrow_payload_bytes"] == 1234
        assert result["peak_rss_mb"] == 25
        assert len(result["raw_repetitions"]) == 2

    def test_external_control_cannot_choose_one_of_different_payload_sizes(self):
        with pytest.raises(ValueError, match="Arrow payload"):
            pipeline._external_control_block(
                [
                    {"arrow_payload_bytes": 1234},
                    {"arrow_payload_bytes": 1235},
                ]
            )

    def test_external_control_matches_native_projected_geometry(self):
        from starplot.interactive.scene import final_scene_coordinates
        from starplot.interactive.scene_compiler import SceneCompiler

        command, projection, style, width, height = pipeline._matched_external_inputs(
            1001
        )
        control = SceneCompiler().compile(
            [command], projection, style, width, height, False
        )
        native = pipeline._synthetic_native_plot(1001).compile_scene()
        native_layer = next(
            layer for layer in native.layers if "object_id" in layer.data.columns
        )
        control_layer = control.layers[0]
        assert dict(control.viewport) == dict(native.viewport)
        for actual, expected in zip(
            final_scene_coordinates(control_layer),
            final_scene_coordinates(native_layer),
        ):
            np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-4)
        for key in ("size", "opacity", "object_id", "magnitude", "type"):
            np.testing.assert_array_equal(
                control_layer.data[key], native_layer.data[key]
            )
        assert control_layer.palette == native_layer.palette
        control_proof = pipeline._logical_footprint(control)
        native_proof = pipeline._logical_footprint(native)
        assert control_proof == native_proof
        geometry_difference = max(
            float(np.max(np.abs(actual - expected)))
            for actual, expected in zip(
                final_scene_coordinates(control_layer),
                final_scene_coordinates(native_layer),
            )
        )
        print(
            {
                "viewport": control_proof["viewport"],
                "max_coordinate_difference": geometry_difference,
            }
        )

    def test_external_control_small_fixture_has_only_own_lifecycle(self):
        result = pipeline._run_external_control_worker(8)
        assert result["delivery_mode"] == "external"
        assert set(result["stage_peak_rss_mb"]) == {"compile", "export"}
        assert result["scene_total_seconds"] == pytest.approx(
            result["scene_compile_seconds"] + result["scene_export_seconds"]
        )
        assert result["measurement_contract"]["identity_fields"] == [
            "magnitude",
            "object_id",
            "type",
        ]

    def test_native_rss_requires_isolated_external_control(self):
        after = _base_after()
        _, log = pipeline._evaluate_gates(_base_before(), after)
        assert _gate(log, "native_peak_rss")[0]["verdict"] == "BLOCKED"

    def test_native_rss_reads_external_control_not_combined_diagnostic(self):
        after = _base_after()
        contract = after["measurement_contracts"]["peak_rss"]
        after["external_control"] = {
            "peak_rss_mb": 80,
            "measurement_contract": contract,
        }
        after["native_pipeline"]["measurement_contract"] = contract
        after["external_control"]["logical_footprint"] = {
            "sha256": "same",
            "viewport": "same",
        }
        after["native_pipeline"]["logical_footprint"] = {
            "sha256": "same",
            "viewport": "same",
        }
        after["peak_rss_mb"] = 9999
        _, log = pipeline._evaluate_gates(_base_before(), after)
        entry = _gate(log, "native_peak_rss")[0]
        assert entry["baseline"] == 80
        assert entry["ratio"] == pytest.approx(1.25)
        assert entry["verdict"] == "FAIL"

    def test_native_rss_requires_actual_footprint_proof_not_contract_labels(self):
        after = _base_after()
        contract = after["measurement_contracts"]["peak_rss"]
        after["external_control"] = {
            "peak_rss_mb": 200,
            "measurement_contract": contract,
        }
        after["native_pipeline"]["measurement_contract"] = contract
        _, log = pipeline._evaluate_gates(_base_before(), after)
        assert _gate(log, "native_peak_rss")[0]["verdict"] == "BLOCKED"

    def test_native_rss_rejects_different_source_geometry(self):
        after = _base_after()
        contract = after["measurement_contracts"]["peak_rss"]
        after["external_control"] = {
            "peak_rss_mb": 200,
            "measurement_contract": contract,
            "logical_footprint": {"sha256": "before", "viewport": "same"},
        }
        after["native_pipeline"].update(
            measurement_contract=contract,
            logical_footprint={"sha256": "after", "viewport": "same"},
        )
        _, log = pipeline._evaluate_gates(_base_before(), after)
        assert _gate(log, "native_peak_rss")[0]["verdict"] == "BLOCKED"

    def test_differing_repeat_footprints_cannot_use_only_first_proof(self):
        proof = {"sha256": "one", "viewport": "same"}
        assert (
            pipeline._consistent_logical_footprint(
                [{"logical_footprint": proof}, {"logical_footprint": proof}]
            )
            == proof
        )
        assert (
            pipeline._consistent_logical_footprint(
                [
                    {"logical_footprint": proof},
                    {"logical_footprint": {"sha256": "two", "viewport": "same"}},
                ]
            )
            is None
        )

    """native_browser_transport must read the native route's own paired
    same-scene baseline, never the primary fixture's different scene."""

    def test_same_scene_pair_ratio(self):
        _failures, log = pipeline._evaluate_gates(_base_before(), _base_after())
        entries = _gate(log, "native_browser_transport")
        assert len(entries) == 1
        # 110/100 lands exactly on the 1.10 boundary, which is exclusive.
        assert entries[0]["verdict"] == "PASS"
        assert entries[0]["ratio"] == pytest.approx(1.1)

    def test_same_scene_pair_pass(self):
        after = _base_after()
        after["native_pipeline"]["browser"]["complete_render_median_ms"] = 105.0
        _failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "native_browser_transport")
        assert entries[0]["verdict"] == "PASS"
        assert entries[0]["ratio"] == pytest.approx(1.05)

    def test_unsupported_pair_is_blocked_not_cross_scene(self):
        after = _base_after()
        after["native_pipeline"]["browser"]["legacy_same_scene"] = {
            "status": "unsupported",
            "error": "leaf-plane batch unrepresentable",
            "scene_hash": "sha256:" + "b" * 64,
        }
        failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "native_browser_transport")
        assert entries[0]["verdict"] == "BLOCKED"
        assert "unrepresentable" in entries[0]["reason"]
        assert any("native_browser_transport BLOCKED" in f for f in failures)

    def test_mismatched_pair_hash_fails(self):
        after = _base_after()
        after["native_pipeline"]["browser"]["legacy_same_scene"]["scene_hash"] = (
            "sha256:" + "d" * 64
        )
        _failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "native_browser_transport")
        assert entries[0]["verdict"] == "FAIL"
        assert entries[0]["reason"] == "paired scene_hash differs"


class TestInteractionGates:
    def test_small_sampler_does_not_mutate_default_native_border(self, tmp_path, monkeypatch):
        from starplot.styles import PlotStyle
        from tests.test_interactive.test_native_html import native_html_scene

        class BrowserBoundary(Exception):
            pass

        def stop_before_browser(*args):
            raise BrowserBoundary

        original_border = PlotStyle().axes.border
        monkeypatch.setattr(pipeline, "_run_catalog_browser", stop_before_browser)
        try:
            # Execute the actual predecessor's style/scene/export setup, not
            # a duplicate style-construction pattern or a real browser run.
            with pytest.raises(BrowserBoundary):
                self.test_catalog_sampler_retains_cold_rows_on_small_native_fixture(
                    tmp_path, monkeypatch,
                )
            assert PlotStyle().axes.border is original_border
            _, scene = native_html_scene((4.0,))
            assert any(node["kind"] in {"line", "polyline"}
                       for node in scene.native_display["nodes"])
        finally:
            # Keep the counterexample itself from contaminating later tests.
            PlotStyle().axes.border = original_border

    def test_catalog_sampler_retains_cold_rows_on_small_native_fixture(self, tmp_path, monkeypatch):
        # Exercise the sampler/output contract, NOT real BIG_SKY performance.
        from starplot import Miller
        from starplot.interactive import InteractiveMapPlot
        from starplot.interactive.web_export import export_scene_html
        from starplot.styles import MarkerStyle, PlotStyle

        # A genuine Figure-subset control omits the default outside-viewport
        # border. This NEW unit fixture does not alter any benchmark workload.
        style = PlotStyle().model_copy(deep=True)
        style.axes.border = None
        plot = InteractiveMapPlot(
            projection=Miller(), ra_min=30, ra_max=60, dec_min=-10, dec_max=20,
            resolution=300, style=style,
        )
        plot.canvas.markers(
            np.asarray([44., 45., 46.]), np.asarray([5., 5., 5.]),
            MarkerStyle(symbol="circle", fill="red", stroke=None, size=8),
            metadata=[{"object_id": f"sampler:{index}"} for index in range(3)],
        )
        scene = plot.compile_scene()
        exported = export_scene_html(
            scene, tmp_path / "scene.html", data_mode="external", library_mode="directory",
        )
        script = pipeline._legacy_plotly_script(
            exported.html_path.read_text(encoding="utf-8"),
            "small catalog sampler",
        )
        legacy = plot.to_plotly().to_html(include_plotlyjs=False, full_html=True)
        (tmp_path / "legacy.html").write_text(
            legacy.replace("</head>", script + "</head>", 1), encoding="utf-8",
        )
        pipeline._write_source_oracle(scene, tmp_path, pipeline._source_batches(plot.canvas))
        # This control measures actual cold/warm browser pages only. The
        # unrelated dense-index early-input probe cannot operate on three
        # eager trace rows. Record UNKNOWN, never invented latency/identity.
        monkeypatch.setattr(pipeline, "_measure_interaction", lambda *args: {
            "grid_warm_ms": None,
            "unmeasured_reason": "cold-output unit control; dense interaction not measured",
        })
        result = pipeline._run_catalog_browser(tmp_path, 1)
        assert result["status"] == "measured", result
        assert result["interaction"]["first_click_identity_unmeasured"] == 1
        assert result["interaction"]["first_click_identity_pass"] == 0
        for series in (result, result["legacy_same_scene"]):
            assert len(series["raw_cold_repeats_ms"]) == 5
            assert series["cold_start_ms"] == series["raw_cold_repeats_ms"][0]
            pipeline._validate_cold_browser_series(series, "synthetic-sampler-control")
        (tmp_path / "small-sampler-result.json").write_text(json.dumps({
            "fixture": "3-row controlled native Scene; not BIG_SKY acceptance", "result": result,
        }, indent=2), encoding="utf-8")

    def test_native_browser_result_retains_serializable_oracle_provenance(
        self, tmp_path
    ):
        result = pipeline.run_native_browser_benchmark(
            1001, 1, 120, oracle_evidence_root=tmp_path / "oracle"
        )
        assert result["status"] == "measured"
        assert len(result["raw_cold_repeats_ms"]) == 5
        assert result["cold_start_ms"] == result["raw_cold_repeats_ms"][0]
        assert result["cold_start_median_ms"] == pipeline.percentile(
            result["raw_cold_repeats_ms"], 50,
        )
        assert result["cold_start_p95_ms"] == pipeline.percentile(
            result["raw_cold_repeats_ms"], 95,
        )
        assert result["source_oracle_provenance"]["retained"] is True
        assert "source_oracle" not in result
        assert "source_oracle_directory" not in result
        (tmp_path / "native-browser-result.json").write_text(
            json.dumps(result, indent=2), encoding="utf-8",
        )

    def test_direct_read_requires_a_fresh_event_of_the_requested_kind(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pipeline._launch_browser(pw)
            try:
                page = browser.new_page()
                page.evaluate("""() => {
                    window.__events = [{type:'click', sourceRow:1}, {type:'hover', sourceRow:2}];
                }""")
                assert pipeline._fresh_event(page, "click", 1) is None
                page.evaluate("window.__events.push({type:'click', sourceRow:3, customdata:['b']})")
                assert pipeline._fresh_event(page, "click", 1) == {
                    "type": "click", "sourceRow": 3, "customdata": ["b"]
                }
            finally:
                browser.close()

    @pytest.mark.parametrize("direct, fallback", [(False, False), (True, False), (True, True)])
    def test_real_browser_picks_match_persisted_source_oracle(self, direct, fallback, monkeypatch):
        from playwright.sync_api import sync_playwright

        if fallback:
            monkeypatch.setattr(pipeline, "_fresh_event", lambda *args: None)

        with (
            pipeline._native_browser_fixture(1001, 120) as fixture,
            sync_playwright() as playwright,
        ):
            browser = pipeline._launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1000, "height": 500})
                result = pipeline._measure_interaction(
                    page, fixture["source_url"], 60_000, fixture["source_oracle"],
                    direct_read=direct,
                )
                if direct:
                    from benchmarks.audit_navigation import verify_transport

                    verify_transport(result)
                    assert len(result["event_roundtrips"]) == 4
                    for detail in result["event_roundtrips"]:
                        assert 0 <= detail["dispatch_ms"] <= detail["total_ms"]
                        if fallback:
                            assert detail["waited"] is True
                    assert result["post_zoom_pick_ms"] == result["event_roundtrips"][-1]["total_ms"]
                assert result["first_click_identity"] is True
                assert set(result["early_input_evidence"]) == {"hover", "click"}
                print(
                    {
                        "early_input": {
                            kind: {
                                "status": evidence["status"],
                                "reason": evidence["reason"],
                            }
                            for kind, evidence in result["early_input_evidence"].items()
                        }
                    }
                )
                for kind, evidence in result["early_input_evidence"].items():
                    if evidence["status"] == "failed":
                        assert evidence["reason"]
                        assert result[f"early_{kind}_identity"] is None
                        assert result[f"early_{kind}_ms"] is None
                    else:
                        assert evidence["timing"]["input_trusted"] is True
                        assert evidence["timing"]["index_built_at_arm"] is False
                        assert evidence["timing"]["index_built_at_handler"] is False
                assert result["post_pan_pick_identity"] is True
                assert result["post_zoom_pick_identity"] is True, json.dumps(
                    result["oracle_verifications"][-1]
                )
                if direct:
                    result["oracle_verifications"][-1]["actual"]["down"]["seq"] -= 1
                    with pytest.raises(ValueError, match="unbound"):
                        verify_transport(result)
            finally:
                browser.close()

    def test_fixture_persists_original_source_identities(self, tmp_path):
        pipeline._run_native_fixture_worker(8, tmp_path)
        oracle = pipeline._load_source_oracle(tmp_path)
        assert len(oracle) == 1
        assert list(oracle[0]["metadata"]["object_id"]) == [
            f"syn:{i}" for i in range(8)
        ]
        assert oracle[0]["layer_id"]

    def test_separate_pick_gestures_do_not_trigger_plotly_double_click_reset(self):
        from playwright.sync_api import sync_playwright

        with (
            pipeline._native_browser_fixture(1001, 120) as fixture,
            sync_playwright() as playwright,
        ):
            browser = pipeline._launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1000, "height": 500})
                page.goto(fixture["source_url"])
                page.wait_for_function(
                    "document.body.dataset.starplotRendered === 'true'"
                )
                page.evaluate("""async () => {
                    const gd = document.getElementById('starplot-chart');
                    // Extend the normal gesture window to make the same
                    // reset race deterministic on a busy CI host.
                    gd._context.doubleClickDelay = 1000;
                    await Plotly.relayout(gd, {'xaxis.range': [100, 4196]});
                }""")
                page.mouse.click(350, 250)
                pipeline._wait_single_gesture(page, 10_000)
                page.mouse.click(360, 260)
                page.evaluate(
                    "() => new Promise(resolve => requestAnimationFrame(resolve))"
                )
                assert page.evaluate(
                    "document.getElementById('starplot-chart')._fullLayout.xaxis.range"
                ) == [100, 4196]
            finally:
                browser.close()

    def test_source_fixture_rejects_pretransport_identity_corruption(self, tmp_path):
        from dataclasses import replace

        from starplot import Miller
        from starplot.interactive import InteractiveMapPlot
        from starplot.interactive.scene import ColumnarData
        from starplot.styles.elements import MarkerStyle

        plot = InteractiveMapPlot(
            projection=Miller(),
            ra_min=0,
            ra_max=360,
            dec_min=-90,
            dec_max=90,
            resolution=128,
        )
        plot.canvas.markers(
            np.array([30.0, 60.0]),
            np.array([0.0, 0.0]),
            MarkerStyle(symbol="circle", stroke=None),
            gid="stars",
            sizes=[4.0, 4.0],
            colors=["red", "red"],
            opacity_values=[1.0, 1.0],
            metadata=pipeline._build_marker_metadata(2),
        )
        source = pipeline._source_batches(plot.canvas)
        scene = plot.compile_scene()
        layers = list(scene.layers)
        for index, layer in enumerate(layers):
            if "object_id" in layer.data.columns:
                columns = dict(layer.data.columns)
                columns["object_id"] = np.array(["corrupt", "syn:1"])
                layers[index] = replace(layer, data=ColumnarData(columns, 2))
        with pytest.raises(ValueError, match="source identity changed"):
            pipeline._write_source_oracle(
                replace(scene, layers=tuple(layers)), tmp_path, source
            )

    def test_oracle_can_be_retained_after_temporary_fixture_is_removed(self, tmp_path):
        source = tmp_path / "temporary"
        source.mkdir()
        pipeline._run_native_fixture_worker(8, source)
        retained = tmp_path / "retained"
        provenance = pipeline._retain_source_oracle(source, retained)
        assert provenance["sha256"].startswith("sha256:")
        assert provenance["directory"] == str(retained)
        assert (retained / "source-oracle.npz").read_bytes() == (
            source / "source-oracle.npz"
        ).read_bytes()

    def test_independent_oracle_checks_layer_source_row_and_metadata(self):
        oracle = [
            {
                "layer_id": "stars",
                "x": np.array([10.0, 11.0]),
                "y": np.array([10.0, 10.0]),
                "size": np.array([4.0, 4.0]),
                "stroke_width": 0.0,
                "symbol": "circle",
                "fields": ["object_id"],
                "metadata": {"object_id": np.array(["syn:0", "syn:1"])},
            }
        ]
        geometry = {"offset": [0.0, 0.0], "x": [0.0, 1.0], "y": [0.0, 1.0]}
        expected = pipeline._source_oracle_pick(oracle, geometry, [11.0, 10.0])
        event = {
            "layerId": "stars",
            "sourceRow": 1,
            "x": 11.0,
            "y": 10.0,
            "customdata": ["syn:1"],
        }
        assert pipeline._source_identity_match(expected, event) is True
        for key, value in [
            ("layerId", "wrong-layer"),
            ("sourceRow", 0),
            ("customdata", ["syn:0"]),
        ]:
            corrupt = {**event, key: value}
            assert pipeline._source_identity_match(expected, corrupt) is False
        assert pipeline._source_identity_match(None, event) is None

    def test_oracle_finds_source_member_without_adapter_grid(self):
        oracle = [
            {
                "layer_id": "stars",
                "x": np.array([10.0, 10.1]),
                "y": np.array([10.0, 10.0]),
                "size": np.array([4.0, 4.0]),
                "stroke_width": 0.0,
                "symbol": "circle",
                "fields": ["object_id"],
                "metadata": {"object_id": np.array(["aim", "missing-grid-member"])},
            }
        ]
        expected = pipeline._source_oracle_pick(
            oracle,
            {"offset": [0.0, 0.0], "x": [0.0, 1.0], "y": [0.0, 1.0]},
            [10.1, 10.0],
        )
        assert expected["customdata"] == ["missing-grid-member"]

    @pytest.mark.parametrize(
        "change",
        [
            {"x": True},
            {"y": False},
            {"customdata": [True, 0]},
            {"customdata": [1, False]},
        ],
    )
    def test_identity_oracle_rejects_boolean_numeric_substitution(self, change):
        expected = {
            "layerId": "stars",
            "sourceRow": 0,
            "x": 1.0,
            "y": 0.0,
            "customdata": [1, 0],
        }
        assert (
            pipeline._source_identity_match(expected, {**expected, **change}) is False
        )

    def test_identity_oracle_preserves_boolean_metadata_without_numeric_aliases(self):
        expected = {
            "layerId": "stars",
            "sourceRow": 0,
            "x": 1.0,
            "y": 0.0,
            "customdata": [True, False],
        }
        assert pipeline._source_identity_match(expected, expected) is True
        assert (
            pipeline._source_identity_match(
                expected, {**expected, "customdata": [1, 0]}
            )
            is False
        )

    def test_oracle_rejects_pointer_outside_persisted_native_clip(self):
        oracle = [
            {
                "layer_id": "stars",
                "x": np.array([10.0]),
                "y": np.array([10.0]),
                "size": np.array([4.0]),
                "stroke_width": 0.0,
                "symbol": "circle",
                "fields": ["object_id"],
                "metadata": {"object_id": np.array(["edge"])},
                "clip_bounds": {
                    "x_min": 0.0,
                    "x_max": 10.0,
                    "y_min": 0.0,
                    "y_max": 10.0,
                },
            }
        ]
        assert (
            pipeline._source_oracle_pick(
                oracle,
                {"offset": [0.0, 0.0], "x": [0.0, 1.0], "y": [0.0, 1.0]},
                [11.0, 10.0],
            )
            is None
        )

    @pytest.mark.parametrize(
        "passed,unmeasured,samples",
        [(1, 4, 5), (5, 0, 6), (True, 0, 5), (5, -1, 5), (5, 0, None)],
    )
    def test_partial_or_invalid_identity_counts_fail_closed(
        self, passed, unmeasured, samples
    ):
        after = _base_after()
        interaction = after["native_pipeline"]["browser"]["interaction"]
        interaction.update(
            samples=samples,
            early_hover_identity_pass=passed,
            early_hover_identity_unmeasured=unmeasured,
        )
        failures, log = pipeline._evaluate_gates(_base_before(), after)
        assert (
            _gate(log, "native_interaction_early_hover_identity")[0]["verdict"]
            == "FAIL"
        )
        assert failures

    def test_all_pass_records_entries(self):
        failures, log = pipeline._evaluate_gates(_base_before(), _base_after())
        identity_entries = [
            entry for entry in log if str(entry.get("gate", "")).endswith("_identity")
        ]
        assert len(identity_entries) == 6
        assert all(entry["verdict"] == "PASS" for entry in identity_entries)
        assert not any("interaction" in failure for failure in failures)

    def test_wrong_identity_fails(self):
        after = _base_after()
        after["native_pipeline"]["browser"]["interaction"][
            "first_click_identity_fail"
        ] = 1
        failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "native_interaction_first_click_identity")
        assert entries[0]["verdict"] == "FAIL"
        assert entries[0]["failures_count"] == 1
        assert any("wrong identity" in f for f in failures)

    def test_unmeasured_identity_fails_closed(self):
        after = _base_after()
        after["native_pipeline"]["browser"]["interaction"] = {
            "samples": 5,
            "identity_ready_ms_p95": 1000.0,
            "early_hover_ms_median": 50.0,
            "early_click_ms_median": 60.0,
            "post_pan_pick_ms_p95": 20.0,
            "post_zoom_pick_ms_p95": 25.0,
            "early_hover_identity_pass": 0,
            "early_hover_identity_fail": 0,
            "early_hover_identity_unmeasured": 5,
        }
        failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "native_interaction_early_hover_identity")
        assert entries[0]["verdict"] == "FAIL"
        assert any("no probe resolved identity" in f for f in failures)

    def test_identity_ready_p95_gate(self):
        after = _base_after()
        after["native_pipeline"]["browser"]["interaction"]["identity_ready_ms_p95"] = (
            60_000.0
        )
        failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "native_interaction_identity_ready_p95")
        assert entries[0]["verdict"] == "FAIL"
        assert entries[0]["threshold"] == 15_000
        assert any("identity_ready" in f for f in failures)


class TestComparabilityChecks:
    def test_old_helper_excluding_fingerprint_scope_is_explicitly_blocked(self):
        after = _base_after()
        after["provenance"]["source"]["fingerprint_scope"] = [
            "benchmarks/interactive_scene_pipeline.py",
            "pyproject.toml",
            "src/starplot/** (tracked files)",
        ]
        checks, failures = pipeline._comparability_checks(_base_before(), after)
        check = next(c for c in checks if c["check"] == "candidate_source_scope")
        assert check["verdict"] == "BLOCKED"
        assert any(
            "candidate source fingerprint scope" in failure for failure in failures
        )

    def test_early_input_helper_bytes_participate_in_source_fingerprint(
        self, tmp_path, monkeypatch
    ):
        helper = "benchmarks/interactive_early_input.py"
        main = "benchmarks/interactive_scene_pipeline.py"
        (tmp_path / "benchmarks").mkdir()
        (tmp_path / main).write_bytes(b"main")
        (tmp_path / helper).write_bytes(b"before")
        monkeypatch.setattr(pipeline, "_REPOSITORY_ROOT", tmp_path)
        monkeypatch.setattr(
            pipeline,
            "_git_output",
            lambda *args: "\n".join(path for path in (main, helper) if path in args),
        )
        monkeypatch.setattr(
            pipeline,
            "_git_bytes",
            lambda *args: (tmp_path / args[-1].split(":", 1)[-1]).read_bytes(),
        )
        before = pipeline._source_fingerprint()
        assert pipeline._source_fingerprint_at_revision("HEAD") == before
        (tmp_path / helper).write_bytes(b"after")
        assert pipeline._source_fingerprint() != before
        assert pipeline._source_fingerprint_at_revision("HEAD") != before
        assert helper in pipeline._SOURCE_FINGERPRINT_SCOPE

    @pytest.mark.parametrize(
        "field,value",
        [
            ("identity_fields", []),
            ("delivery", "inline"),
            ("lifecycle", ["figure", "serialize"]),
            ("route", "native-recorded-canvas"),
            ("point_count", 2000),
            ("viewport", "4096-axes"),
        ],
    )
    def test_historical_contract_mismatch_blocks_only_affected_metric(
        self, field, value
    ):
        import copy

        before, after = _base_before(), _base_after()
        before["measurement_contracts"] = copy.deepcopy(before["measurement_contracts"])
        before["measurement_contracts"]["peak_rss"][field] = value
        failures, log = pipeline._evaluate_gates(before, after)
        entry = _gate(log, "peak_rss")[0]
        assert entry["verdict"] == "BLOCKED"
        assert field in entry["reason"]
        assert _gate(log, "browser_complete_render")[0]["verdict"] == "PASS"
        checks, _ = pipeline._comparability_checks(before, after)
        assert any(
            c["check"] == "measurement_contract.peak_rss" and c["verdict"] == "BLOCKED"
            for c in checks
        )
        assert any("peak_rss BLOCKED" in f for f in failures)

    def test_missing_historical_contract_cannot_be_a_ratio_pass(self):
        before = _base_before()
        del before["measurement_contracts"]
        _, log = pipeline._evaluate_gates(before, _base_after())
        assert _gate(log, "peak_rss")[0]["verdict"] == "BLOCKED"

    @pytest.mark.parametrize("field", ["route", "point_count", "viewport"])
    def test_matching_but_incomplete_contract_is_still_blocked(self, field):
        before, after = _base_before(), _base_after()
        del before["measurement_contracts"]["peak_rss"][field]
        del after["measurement_contracts"]["peak_rss"][field]
        _, log = pipeline._evaluate_gates(before, after)
        assert _gate(log, "peak_rss")[0]["verdict"] == "BLOCKED"

    def test_environment_keys_recorded(self):
        checks, failures = pipeline._comparability_checks(_base_before(), _base_after())
        assert failures == []
        env_checks = [c for c in checks if c["check"].startswith("environment.")]
        assert len(env_checks) == len(pipeline._COMPARABLE_ENVIRONMENT_KEYS) + 1
        engine = [c for c in checks if c["check"].endswith("engine_version")]
        assert engine[0]["verdict"] == "PASS"
        assert engine[0]["blocking"] is False

    def test_environment_mismatch_blocks(self):
        before = _base_before()
        before["environment"]["numpy"] = "1"
        checks, failures = pipeline._comparability_checks(before, _base_after())
        env = [c for c in checks if c["check"] == "environment.numpy"]
        assert env[0]["verdict"] == "FAIL"
        assert any("environment.numpy" in f for f in failures)

    def test_browser_engine_drift_is_nonblocking(self):
        before = _base_before()
        before["environment"]["browser"] = "150.0.0"
        checks, failures = pipeline._comparability_checks(before, _base_after())
        engine = [c for c in checks if c["check"].endswith("engine_version")]
        assert engine[0]["verdict"] == "WARN"
        assert engine[0]["blocking"] is False
        assert failures == []

    def test_same_evaluator_for_report_and_compare(self):
        before = _base_before()
        before["environment"]["numpy"] = "1"
        report = pipeline.build_gate_report(before, _base_after())
        compare_failures = pipeline.compare_results(before, _base_after())
        assert report["comparability_failures"] == compare_failures
        assert report["verdict"] == "FAIL"
        env = [c for c in report["comparability"] if c["check"] == "environment.numpy"]
        assert env and env[0]["verdict"] == "FAIL"


class TestEngineConsistency:
    def test_mixed_engine_versions_fail(self):
        after = _base_after()
        after["native_pipeline"]["browser"]["engine_version"] = "150.0.0"
        failures, log = pipeline._evaluate_gates(_base_before(), after)
        entries = _gate(log, "browser_engine_consistency")
        assert entries[0]["verdict"] == "FAIL"
        assert any("engine versions differ" in f for f in failures)

    def test_single_engine_passes(self):
        _failures, log = pipeline._evaluate_gates(_base_before(), _base_after())
        entries = _gate(log, "browser_engine_consistency")
        assert entries[0]["verdict"] == "PASS"
