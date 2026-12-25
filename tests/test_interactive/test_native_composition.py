"""Internal finalized-tree compilation, not unified renderer acceptance."""

from collections.abc import Mapping
from dataclasses import fields, is_dataclass, replace
from types import SimpleNamespace

import numpy as np
import pytest

from starplot.interactive import native_walker
from starplot.interactive.arrow_transport import encode_layer_stream
from starplot.interactive.canvas import DeferredMarkerBatch, RecordingCanvas
from starplot.interactive.native_html import preflight_native_html
from starplot.interactive.scene import final_scene_coordinates
from starplot.styles import MarkerStyle
from starplot.svg import elements as e
from starplot.svg.layout import Composition, RegionPlacement
from tests.test_interactive.test_canvas_bridge import canvas


def entry():
    compile_composition = getattr(native_walker, "compile_composition", None)
    assert callable(compile_composition), "missing finalized Composition compiler entry"
    return compile_composition


def assert_exact(actual, expected):
    """Compare every field, including encodings, palettes and raw column bytes."""
    assert type(actual) is type(expected)
    if isinstance(actual, np.ndarray):
        assert actual.dtype == expected.dtype
        assert actual.shape == expected.shape
        if actual.dtype.hasobject:
            assert actual.tolist() == expected.tolist()
        else:
            assert actual.tobytes() == expected.tobytes()
    elif is_dataclass(actual):
        for field in fields(actual):
            assert_exact(getattr(actual, field.name), getattr(expected, field.name))
    elif isinstance(actual, Mapping):
        assert actual.keys() == expected.keys()
        for key in actual:
            assert_exact(actual[key], expected[key])
    elif isinstance(actual, (tuple, list)):
        assert len(actual) == len(expected)
        for left, right in zip(actual, expected):
            assert_exact(left, right)
    else:
        assert actual == expected


def test_finalized_recording_canvas_matches_default_bytes_without_mutation():
    compile_composition = entry()
    target = canvas(RecordingCanvas)
    target.markers(np.array([30, 45]), np.array([0, 10]), MarkerStyle(fill="red"))
    composition = target.layout.compose(target.style, target.scale)
    svg_before = composition.svg.render().encode()
    expected = native_walker.compile_canvas(target)
    actual = compile_composition(composition)
    assert_exact(actual, expected)
    assert [encode_layer_stream(layer) for layer in actual.layers] == [
        encode_layer_stream(layer) for layer in expected.layers
    ]
    assert composition.svg.render().encode() == svg_before
    assert (
        target.layout.compose(target.style, target.scale).svg.render().encode()
        == svg_before
    )


def source_composition(*, opacity=True, text=True):
    batch = DeferredMarkerBatch(
        [15.0, 31.0],
        [20.0, 46.0],
        [3.0, 4.0],
        ["red", "blue"],
        [1.0, 0.7],
        "circle",
        gid="original-stars",
        attrs={"stroke": "none"},
        metadata=[{"object_id": "original:7"}, {"object_id": "original:3"}],
        dense=True,
    )
    clipped = {"clip-path": "url(#source-clip)"}
    children = [
        e.Defs(
            children=[
                e.ClipPath(
                    id="source-clip",
                    children=[
                        e.Rectangle(x=10, y=12, width=100, height=60),
                    ],
                )
            ]
        ),
        e.Group(id="run-a", attrs=clipped.copy(), children=[batch]),
        e.Line(id="tick", x1=8, y1=20, x2=10, y2=20),
        e.Group(
            id="run-b",
            attrs=clipped.copy(),
            children=[
                e.Line(id="late-line", x1=10, y1=12, x2=110, y2=72),
            ],
        ),
    ]
    if opacity:
        children.append(
            e.Group(
                id="isolated",
                attrs={"opacity": 0.5},
                children=[
                    e.Rectangle(id="isolated-fill", x=120, y=10, width=6, height=7),
                ],
            )
        )
    if text:
        children.extend(
            [
                e.Text(
                    id="attached", x=20, y=25, text="attached", data_anchor=(15, 20)
                ),
                e.Text(id="unattached", x=130, y=15, text="paper"),
            ]
        )
    return Composition(
        e.SVG(width=180, height=100, children=children),
        {"axes": RegionPlacement(10, 12, 100, 60)},
    )


def test_source_frame_preorder_identity_and_one_y_flip():
    compile_composition = entry()
    composition = source_composition()
    svg_before = composition.svg.render().encode()
    batch = composition.svg.children[1].children[0]
    x_before, y_before = batch.x.tobytes(), batch.y.tobytes()
    scene = compile_composition(composition)
    assert scene.projection_info["x_min"] == 10
    assert scene.projection_info["x_max"] == 110
    assert scene.projection_info["y_min"] == 28
    assert scene.projection_info["y_max"] == 88
    assert scene.projection_info["axes_bbox"] == (10 / 180, 0.28, 100 / 180, 0.6)
    nodes = scene.native_display["nodes"]
    assert [node["source_id"] for node in nodes] == [
        None,
        "run-a",
        "original-stars",
        "tick",
        "run-b",
        "late-line",
        "isolated",
        "isolated-fill",
        "attached",
        "unattached",
    ]
    assert nodes[2]["parent"] == nodes[1]["id"]
    assert nodes[2]["geometry"]["dense"] is True
    assert nodes[5]["parent"] == nodes[4]["id"]
    assert nodes[6]["attrs"]["opacity"] == 0.5
    assert nodes[8]["geometry"]["attachment"]["anchor"] == (15.0, 20.0)
    assert "attachment" not in nodes[9]["geometry"]
    assert scene.native_display["version"] == 2
    stars = next(layer for layer in scene.layers if layer.group_id == "original-stars")
    x, y = final_scene_coordinates(stars)
    np.testing.assert_array_equal(x, [15, 31])
    np.testing.assert_array_equal(y, [80, 54])
    assert stars.data["object_id"].tolist() == ["original:7", "original:3"]
    assert scene.clips["source-clip"].points == (
        (10, 88),
        (110, 88),
        (110, 28),
        (10, 28),
        (10, 88),
    )
    assert composition.svg.render().encode() == svg_before
    assert batch.x.tobytes() == x_before and batch.y.tobytes() == y_before


def test_compile_pass_does_not_admit_split_plane_interleaving():
    scene = entry()(source_composition(opacity=False, text=False))
    with pytest.raises(NotImplementedError, match="interleaved paint planes"):
        preflight_native_html(scene)


@pytest.mark.parametrize(
    "invalid, error, message",
    [
        (
            SimpleNamespace(svg=e.SVG(width=1, height=1), placements={}),
            TypeError,
            "requires a Composition",
        ),
        (Composition(e.Group(), {}), TypeError, "requires an SVG root"),
        (
            Composition(e.SVG(width=1, height=1), {}),
            ValueError,
            "requires an axes placement",
        ),
        (
            Composition(e.SVG(width=1, height=1), {"axes": (0, 0, 1, 1)}),
            ValueError,
            "requires an axes placement",
        ),
    ],
)
def test_invalid_typed_inputs(invalid, error, message):
    with pytest.raises(error, match=message):
        entry()(invalid)


@pytest.mark.parametrize(
    "field", ["width", "height", "x", "y", "axes_width", "axes_height"]
)
@pytest.mark.parametrize(
    "bad",
    [float("nan"), float("inf"), float("-inf"), True, np.bool_(False), "10", None, 1j],
)
def test_invalid_numeric_frames_rejected_before_tree_traversal(field, bad):
    compile_composition = entry()
    composition = source_composition()
    # Unsupported content proves validation occurs before Walker traversal.
    composition.svg.children.insert(0, e.Element())
    if field in ("width", "height"):
        setattr(composition.svg, field, bad)
    else:
        name = field.removeprefix("axes_")
        composition = replace(
            composition,
            placements={
                "axes": replace(composition.placements["axes"], **{name: bad}),
            },
        )
    with pytest.raises(ValueError, match="frame must be finite numeric values"):
        compile_composition(composition)


@pytest.mark.parametrize("field", ["width", "height", "axes_width", "axes_height"])
@pytest.mark.parametrize("bad", [0, -1])
def test_nonpositive_layout_sizes_rejected(field, bad):
    compile_composition = entry()
    composition = source_composition()
    if field in ("width", "height"):
        setattr(composition.svg, field, bad)
    else:
        composition = replace(
            composition,
            placements={
                "axes": replace(composition.placements["axes"], **{field[5:]: bad}),
            },
        )
    with pytest.raises(ValueError, match="dimensions must be positive"):
        compile_composition(composition)


def test_numpy_real_frames_are_valid():
    composition = Composition(
        e.SVG(width=np.float64(180), height=np.int64(100)),
        {
            "axes": RegionPlacement(
                np.float32(10), np.int32(12), np.int64(100), np.float64(60)
            )
        },
    )
    scene = entry()(composition)
    assert scene.projection_info["x_min"] == 10
    assert scene.projection_info["y_max"] == 88


def test_negative_origin_retains_existing_scene_frame_refusal():
    composition = replace(
        source_composition(),
        placements={
            "axes": RegionPlacement(-10, 12, 100, 60),
        },
    )
    with pytest.raises(ValueError, match="axes_bbox origin fractions"):
        entry()(composition)


def test_public_plot_explicit_legend_and_pending_pick_finalization():
    compile_composition = entry()
    from starplot import Miller, ObjectStyle
    from starplot.interactive import InteractiveMapPlot

    plot = InteractiveMapPlot(
        projection=Miller(),
        ra_min=30,
        ra_max=60,
        dec_min=-10,
        dec_max=20,
        resolution=300,
    )
    style = ObjectStyle(marker=MarkerStyle(fill="red", size=4))
    plot.marker(
        40,
        5,
        style=style,
        legend_label="Control",
        metadata={"object_id": "control:legend"},
    )
    plot.legend()
    plot.marker(45, 6, style=style, metadata={"object_id": "control:pending"})
    target = plot.canvas
    assert target.layout.legend.elements
    assert target._pending_picks
    unfinalized = target.layout.compose(target.style, target.scale)
    before_flush = compile_composition(unfinalized)
    assert target._pending_picks, "finalized-tree entry must not flush canvas picks"
    assert "control:pending" not in {
        str(value)
        for layer in before_flush.layers
        for value in layer.data.columns.get("object_id", ())
    }
    expected = plot.compile_scene()  # Public owner explicitly flushes scalar picks.
    assert not target._pending_picks
    finalized = target.layout.compose(target.style, target.scale)
    svg_before = finalized.svg.render().encode()
    actual = compile_composition(finalized)
    assert_exact(actual, expected)
    assert "control:pending" in {
        str(value)
        for layer in actual.layers
        for value in layer.data.columns.get("object_id", ())
    }
    assert finalized.svg.render().encode() == svg_before
