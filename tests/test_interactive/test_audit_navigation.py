import pytest

from benchmarks import audit_navigation as audit


def test_navigation_needs_relayout_and_transformed_clicks(monkeypatch):
    expected = dict(layerId="s", sourceRow=1, x=1, y=2, customdata=["s"])
    monkeypatch.setattr(audit.pipeline, "_source_oracle_pick", lambda *_: expected)
    clicks = [
        dict(
            geometry=dict(x=x, y=y),
            verified=True,
            pointer=[50, 60],
            expected=expected,
            actual=dict(expected, type="click"),
        )
        for x, y in [([0, 1], [0, -1]), ([40, 1], [15, -1]), ([30, 1.1], [8, -1.1])]
    ]
    sample = dict(pan_relayout_ms=1, zoom_relayout_ms=2, oracle_verifications=clicks)
    audit.verify(sample, [])
    for phase in ("pan", "zoom"):
        with pytest.raises(ValueError, match="relayout"):
            audit.verify({**sample, phase + "_relayout_ms": None}, [])
        index = 1 if phase == "pan" else 2
        with pytest.raises(ValueError, match=phase):
            audit.verify(
                dict(
                    sample,
                    oracle_verifications=clicks[:index]
                    + [clicks[index - 1]]
                    + clicks[index + 1 :],
                ),
                [],
            )
    clicks[-1]["actual"]["sourceRow"] = 2
    with pytest.raises(ValueError, match="source"):
        audit.verify(sample, [])
