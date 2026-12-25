"""Fixed-viewport Figure subset, not interactive/browser parity acceptance."""

from dataclasses import replace

import numpy as np
import pytest

from starplot.interactive.canvas import DeferredMarkerBatch, RecordingCanvas
from starplot.interactive.plotly_adapter import PlotlySceneAdapter
from starplot.interactive.scene import ColumnarData, InteractionPolicy
from starplot.svg.elements import Group, Line, Polygon, Polyline, Text
from tests.test_interactive.test_canvas_bridge import canvas


def native_scene(sizes=(0, 0.01, 0.25, 0.75, 1, 4), *, symbol="circle", attrs=None):
    target = canvas(RecordingCanvas)
    target.layout.axes.elements = []
    target.style = target.style.extend({"axes": {"border": None}})
    target.layout.axes_border.elements = []
    count = len(sizes)
    target.layout.axes.elements.append(
        (
            1,
            DeferredMarkerBatch(
                np.full(count, -1.0),
                np.full(count, 50.0),
                sizes,
                ["red"] * count,
                np.ones(count),
                symbol,
                gid="native-stars",
                attrs=attrs or {"stroke": "none", "stroke-width": 0},
            ),
        )
    )
    return target, target.compile_scene()


def render(scene):
    return PlotlySceneAdapter().render(scene)


def test_native_sparse_arrays_are_unclamped_and_outside_center_survives():
    _, scene = native_scene()
    figure = render(scene)
    trace = figure.data[0]
    assert trace.type == "scatter"
    np.testing.assert_allclose(trace.marker.size, [0.01, 0.25, 0.75, 1, 4])
    assert all(x < scene.viewport["data_bounds"]["x_min"] for x in trace.x)
    assert trace.cliponaxis is True
    assert trace.marker.sizemin == 0
    assert trace.marker.sizeref == 1
    assert trace.marker.sizemode == "diameter"
    assert figure.layout.xaxis.fixedrange is True
    assert figure.layout.yaxis.fixedrange is True
    assert figure.layout.autosize is False
    assert figure.layout.dragmode is False
    assert figure.layout.meta["starplot_native_limitations"]["navigation"] == "disabled"
    assert not scene.layers[-1].data["size"].flags.writeable


@pytest.mark.parametrize("sizes", [(0,), (0, 0, 0)])
def test_zero_only_batch_cannot_create_phantom_marker(sizes):
    _, scene = native_scene(sizes)
    assert len(render(scene).data) == 0


def test_zero_filter_preserves_source_row_and_hover_identity():
    _, scene = native_scene((0, 4, 0, 8))
    layer = scene.layers[-1]
    layer = replace(
        layer,
        data=ColumnarData.from_mapping(
            {**layer.data.columns, "object_id": ["zero0", "one", "zero2", "three"]}
        ),
        interaction=InteractionPolicy.HOVER,
        hover_fields=("object_id",),
    )
    scene = replace(scene, layers=(*scene.layers[:-1], layer))
    trace = render(scene).data[0]
    assert list(trace.meta["starplot_source_rows"]) == [1, 3]
    assert np.asarray(trace.customdata).tolist() == [["one"], ["three"]]
    np.testing.assert_array_equal(layer.data["size"], [0, 4, 0, 8])


def test_independent_native_fill_and_stroke_alpha():
    target, _ = native_scene(
        (4, 4),
        attrs={
            "fill-opacity": 0.4,
            "stroke": "blue",
            "stroke-opacity": 0.7,
            "stroke-width": 2,
        },
    )
    batch = target.layout.axes.elements[-1][1]
    target.layout.axes.elements[-1] = (
        1,
        DeferredMarkerBatch(
            batch.x,
            batch.y,
            batch.sizes,
            batch.colors,
            [1, 0.2],
            batch.symbol,
            gid=batch.id,
            attrs=dict(batch.attrs),
        ),
    )
    trace = render(target.compile_scene()).data[0]
    assert list(trace.marker.color) == ["rgba(255,0,0,0.4)", "rgba(255,0,0,0.2)"]
    assert trace.marker.line.color == "rgba(0,0,255,0.7)"
    assert trace.marker.line.width == 2
    assert trace.marker.opacity == 1


def test_dense_has_bounded_gl_trace_and_exact_pixel_arrays():
    _, scene = native_scene(np.full(100_001, 4.0), symbol="square")
    figure = render(scene)
    assert len(figure.data) == 1
    assert figure.data[0].type == "scattergl"
    assert figure.data[0].marker.symbol == "square"
    np.testing.assert_array_equal(figure.data[0].marker.size, np.full(100_001, 4.0))


def test_dense_near_zero_fails_before_any_figure_is_created(monkeypatch):
    import plotly.graph_objects as go

    _, scene = native_scene(np.full(1001, 0.01))
    monkeypatch.setattr(go, "Figure", lambda *a, **k: pytest.fail("partial Figure"))
    with pytest.raises(
        NotImplementedError, match=r"Plotly Figure.*subpixel.*node-.*layer-"
    ):
        render(scene)


@pytest.mark.parametrize("feature", ["opacity", "symbol", "text", "clip"])
def test_unsupported_native_features_fail_explicitly(feature):
    target, _ = native_scene((4,))
    if feature == "opacity":
        child = target.layout.axes.elements[-1][1]
        target.layout.axes.elements[-1] = (
            1,
            Group(attrs={"opacity": 0.5}, children=[child]),
        )
    elif feature == "symbol":
        target, _ = native_scene((4,), symbol="star")
    elif feature == "text":
        target.layout.axes.elements.append((2, Text(x=10, y=10, text="baseline")))
    else:
        target.background_element.points = [(0, 0), (80, 0), (40, 90), (0, 0)]
    with pytest.raises(NotImplementedError, match="Plotly Figure"):
        render(target.compile_scene())


def test_solid_sparse_line_and_polygon():
    target, _ = native_scene((4,))
    target.layout.axes.elements.extend(
        [
            (
                2,
                Line(
                    x1=10,
                    y1=10,
                    x2=30,
                    y2=30,
                    attrs={
                        "stroke": "blue",
                        "stroke-width": 2,
                        "stroke-linecap": "round",
                    },
                ),
            ),
            (
                3,
                Polygon(
                    points=[(10, 10), (30, 10), (20, 30)],
                    attrs={"fill": "green", "stroke": "none"},
                ),
            ),
        ]
    )
    figure = render(target.compile_scene())
    assert [t.mode for t in figure.data] == ["markers", "lines", "lines"]
    assert figure.data[-1].fill == "toself"


@pytest.mark.parametrize(
    "element",
    [
        Polyline(points=[(10, 10), (30, 10), (20, 30)], attrs={"fill": "red"}),
        Polygon(points=[(10, 10), (30, 30), (30, 10), (10, 30)], attrs={"fill": "red"}),
    ],
)
def test_nontrivial_sparse_fill_is_not_silently_reinterpreted(element):
    target, _ = native_scene((4,))
    target.layout.axes.elements.append((2, element))
    with pytest.raises(NotImplementedError, match="Plotly Figure"):
        render(target.compile_scene())


def test_raw_hover_identity_is_separate_from_escaped_presentation():
    _, scene = native_scene((4,))
    layer = scene.layers[-1]
    layer = replace(
        layer,
        data=ColumnarData.from_mapping(
            {**layer.data.columns, "object_id": ["A<b>"], "magnitude": [1.25]}
        ),
        interaction=InteractionPolicy.HOVER,
        hover_fields=("object_id", "magnitude"),
    )
    scene = replace(scene, layers=(*scene.layers[:-1], layer))
    trace = render(scene).data[0]
    assert trace.customdata[0][0] == "A<b>"
    assert trace.customdata[0][1] == 1.25
    assert "A&lt;b&gt;" in trace.text[0]


def test_html_stays_fail_closed_for_unsupported_layers(tmp_path):
    from starplot.interactive.web_export import export_scene_html

    # Sparse circle markers are inside the bounded HTML subset now; an
    # unsupported marker symbol must still fail before any artifact.
    _, scene = native_scene((4,), symbol="star")
    with pytest.raises(NotImplementedError, match="native-display"):
        export_scene_html(scene, tmp_path / "native.html")
    assert not list(tmp_path.iterdir())


def test_late_refusal_does_not_materialize_earlier_layers(monkeypatch):
    """Pass-1 representability must precede per-row payload work.

    A scene whose last node is unrepresentable used to build every earlier
    layer's per-row colors/hover text first — at catalog scale that was a
    ~minute of wasted work inside an adapter that always refuses.  Counting
    per-cell color conversions proves the big layer never materialized.
    """
    from starplot.interactive import native_plotly

    sizes = np.full(100_001, 4.0)
    target, _ = native_scene(sizes)
    # An unrepresentable node after the dense markers: text is outside the
    # proven Figure subset, so the whole render must refuse at node level.
    target.layout.axes.elements.append(
        (2, Text(x=10, y=10, text="baseline", attrs={"fill": "red"}))
    )
    scene = target.compile_scene()

    calls = 0
    real_rgba = native_plotly._rgba

    def counting_rgba(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_rgba(*args, **kwargs)

    monkeypatch.setattr(native_plotly, "_rgba", counting_rgba)
    with pytest.raises(NotImplementedError, match="Plotly Figure"):
        render(scene)
    # A handful of paint-color conversions per node at most — never one per
    # row of the 100k marker layer.
    assert calls < 100
