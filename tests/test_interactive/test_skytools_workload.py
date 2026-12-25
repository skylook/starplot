"""The real-service fixture preserves source rows, styles, and business IDs."""

import pytest

from benchmarks.skytools_workload import (
    align_source_rows,
    build_plot,
    frontend_style,
    write_source_oracle,
)


@pytest.mark.parametrize(
    "magnitude, expected", [(-1, (6.8, 1.125)), (6, (1.2, 0.3)), (10, (1, 0.3))]
)
def test_frontend_style_preserves_canvas_radius_and_alpha(magnitude, expected):
    # The production frontend expresses radius, whereas canvas.markers takes diameter.
    assert frontend_style(magnitude) == pytest.approx(expected)


def test_source_identity_alignment_preserves_below_horizon_rows():
    stars = [
        {"ra": 15.0, "dec": 2.0, "mag": 1.0, "alt": -20, "name": ""},
        {"ra": 30.0, "dec": 3.0, "mag": 6.0, "alt": 40, "name": "B"},
    ]
    sources = [
        {"id": 12, "ra": 15.0, "dec": 2.0, "mag": 1.0},
        {"id": 13, "ra": 30.0, "dec": 3.0, "mag": 6.0},
    ]
    aligned = align_source_rows(stars, sources)
    assert [row["object_id"] for row in aligned] == ["hyg:12", "hyg:13"]
    assert [row["source_row"] for row in aligned] == [0, 1]
    assert aligned[0]["alt"] == -20
    assert "object_id" not in stars[0]


@pytest.mark.parametrize("defect", ["count", "order", "duplicate", "coordinate"])
def test_source_identity_alignment_fails_closed(defect):
    stars = [{"ra": 15.0, "dec": 2.0, "mag": 1.0}] * 2
    sources = [
        {"id": 12, "ra": 15.0, "dec": 2.0, "mag": 1.0},
        {"id": 13, "ra": 15.0, "dec": 2.0, "mag": 1.0},
    ]
    if defect == "count":
        sources.pop()
    elif defect == "order":
        sources[0]["mag"] = 2
    elif defect == "coordinate":
        sources[1]["ra"] = 16
    else:
        sources[1]["id"] = 12
    with pytest.raises(ValueError):
        align_source_rows(stars, sources)


def test_plot_input_keeps_rows_identity_styles_and_effective_canvas_alpha(monkeypatch):
    import numpy as np

    import starplot.interactive

    class Canvas:
        def markers(self, xs, ys, style, **kwargs):
            self.marker_input = xs, ys, kwargs

        def _to_display(self, x, y):
            return x, y

        def text(self, *args, **kwargs):
            self.label_input = args, kwargs

    class Plot:
        def __init__(self, **kwargs):
            self.canvas = Canvas()
            self.configuration = kwargs

    monkeypatch.setattr(starplot.interactive, "InteractiveZenithPlot", Plot)
    rows = [
        {
            "ra": 15,
            "dec": 2,
            "mag": -1,
            "alt": -20,
            "name": "hidden",
            "object_id": "hyg:12",
        },
        {"ra": 30, "dec": 3, "mag": 1, "alt": 40, "name": "B", "object_id": "hyg:13"},
    ]
    plot, labels = build_plot({"rows": rows, "ephemeris": "/local/production.bsp"})
    xs, ys, columns = plot.canvas.marker_input
    assert isinstance(xs, np.ndarray) and isinstance(ys, np.ndarray)
    assert list(xs) == [15, 30]
    assert columns["sizes"] == pytest.approx([6.8, 5.2])
    assert list(columns["opacity_values"]) == pytest.approx([1, 0.875])
    assert [row["object_id"] for row in columns["metadata"]] == ["hyg:12", "hyg:13"]
    assert labels == 1
    assert plot.configuration["ephemeris"] == "/local/production.bsp"


def test_source_oracle_binds_actual_caller_rows_before_transport(tmp_path):
    import numpy as np

    from benchmarks.interactive_scene_pipeline import _load_source_oracle
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.styles import MarkerStyle

    plot = InteractiveMapPlot(projection=Miller(), resolution=64)
    metadata = [
        {"object_id": "hyg:12", "name": "", "magnitude": 1.0},
        {"object_id": "hyg:13", "name": "B", "magnitude": 6.0},
    ]
    plot.canvas.markers(
        np.asarray([15.0, 30.0]),
        np.asarray([2.0, 3.0]),
        MarkerStyle(symbol="circle", stroke=None),
        gid="skytools-stars",
        sizes=[5.2, 1.2],
        metadata=metadata,
    )
    scene = write_source_oracle(plot, tmp_path)
    oracle = _load_source_oracle(tmp_path)
    assert len(oracle) == 1
    assert list(oracle[0]["metadata"]["object_id"]) == ["hyg:12", "hyg:13"]
    assert list(oracle[0]["metadata"]["name"]) == ["", "B"]
    assert list(oracle[0]["metadata"]["magnitude"]) == [1.0, 6.0]
    layer = next(layer for layer in scene.layers if "object_id" in layer.data.columns)
    assert oracle[0]["layer_id"] == layer.id
    assert len(oracle[0]["x"]) == layer.data.row_count == 2
