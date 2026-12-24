import pytest

from benchmarks.paired_early_recheck import adjudicate


@pytest.mark.parametrize(
    ("new_time", "valid", "verdict"),
    [(120.0, True, "PASS"), (120.01, True, "FAIL"), (80.0, False, "BLOCKED")],
)
def test_paired_early_gate_preserves_ratio_and_rejects_missing_identity(new_time, valid, verdict):
    def row(index, elapsed, exact):
        layer = "layer-0"
        expected = {"layerId": layer, "sourceRow": 0, "x": 1, "y": 2, "customdata": ["s"]}
        timing = {
            "render_at_ms": 1, "armed_at_ms": 2, "dispatch_at_ms": 3,
            "handler_started_at_ms": 5, "emitted_at_ms": 6, "warmed_at_ms": 4,
            "driver_elapsed_ms": elapsed, "input_trusted": True,
            "target_layers_at_arm": {layer: [1, 0]},
            "target_layers_at_handler": {layer: [1, 1]},
            "target_layers_after_warm": {layer: [1, 1]},
        }
        host = {"limits": {"CPU_Speed_Limit": 100, "CPU_Scheduler_Limit": 100}}
        return {
            "pair": index, "before": host, "after": host,
            "gestures": {"hover": {
                "source_verification": {"expected": expected},
                "target_layer_evidence": {
                    "identity": exact, "event": expected, "driver_elapsed_ms": elapsed,
                },
                "timing": timing,
            }},
        }

    rows = {
        "v021": [row(i, 100, True) for i in range(1, 6)],
        "v023": [row(i, new_time, valid or i != 5) for i in range(1, 6)],
    }
    result = adjudicate(rows, "hover")
    assert result["verdict"] == verdict
    assert result["ratio_max"] == 1.2
    assert result["absolute_ms_max"] == 10_000
    assert len(result["raw"]["v023"]) == 5
