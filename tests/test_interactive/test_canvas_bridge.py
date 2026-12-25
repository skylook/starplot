"""Native capture hooks, without catalogs or public interactive wrappers."""

import importlib
import logging
import subprocess
import sys

import numpy as np
import pytest

from starplot.projections import CoordinateReferenceSystem, PlateCarree
from starplot.styles import LegendLocation, MarkerStyle, PlotStyle
from starplot.svg import symbols
from starplot.svg.canvas import Canvas, CoordinateSystem
from starplot.svg.elements import Rectangle


def canvas(cls=Canvas, **kwargs):
    return cls(
        resolution=100,
        projection=PlateCarree(),
        bounds=[10, -40, 80, 40],
        style=PlotStyle(),
        crs=CoordinateReferenceSystem.WNU,
        logger=logging.getLogger(__name__),
        **kwargs,
    )


def recording_class():
    assert importlib.util.find_spec("starplot.interactive.canvas") is not None
    return importlib.import_module("starplot.interactive.canvas").RecordingCanvas


def test_dense_capture_is_one_immutable_node_without_symbol_creation(monkeypatch):
    recording = canvas(recording_class())
    from starplot.svg import symbols

    def forbidden(*args, **kwargs):
        pytest.fail("capture must not expand symbols")

    monkeypatch.setattr(symbols, "create", forbidden)
    count = 100_000
    sizes = [0.25] * count
    style = MarkerStyle(fill="red")
    recording.markers(np.full(count, 45.0), np.zeros(count), style, sizes=sizes)
    batch = recording.layout.axes.elements[-1][1]
    assert batch.row_count == count
    assert len(batch.children) == 0
    sizes[0] = 77
    style.fill = "blue"
    assert batch.sizes[0] == 0.25
    assert batch.colors[0] == "red"
    with pytest.raises(ValueError):
        batch.sizes.setflags(write=True)


def test_unicode_colors_do_not_expand_to_a_gradient_normalization_list(monkeypatch):
    target = canvas(recording_class())
    colors = np.array(["red", "blue", "red"], dtype="U100")
    emit = target._emit_marker_batch

    def inspect_emit(xs, ys, sizes, normalized, *args, **kwargs):
        assert normalized is colors, "Unicode colors were expanded to a full list"
        return emit(xs, ys, sizes, normalized, *args, **kwargs)

    monkeypatch.setattr(target, "_emit_marker_batch", inspect_emit)
    target.markers(np.full(3, 45.0), np.zeros(3), MarkerStyle(), colors=colors)


def test_deferred_unicode_color_snapshot_avoids_full_boxed_list(monkeypatch):
    import starplot.interactive.canvas as capture

    count = 70_001
    colors = np.resize(np.array(["red", "青色", "r\x00ed", "", "😀"], dtype="U100"), count)
    expected = np.array([str(color) for color in colors])
    snapshot = capture.readonly_array
    lengths = np.char.str_len
    observed = 0

    def inspect_snapshot(value, *args, **kwargs):
        if isinstance(value, list):
            assert len(value) < count, "full-row boxed string snapshot"
        return snapshot(value, *args, **kwargs)

    def bounded_lengths(value):
        nonlocal observed
        observed += 1
        assert len(value) <= 65_536, "full-row string-length scratch"
        return lengths(value)

    monkeypatch.setattr(capture, "readonly_array", inspect_snapshot)
    monkeypatch.setattr(capture.np.char, "str_len", bounded_lengths)
    batch = capture.DeferredMarkerBatch(
        np.zeros(count), np.zeros(count), np.ones(count), colors, np.ones(count),
        "circle", gid="colors", attrs={},
    )
    assert observed == 2
    assert batch.colors.dtype == expected.dtype
    np.testing.assert_array_equal(batch.colors, expected)
    colors[0] = "changed"
    np.testing.assert_array_equal(batch.colors, expected)
    with pytest.raises(ValueError):
        np.ndarray.setflags(batch.colors, write=True)


@pytest.mark.parametrize("colors", [
    np.array(["red\x00", "r\x00ed", "青色", "😀", ""], dtype="U100"),
    np.array(["", "\x00", ""], dtype="U100"),
    np.array([], dtype="U100"),
    np.array(["red", "green", "blue", "black"], dtype="U100")[::2],
    np.array(["red", "blue"], dtype=">U100"),
    np.array([b"red", b"blue"], dtype="S10"),
    np.array(["red", None, 2], dtype=object),
    np.array([["red", "blue"], ["green", "black"]]),
])
def test_color_snapshot_preserves_original_string_coercion_and_width(colors):
    from starplot.interactive.canvas import _snapshot_marker_colors

    expected = np.asarray([str(color) for color in colors])
    actual = _snapshot_marker_colors(colors)
    assert actual.dtype == expected.dtype
    np.testing.assert_array_equal(actual, expected)
    with pytest.raises(ValueError):
        np.ndarray.setflags(actual, write=True)


def test_color_snapshot_preserves_one_shot_iteration_and_custom_str():
    from starplot.interactive.canvas import _snapshot_marker_colors

    observed = []

    class Paint:
        def __init__(self, color):
            self.color = color

        def __str__(self):
            observed.append(self.color)
            return self.color

    colors = (Paint(color) for color in ("red", "blue"))
    actual = _snapshot_marker_colors(colors)
    assert list(actual) == observed == ["red", "blue"]
    assert list(colors) == []


def test_unicode_subclass_iteration_is_not_bypassed():
    from starplot.interactive.canvas import _snapshot_marker_colors

    class IteratedPaint(np.ndarray):
        def __iter__(self):
            return iter(("red", "blue"))

    colors = np.array(["black", "black"]).view(IteratedPaint)
    assert list(_snapshot_marker_colors(colors)) == ["red", "blue"]
    native, recording = canvas(), canvas(recording_class())
    for target in (native, recording):
        target.markers(np.array([45, 46]), np.array([0, 1]), MarkerStyle(), colors=colors)
    assert recording.render() == native.render()
    batch = recording.layout.axes.elements[-1][1]
    assert list(batch.colors) == ["red", "blue"]


@pytest.mark.parametrize("width", [7, 100])
@pytest.mark.parametrize("strided", [False, True])
def test_unicode_marker_render_matches_original_list_input(width, strided):
    colors = np.array(["red", "blue", "#123456", "green"], dtype=f"U{width}")
    if strided:
        colors = colors[::2]
    native, reference, recording = canvas(), canvas(), canvas(recording_class())
    xs, ys = np.full(len(colors), 45.0), np.arange(len(colors))
    for target, paints in (
        (native, colors), (recording, colors), (reference, [str(c) for c in colors])
    ):
        target.markers(xs, ys, MarkerStyle(), colors=paints)
    assert native.render() == recording.render() == reference.render()
    scene = recording.compile_scene()
    layer = next(layer for layer in scene.layers if layer.group_id == "markers")
    assert tuple(layer.palette[index] for index in layer.data["color_index"]) == tuple(colors)


@pytest.mark.parametrize("colors", [None, np.array([], dtype="U100")])
def test_empty_unicode_colors_still_use_default_gradient(colors):
    from starplot.styles import GradientStyle

    native, recording = canvas(), canvas(recording_class())
    style = MarkerStyle(fill=GradientStyle(stops=((0.0, "red"), (1.0, "blue"))))
    for target in (native, recording):
        target.markers(np.array([45]), np.array([0]), style, colors=colors)
    assert recording.render() == native.render()
    batch = recording.layout.axes.elements[-1][1]
    assert batch.dense and batch.colors[0].startswith("url(")


def test_native_export_is_equal_repeatable_and_does_not_reproject(monkeypatch):
    native, recording = canvas(scale=2), canvas(recording_class(), scale=2)
    for target in (native, recording):
        with target.group("outer", attrs={"opacity": 0.4}):
            target.markers(
                np.array([40, 45]),
                np.array([0, 5]),
                MarkerStyle(fill="red"),
                sizes=[0, 0.25],
            )
    expected = native.render()

    def forbidden(*args, **kwargs):
        pytest.fail("export must not reproject")

    monkeypatch.setattr(recording, "_to_display", forbidden)
    assert recording.render() == expected
    assert recording.render() == expected
    assert recording.layout.axes.elements[-1][1].children[0].row_count == 2


def test_layout_composition_is_the_native_serialization_authority():
    target = canvas()
    assert hasattr(target.layout, "compose")
    composition = target.layout.compose(target.style, target.scale)
    assert composition.svg.render() == target.render()
    axes = composition.placements["axes"]
    assert axes.width == pytest.approx(target.width)
    assert axes.height == target.height
    assert (
        next(node for node in composition.svg.children if node.id == "axes").x == axes.x
    )
    assert composition.width == composition.svg.width


def test_compile_refreshes_the_same_late_border_style_as_native_render():
    target = canvas(recording_class())
    before = target.compile_scene()
    target.style = target.style.extend({"axes": {"border": {"width": 14}}})
    changed = target.compile_scene()
    assert changed.native_display != before.native_display
    target.render()
    assert changed.native_display == target.compile_scene().native_display


def test_base_factory_keeps_native_default():
    from starplot.plots.base import BasePlot

    assert getattr(BasePlot, "_canvas_class", None) is Canvas


def test_svg_pixel_units_do_not_use_area_or_minimum_calibration():
    from starplot.interactive.commands import DrawingCommand
    from starplot.interactive.scene_compiler import SceneCompiler

    compiler = SceneCompiler(
        projection_info={"x_min": 0, "x_max": 10, "y_min": 0, "y_max": 10},
        style_info={"source_axes_width": 100, "dpi": 900},
        width=50,
        height=50,
        transparent=False,
    )
    command = DrawingCommand(
        kind="scatter",
        clip_id=None,
        data={
            "x": [1, 2, 3],
            "y": [1, 2, 3],
            "sizes": [0, 0.25, 8],
            "colors": ["red"] * 3,
            "alphas": [1] * 3,
        },
        style={"source_units": "svg_pixels", "symbol": "star"},
    )
    result = compiler.compile_command(command, 0)
    np.testing.assert_array_equal(result.data["size"], [0, 0.125, 4])


@pytest.mark.parametrize("space", ["data", "axes", "paper"])
def test_svg_pixel_clipping_fails_explicitly_until_native_edge_clipping_exists(space):
    from starplot.interactive.commands import ClipGeometry, DrawingCommand
    from starplot.interactive.scene_compiler import SceneCompiler

    compiler = SceneCompiler(
        projection_info={
            "x_min": 0,
            "x_max": 10,
            "y_min": 0,
            "y_max": 10,
            "clip_geometries": {"plot": ClipGeometry("rect", ((0, 0), (10, 10)))},
        },
        style_info={"source_axes_width": 10},
        width=10,
        height=10,
        transparent=False,
    )
    command = DrawingCommand(
        kind="scatter",
        space=space,
        style={"source_units": "svg_pixels"},
        data={"x": [-1], "y": [5], "sizes": [4], "colors": ["red"], "alphas": [1]},
    )
    with pytest.raises(NotImplementedError, match="native marker-edge clipping"):
        compiler.compile_command(command, 0)


@pytest.mark.parametrize("cs", list(CoordinateSystem))
@pytest.mark.parametrize(
    "inversion", [(False, False), (True, False), (False, True), (True, True)]
)
def test_recording_inherits_native_coordinate_conversion(cs, inversion):
    kwargs = dict(invert_x=inversion[0], invert_y=inversion[1])
    native, recording = canvas(**kwargs), canvas(recording_class(), **kwargs)
    assert recording._to_display(45.0, 5.0, cs=cs) == native._to_display(
        45.0, 5.0, cs=cs
    )
    assert recording.render() == native.render()


@pytest.mark.parametrize(
    "location",
    [
        LegendLocation.INSIDE_TOP_LEFT,
        LegendLocation.INSIDE_TOP_RIGHT,
        LegendLocation.INSIDE_BOTTOM_LEFT,
        LegendLocation.INSIDE_BOTTOM_RIGHT,
        LegendLocation.OUTSIDE_TOP_LEFT,
        LegendLocation.OUTSIDE_TOP_RIGHT,
        LegendLocation.OUTSIDE_BOTTOM_LEFT,
        LegendLocation.OUTSIDE_BOTTOM_RIGHT,
    ],
)
def test_composition_retains_regions_replacement_and_paint_order(location):
    target = canvas(recording_class())
    # Exercise an explicit region without the automatic border replacing it.
    target.style = target.style.extend({"axes": {"border": None}})
    for name in ("title", "axes_border", "axes_frame", "table"):
        region = getattr(target.layout, name)
        region.elements = [(1, Rectangle(id=name, x=0, y=0, width=1, height=1))]
        region.width = 120
        region.height = 120 if name.startswith("axes") else 10
    target.layout.legend.elements = [
        (1, Rectangle(id="legend", x=0, y=0, width=1, height=1))
    ]
    target.layout.legend.width = 10
    target.layout.legend.height = 10
    target.layout.legend.location = location
    first = target.layout.compose(target.style, target.scale)
    assert set(first.placements) == {
        "axes",
        "title",
        "axes_border",
        "axes_frame",
        "table",
        "legend",
    }
    assert first.placements["axes"].x == first.placements["axes_frame"].x
    assert first.placements["axes"].y == first.placements["axes_border"].y
    assert first.svg.render() == target.render()
    target.layout.title.clear()
    second = target.layout.compose(target.style, target.scale)
    assert "title" not in second.placements
    assert second.height == first.height - 10
    assert target.render() == target.render()


def test_instance_factory_is_selected_before_constructor_drawing(monkeypatch):
    from starplot.plots import base

    class Plot(base.BasePlot):
        def in_bounds(self, ra, dec):
            return True

        def _in_bounds_xy(self, x, y):
            return True

    monkeypatch.setattr(base, "load", lambda name: {"earth": object()})
    kwargs = dict(
        resolution=100,
        projection=PlateCarree(),
        bounds=[10, -40, 80, 40],
        crs=CoordinateReferenceSystem.WNU,
        observer=object(),
    )
    first = Plot(**kwargs)
    second = Plot.__new__(Plot)
    second._canvas_class = recording_class()
    second.__init__(**kwargs)
    third = Plot(**kwargs)
    assert type(first.canvas) is type(third.canvas) is Canvas
    assert type(second.canvas) is recording_class()
    assert second.canvas.layout.axes.defs["axes-clip-path"]
    assert second.canvas.render() == first.canvas.render()


@pytest.mark.parametrize(
    "empty", [[], (), np.array([])], ids=["list", "tuple", "ndarray"]
)
def test_marker_empty_columns_fall_back_to_style_defaults(empty):
    """0.21 compatibility: ``sizes=[]``, ``colors=[]`` and
    ``opacity_values=[]`` behave like ``None`` — every coordinate still
    draws one marker at the style defaults instead of zero."""
    native, recording = canvas(), canvas(recording_class())
    for target in (native, recording):
        target.markers(
            np.array([40.0, 45.0]),
            np.array([0.0, 5.0]),
            MarkerStyle(fill="red"),
            sizes=empty,
            colors=empty,
            opacity_values=empty,
        )
    assert native.render() == recording.render()
    assert native.render().count("<circle") == 2


@pytest.mark.parametrize("column", ["sizes", "colors", "opacity_values"])
def test_marker_explicit_columns_beat_defaults(column):
    native, recording = canvas(), canvas(recording_class())
    explicit = {
        "sizes": [4.0, 9.0],
        "colors": ["red", "blue"],
        "opacity_values": [1.0, 0.5],
    }
    explicit[column] = None
    for target in (native, recording):
        target.markers(
            np.array([40.0, 45.0]),
            np.array([0.0, 5.0]),
            MarkerStyle(fill="red"),
            **explicit,
        )
    assert native.render() == recording.render()
    assert native.render().count("<circle") == 2


@pytest.mark.parametrize("symbol", list(symbols.SYMBOL_FUNCTIONS))
def test_deferred_native_symbols_match_original_geometry(symbol):
    native, recording = canvas(), canvas(recording_class())
    for target in (native, recording):
        target.markers(
            np.array([40.0, 45.0]),
            np.array([0.0, 5.0]),
            MarkerStyle(symbol=symbol, fill="red"),
            sizes=[0.25, 8.0],
        )
    assert recording.render() == native.render()


def test_recording_canvas_import_and_export_without_legacy_renderers():
    program = """
import builtins
import logging
original_import = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in {'matplotlib', 'cartopy', 'plotly', 'kaleido'}:
        raise ImportError('forbidden renderer: ' + name)
    return original_import(name, *args, **kwargs)
builtins.__import__ = guarded
from starplot.interactive.canvas import RecordingCanvas
from starplot.projections import CoordinateReferenceSystem, PlateCarree
from starplot.styles import PlotStyle
c = RecordingCanvas(resolution=100, projection=PlateCarree(), bounds=[10,-40,80,40],
    style=PlotStyle(), crs=CoordinateReferenceSystem.WNU, logger=logging.getLogger('test'))
assert '<svg' in c.render()
assert c.compile_scene().native_display['version'] == 1
"""
    result = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
