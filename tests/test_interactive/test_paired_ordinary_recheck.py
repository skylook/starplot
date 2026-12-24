import pytest

from benchmarks.paired_ordinary_recheck import METRIC, adjudicate

FIXTURE = {"arrow_payload_bytes": 27800}


def rows(new_seconds):
    def row(index, elapsed):
        return {
            "pair": index,
            "sample": {
                **FIXTURE,
                "point_count": 5000,
                METRIC: elapsed,
                "legacy_renderer_preparation_seconds": elapsed / 2,
                "plotly_construction_seconds": elapsed / 2,
                "legacy_delivery_total_seconds": 10.0,
            },
            **{
                phase: {
                    "limits": {"CPU_Speed_Limit": 100, "CPU_Scheduler_Limit": 100},
                    "load": [2, 2, 2],
                }
                for phase in ("before", "after")
            },
        }

    return {
        v: [row(i, elapsed) for i, elapsed in enumerate(times, 1)]
        for v, times in (
            ("v021", [1] * 5),
            ("v023", [4, new_seconds, 0.5, new_seconds, 6]),
        )
    }


@pytest.mark.parametrize(("elapsed", "verdict"), [(1.10, "PASS"), (1.10001, "FAIL")])
def test_ordinary_uses_compile_plus_figure_median_not_delivery(elapsed, verdict):
    result = adjudicate(rows(elapsed), FIXTURE)
    assert result["threshold"] == 1.10
    assert result["ratio"] == elapsed
    assert result["verdict"] == verdict


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (METRIC, float("nan")),
        (METRIC, 0.01),
        ("point_count", 4999),
        ("arrow_payload_bytes", 1),
    ],
)
def test_ordinary_rejects_invalid_raw_sample(key, value):
    records = rows(1)
    records["v023"][0]["sample"][key] = value
    with pytest.raises(ValueError):
        adjudicate(records, FIXTURE)


def test_ordinary_rejects_hot_or_duplicate_pairs():
    records = rows(1)
    records["v021"][4]["after"]["limits"]["CPU_Speed_Limit"] = 80
    assert adjudicate(records, FIXTURE)["verdict"] == "BLOCKED"
    records["v023"][4]["pair"] = 4
    with pytest.raises(ValueError):
        adjudicate(records, FIXTURE)
