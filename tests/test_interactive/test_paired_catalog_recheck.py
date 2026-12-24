import pytest

from benchmarks.paired_catalog_recheck import adjudicate


def example(old=1000.0, new=1100.0):
    def row(i, value):
        event = {
            "layerId": "layer",
            "sourceRow": 9,
            "x": 1,
            "y": 2,
            "customdata": ["id"],
        }
        sample = {
            "elapsed_ms": value,
            "expected": event,
            "actual": dict(event),
            "completion_signal": "starplot-product-promise",
        }
        host = {"limits": {"CPU_Speed_Limit": 100, "CPU_Scheduler_Limit": 100}}
        return {
            "pair": i,
            "before": host,
            "after": host,
            "sample": {"cold": dict(sample), "warm": dict(sample)},
        }

    return {
        v: [row(i, t) for i in range(1, 6)] for v, t in (("v021", old), ("v023", new))
    }


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (1000, 1100, "PASS"),
        (1000, 1100.1, "FAIL"),
        (5000, 5000, "PASS"),
        (5000, 5000.1, "FAIL"),
    ],
)
def test_catalog_budgets_preserve_original_thresholds(old, new, expected):
    result = adjudicate(example(old, new))
    assert result["verdict"] == expected
    assert result["limit"] == 1.10
    assert result["p95_limit_ms"] == 5000


def test_catalog_rejects_hot_or_incomplete_evidence():
    rows = example()
    rows["v021"][4]["after"]["limits"]["CPU_Speed_Limit"] = 99
    assert adjudicate(rows)["verdict"] == "BLOCKED"
    rows["v023"].pop()
    with pytest.raises(ValueError, match="missing"):
        adjudicate(rows)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("elapsed_ms", float("nan")),
        ("completion_signal", "plotly-fallback"),
        ("actual", {"sourceRow": 123}),
    ],
)
def test_catalog_rejects_bad_completion_and_identity(field, bad):
    rows = example()
    rows["v023"][2]["sample"]["warm"][field] = bad
    with pytest.raises(ValueError, match="incomplete"):
        adjudicate(rows)
