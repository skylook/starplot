"""Native display capture contracts; these are not browser parity tests."""

import sys

import numpy as np
import pytest

from starplot.interactive.canvas import DeferredMarkerBatch, RecordingCanvas
from starplot.styles import GradientStyle, LabelStyle, LegendLocation, MarkerStyle
from starplot.svg import symbols
from starplot.svg.canvas import CoordinateSystem
from starplot.svg.elements import Group, Line, Rectangle
from tests.test_interactive.test_canvas_bridge import canvas


@pytest.mark.parametrize("independent_axis", [0, 1])
def test_affine_zero_term_preserves_independent_nonfinite_coordinates(independent_axis):
    from starplot.interactive.native_walker import _xy

    matrix = np.array([[1.0, 0.0, 10.0], [0.0, -1.0, 400.0], [0.0, 0.0, 1.0]])
    finite = np.array([10.0, 20.0, 30.0])
    invalid = np.array([np.inf, -np.inf, np.nan])
    inputs = (finite, invalid) if independent_axis == 0 else (invalid, finite)
    with np.errstate(invalid="raise"):
        result = _xy(matrix, *inputs)
    expected = finite + 10.0 if independent_axis == 0 else -finite + 400.0
    np.testing.assert_array_equal(result[independent_axis], expected)
    assert np.all(~np.isfinite(result[1 - independent_axis]))


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize("bad", [np.inf, -np.inf, np.nan])
def test_affine_nonfinite_scalar_keeps_original_scalar_type(dtype, bad):
    from starplot.interactive.native_walker import _xy

    matrix = np.eye(3)
    value = dtype(7.0)
    expected_type = type(matrix[0, 0] * np.asarray(value))
    with np.errstate(invalid="raise"):
        x, y = _xy(matrix, value, dtype(bad))
    assert type(x) is expected_type
    assert type(y) is expected_type
    assert x == 7.0
    assert not np.isfinite(y)


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize("scalar", [False, True])
@pytest.mark.parametrize("matrix", [
    np.eye(3),
    np.array([[-0.0, 1.0, -0.0], [1.0, -0.0, 0.0], [0.0, 0.0, 1.0]]),
    np.array([[0.2, -0.3, 9.0], [-1.5, 0.4, -7.0], [0.0, 0.0, 1.0]]),
])
def test_affine_finite_outputs_remain_bitwise_identical(dtype, scalar, matrix):
    from starplot.interactive.native_walker import _xy

    x = np.asarray(-0.0 if scalar else [-0.0, 0.0, 1.25, -9.0], dtype=dtype)
    y = np.asarray(0.0 if scalar else [0.0, -0.0, -2.5, 13.0], dtype=dtype)
    expected = (
        matrix[0, 0] * x + matrix[0, 1] * y + matrix[0, 2],
        matrix[1, 0] * x + matrix[1, 1] * y + matrix[1, 2],
    )
    for actual, reference in zip(_xy(matrix, x, y), expected):
        assert type(actual) is type(reference)
        assert actual.dtype == reference.dtype
        bits = np.uint32 if actual.dtype.itemsize == 4 else np.uint64
        np.testing.assert_array_equal(actual.view(bits), reference.view(bits))


def test_affine_nonzero_terms_still_propagate_invalid_values():
    from starplot.interactive.native_walker import _xy

    matrix = np.array([[1.0, 2.0, 0.0], [3.0, 4.0, 0.0], [0.0, 0.0, 1.0]])
    with np.errstate(invalid="raise"):
        x, y = _xy(matrix, np.array([1.0, 1.0]), np.array([np.inf, np.nan]))
    assert np.isposinf(x[0]) and np.isposinf(y[0])
    assert np.isnan(x[1]) and np.isnan(y[1])


def test_affine_invalid_marker_pair_does_not_shift_valid_coordinate_encoding():
    from starplot.interactive.scene import final_scene_coordinates

    target = canvas(RecordingCanvas)
    xs = np.array([10.0, 20.0, -1e20, 30.0, 40.0])
    ys = np.array([10.0, 20.0, np.inf, 30.0, 40.0])
    metadata = [{"object_id": f"affine:{index}"} for index in range(5)]
    target.layout.axes.elements.append((1, DeferredMarkerBatch(
        xs, ys, np.ones(5), ["red"] * 5, np.ones(5), "circle",
        gid="affine-encoding", attrs={"fill": "red"}, metadata=metadata,
    )))
    composition = target.layout.compose(target.style, target.scale)
    axes = composition.placements["axes"]
    with np.errstate(invalid="raise"):
        scene = target.compile_scene()
    layer = next(layer for layer in scene.layers if layer.group_id == "affine-encoding")
    x, y = final_scene_coordinates(layer)
    rows = [0, 1, 3, 4]
    np.testing.assert_allclose(x[rows], xs[rows] + axes.x, rtol=0, atol=1e-5)
    np.testing.assert_allclose(
        y[rows], composition.height - axes.y - ys[rows], rtol=0, atol=1e-5,
    )
    assert not np.isfinite(x[2]) or not np.isfinite(y[2])
    assert layer.data.row_count == 5
    assert list(layer.data["object_id"]) == [item["object_id"] for item in metadata]


def test_native_palette_reuses_already_stringified_unicode_column(monkeypatch):
    import starplot.interactive.scene_compiler as compiler

    target = canvas(RecordingCanvas)
    colors = np.array(["red", "blue", "red"], dtype="U100")
    target.markers(np.full(3, 45.0), np.zeros(3), MarkerStyle(), colors=colors)
    unique = np.unique
    observed = 0

    def inspect_unique(values, *args, **kwargs):
        nonlocal observed
        frame = sys._getframe(1)
        if (
            frame.f_code is compiler.SceneCompiler._compile_scatter.__code__
            and kwargs.get("return_inverse")
        ):
            observed += 1
            assert values is frame.f_locals["colors"], "duplicate Unicode coercion buffer"
        return unique(values, *args, **kwargs)

    monkeypatch.setattr(compiler.np, "unique", inspect_unique)
    scene = target.compile_scene()
    layer = next(layer for layer in scene.layers if layer.group_id == "markers")
    assert tuple(layer.palette[i] for i in layer.data["color_index"]) == tuple(colors)
    colors[:] = "green"
    assert tuple(layer.palette[i] for i in layer.data["color_index"]) == ("red", "blue", "red")
    assert observed == 1


def test_deferred_style_snapshot_includes_gradient_opacity_and_stroke():
    target = canvas(RecordingCanvas, scale=2)
    gradient = GradientStyle(stops=((0, "red"), (1, "blue")))
    style = MarkerStyle(
        fill=gradient, stroke="green", stroke_width=2, dash_array=(2, 3), opacity=0.4
    )
    opacity = [0.2, 0.8]
    target.markers(np.array([40, 45]), np.array([0, 5]), style, opacity_values=opacity)
    expected = target.render()
    opacity[0] = 1
    gradient.stops = ((0, "black"), (1, "white"))
    style.fill = "white"
    style.stroke = "black"
    style.stroke_width = 10
    style.dash_array = (8, 9)
    style.opacity = 1
    assert target.render() == expected


def test_finalized_tree_preserves_group_opacity_and_whole_group_order():
    target = canvas(RecordingCanvas)
    target.layout.axes.elements = [
        (
            10,
            Group(
                id="isolated",
                attrs={"opacity": 0.5},
                children=[
                    Rectangle(x=0, y=0, width=12, height=12, attrs={"fill": "red"}),
                    Rectangle(x=6, y=0, width=12, height=12, attrs={"fill": "red"}),
                ],
            ),
        ),
        (0, Line(x1=1, y1=2, x2=3, y2=4)),
    ]
    scene = target.compile_scene()
    nodes = scene.native_display["nodes"]
    group = next(node for node in nodes if node.get("source_id") == "isolated")
    assert group["attrs"]["opacity"] == 0.5
    children = [node for node in nodes if node["parent"] == group["id"]]
    assert len(children) == 2
    assert children[0]["layer"] != children[1]["layer"]
    first_child = next(
        i for i, layer in enumerate(scene.layers) if layer.id == children[0]["layer"]
    )
    assert [layer.kind.value for layer in scene.layers][
        first_child - 1 : first_child + 2
    ] == ["line", "polygon", "polygon"]
    assert all(
        layer.style.get("alpha", 1) == 1
        for layer in scene.layers[first_child : first_child + 2]
    )


def test_dense_scene_is_columnar_without_symbols_or_reprojection(monkeypatch):
    from starplot.svg import symbols

    target = canvas(RecordingCanvas)

    def forbidden(*args, **kwargs):
        pytest.fail("Scene must not expand symbols or reproject")

    monkeypatch.setattr(symbols, "create", forbidden)
    target.markers(np.full(100_000, 45.0), np.zeros(100_000), MarkerStyle())
    monkeypatch.setattr(target, "_to_display", forbidden)
    scene = target.compile_scene()
    layer = next(layer for layer in scene.layers if layer.data.row_count == 100_000)
    assert layer.clip_id is not None
    assert not layer.data["x"].flags.writeable
    assert len(scene.native_display["nodes"]) < 20
    assert (
        next(n for n in scene.native_display["nodes"] if n.get("layer") == layer.id)[
            "geometry"
        ]["symbol"]
        == "circle"
    )
    assert (
        max(layer.data.row_count for layer in target.compile_scene().layers) == 100_000
    )


def test_unsupported_element_fails_with_type_and_tree_path():
    from starplot.svg.elements import Element

    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append((100, Element()))
    with pytest.raises(NotImplementedError, match=r"Element.*figure/"):
        target.compile_scene()


def test_native_manifest_requires_new_loader_and_hash_binds_descriptors():
    from starplot.interactive.arrow_transport import encode_layer_stream
    from starplot.interactive.scene_manifest import (
        CapabilitiesModel,
        build_scene_manifest,
    )

    target = canvas(RecordingCanvas)
    scene = target.compile_scene()
    manifest = build_scene_manifest(
        scene_id="native",
        layers=scene.layers,
        layer_bytes={layer.id: encode_layer_stream(layer) for layer in scene.layers},
        viewport=scene.viewport,
        coordinate_spaces={},
        clips=(),
        capabilities=CapabilitiesModel(**scene.capabilities.__dict__),
        native_display=scene.native_display,
    )
    assert manifest.minimum_loader_version == "1.1"
    assert manifest.extensions["native_display"]["version"] == 1


@pytest.mark.parametrize("cs", list(CoordinateSystem))
@pytest.mark.parametrize(
    "invert_x,invert_y", [(False, False), (False, True), (True, False), (True, True)]
)
def test_final_coordinate_transform_once(cs, invert_x, invert_y):
    from starplot.interactive.scene import final_scene_coordinates

    target = canvas(RecordingCanvas, invert_x=invert_x, invert_y=invert_y)
    target.text(40, 5, "probe", LabelStyle(), cs=cs)
    original = target.layout.axes.elements[-1][1]
    composition = target.layout.compose(target.style, target.scale)
    axes = composition.placements["axes"]
    scene = target.compile_scene()
    layer = next(layer for layer in scene.layers if layer.kind.value == "text")
    x, y = final_scene_coordinates(layer)
    assert x[0] == pytest.approx(axes.x + original.x)
    assert y[0] == pytest.approx(composition.height - axes.y - original.y)


@pytest.mark.parametrize(
    "location",
    [
        getattr(LegendLocation, name)
        for name in dir(LegendLocation)
        if name.startswith(("INSIDE_", "OUTSIDE_"))
    ],
)
def test_every_region_and_clear_use_composed_placements(location):
    target = canvas(RecordingCanvas)
    target.style = target.style.extend({"axes": {"border": None}})
    for name in ("title", "axes_border", "axes_frame", "table", "legend"):
        region = getattr(target.layout, name)
        region.width, region.height = (
            (120, 120) if name.startswith("axes") else (10, 10)
        )
        region.elements = [(1, Rectangle(id=name, x=1, y=2, width=3, height=4))]
    target.layout.legend.location = location
    composition = target.layout.compose(target.style, target.scale)
    scene = target.compile_scene()
    for node in scene.native_display["nodes"]:
        if node["source_id"] in {
            "title",
            "axes_border",
            "axes_frame",
            "table",
            "legend",
        }:
            placement = composition.placements[node["source_id"]]
            assert node["matrix"] == (
                1,
                0,
                0,
                -1,
                placement.x,
                composition.height - placement.y,
            )
    target.layout.title.clear()
    target.layout.legend.elements = [
        (0, Rectangle(id="replacement", x=0, y=0, width=1, height=1))
    ]
    updated = target.compile_scene()
    ids = {node["source_id"] for node in updated.native_display["nodes"]}
    assert "title" not in ids and "legend" not in ids and "replacement" in ids


@pytest.mark.parametrize("symbol", list(symbols.SYMBOL_FUNCTIONS))
def test_every_symbol_scalar_geometry_and_dense_reference(symbol):
    from starplot.interactive.canvas import INTERACTIVE_MARKER_SYMBOLS

    target = canvas(RecordingCanvas)
    style = MarkerStyle(symbol=symbol, fill="red", stroke="blue", dash_array=(2, 3))
    target.marker(40, 5, style)
    target.markers(np.array([40.0, 45.0]), np.array([0.0, 5.0]), style, sizes=[0, 0.25])
    before = target.render()
    scene = target.compile_scene()
    batches = [
        node for node in scene.native_display["nodes"] if node["kind"] == "markers"
    ]
    if symbol in INTERACTIVE_MARKER_SYMBOLS:
        assert len(batches) == 1
        assert batches[0]["geometry"]["symbol"] == symbol
        assert batches[0]["attrs"]["stroke-dasharray"]
    else:
        # Symbols with no Plotly trace equivalent expand to exact leaf-element
        # paint instead of producing an unexportable markers node.
        assert not batches
    assert target.render() == before


def test_gradient_paints_stay_references_with_independent_row_alpha():
    target = canvas(RecordingCanvas)
    target.markers(
        np.array([40.0, 45.0]),
        np.array([0.0, 5.0]),
        MarkerStyle(fill=GradientStyle(stops=((0, "red"), (1, "blue")))),
        opacity_values=[0.2, 0.8],
    )
    scene = target.compile_scene()
    layer = next(layer for layer in scene.layers if layer.kind.value == "scatter")
    assert layer.palette[0].startswith("url(#")
    np.testing.assert_allclose(layer.data["opacity"], [0.2, 0.8])
    identity = layer.palette[0][5:-1]
    assert scene.native_display["definitions"][identity]["geometry"]["stops"]


def test_text_rotation_and_native_metrics_are_not_approximated():
    target = canvas(RecordingCanvas)
    target.text(
        40,
        5,
        "Ag",
        LabelStyle(font_size=20),
        angle=30,
        attrs={"text-anchor": "middle", "dominant-baseline": "central"},
    )
    scene = target.compile_scene()
    node = next(n for n in scene.native_display["nodes"] if n["kind"] == "text")
    assert node["attrs"]["font-size"] == 20
    assert node["attrs"]["text-anchor"] == "middle"
    assert node["attrs"]["dominant-baseline"] == "central"
    assert node["matrix"][0] == pytest.approx(np.cos(np.pi / 6))
    assert node["matrix"][1] == pytest.approx(-np.sin(np.pi / 6))


def test_native_renderers_fail_closed_before_artifact_creation(tmp_path):
    from starplot.interactive.plotly_adapter import PlotlySceneAdapter
    from starplot.interactive.web_export import export_scene_html

    # A bare canvas with a star marker batch stays outside both subsets:
    # neither renderer has a faithful path for compound symbols.
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append(
        (
            1,
            DeferredMarkerBatch(
                np.array([10.0]),
                np.array([20.0]),
                [4.0],
                ["red"],
                np.ones(1),
                "star",
                gid="g",
                attrs={"stroke": "none", "stroke-width": 0},
            ),
        )
    )
    scene = target.compile_scene()
    with pytest.raises(NotImplementedError, match="native-display"):
        PlotlySceneAdapter().render(scene)
    output = tmp_path / "must-not-exist.html"
    with pytest.raises(NotImplementedError, match="native-display"):
        export_scene_html(scene, output)
    assert not output.exists()


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("filter", "url(#blur)"),
        ("onclick", "evil()"),
        ("fill", "url(https://evil.invalid/a)"),
        ("opacity", float("nan")),
    ],
)
def test_unsupported_css_fails_with_context(attribute, value):
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append(
        (10, Group(attrs={attribute: value}, children=[Line(x1=0, y1=0, x2=1, y2=1)]))
    )
    with pytest.raises(NotImplementedError, match="Group at figure/"):
        target.compile_scene()


def test_native_descriptor_validation_rejects_cycles_unknown_refs_and_unbound_layers():
    from copy import deepcopy

    from starplot.interactive.native_display import validate_native_display
    from starplot.interactive.scene_manifest import _plain_json_value

    scene = canvas(RecordingCanvas).compile_scene()
    original = _plain_json_value(scene.native_display)
    for mutate in (
        lambda d: d["nodes"][0].update(parent=d["nodes"][0]["id"]),
        lambda d: d["nodes"][-1].update(layer="unknown"),
        lambda d: d["nodes"][0]["attrs"].update(fill="url(#unknown)"),
        lambda d: d["nodes"][0].update(matrix=[1, 0, 0, 1, float("inf"), 0]),
    ):
        display = deepcopy(original)
        mutate(display)
        with pytest.raises(ValueError):
            validate_native_display(display, [layer.id for layer in scene.layers])


def test_native_layers_cannot_be_exported_without_their_required_descriptors():
    from dataclasses import replace

    from starplot.interactive.native_display import require_legacy_scene

    scene = canvas(RecordingCanvas).compile_scene()
    with pytest.raises((ValueError, NotImplementedError), match="native"):
        require_legacy_scene(replace(scene, native_display=None))


def test_group_tree_rejects_noncontiguous_children_and_excessive_depth():
    from copy import deepcopy

    from starplot.interactive.native_display import validate_native_display

    base = dict(
        source_id=None,
        kind="group",
        matrix=[1, 0, 0, 1, 0, 0],
        attrs={},
        geometry={},
        layer=None,
    )
    tree = [
        dict(base, id="root", parent=None),
        dict(base, id="a", parent="root"),
        dict(base, id="b", parent="root"),
        dict(base, id="late-a-child", parent="a"),
    ]
    with pytest.raises(ValueError, match="preorder"):
        validate_native_display(dict(version=1, nodes=tree, definitions={}), [])
    deep = [
        dict(deepcopy(base), id=f"n{i}", parent=f"n{i - 1}" if i else None)
        for i in range(66)
    ]
    with pytest.raises(ValueError, match="depth"):
        validate_native_display(dict(version=1, nodes=deep, definitions={}), [])


def test_gradient_reference_must_resolve_and_must_not_be_a_clip():
    from copy import deepcopy

    from starplot.interactive.native_display import validate_native_display
    from starplot.interactive.scene_manifest import _plain_json_value

    scene = canvas(RecordingCanvas).compile_scene()
    display = deepcopy(_plain_json_value(scene.native_display))
    display["nodes"][0]["attrs"]["fill"] = "url(#axes-clip-path)"
    with pytest.raises(ValueError, match="paint"):
        validate_native_display(display, [layer.id for layer in scene.layers])


@pytest.mark.parametrize(
    "projection_name,coordinates,expected_count",
    [
        ("PlateCarree", [(355, 0), (357, 0), (359, 0), (1, 0), (3, 0), (5, 0)], 2),
        (
            "Orthographic",
            [(180, 0), (200, 0), (220, 0), (240, 0), (260, 0), (280, 0)],
            1,
        ),
    ],
)
def test_line_seam_and_horizon_keep_exact_native_segments(
    projection_name, coordinates, expected_count
):
    import logging

    from starplot import projections
    from starplot.styles import LineStyle, PlotStyle
    from starplot.svg.elements import Polyline

    target = RecordingCanvas(
        resolution=100,
        projection=getattr(projections, projection_name)(),
        bounds=[0, -90, 360, 90],
        style=PlotStyle(),
        crs=projections.CoordinateReferenceSystem.WNU,
        logger=logging.getLogger(__name__),
    )
    target.line(coordinates, LineStyle())
    original = [
        item for _, item in target.layout.axes.elements if isinstance(item, Polyline)
    ]
    assert len(original) == expected_count
    scene = target.compile_scene()
    converted = [
        n
        for n in scene.native_display["nodes"]
        if n["kind"] == "polyline" and n["source_id"] is None
    ]
    # The axes border is another polyline; identify source paths by exact geometry.
    for item in original:
        assert any(
            np.array_equal(n["geometry"]["points"], item.points) for n in converted
        )


def test_wrapped_polygon_preserves_all_native_rings_without_reprojection():
    import logging

    from starplot import geometry, projections
    from starplot.styles import PlotStyle, PolygonStyle
    from starplot.svg.elements import Polygon

    target = RecordingCanvas(
        resolution=100,
        projection=projections.PlateCarree(),
        bounds=[0, -90, 360, 90],
        style=PlotStyle(),
        crs=projections.CoordinateReferenceSystem.WNU,
        logger=logging.getLogger(__name__),
    )
    ring = geometry.circle(center=(0, 0), diameter_degrees=6, num_pts=60)
    target.polygon(list(ring.exterior.coords), PolygonStyle())
    original = [
        item
        for _, item in target.layout.axes.elements
        if isinstance(item, Polygon) and item is not target.background_element
    ]
    assert len(original) == 2
    converted = [
        n
        for n in target.compile_scene().native_display["nodes"]
        if n["kind"] == "polygon"
    ]
    for item in original:
        assert any(
            np.array_equal(n["geometry"]["points"], item.points) for n in converted
        )


def test_compiled_snapshot_survives_direct_native_mutation():
    target = canvas(RecordingCanvas)
    original = Rectangle(
        id="mutable", x=1, y=2, width=3, height=4, attrs={"fill": "red"}
    )
    target.layout.axes.elements.append((100, original))
    scene = target.compile_scene()
    node = next(n for n in scene.native_display["nodes"] if n["source_id"] == "mutable")
    original.width = 90
    original.attrs["fill"] = "blue"
    assert node["geometry"]["width"] == 3
    assert node["attrs"]["fill"] == "red"
    with pytest.raises(TypeError):
        node["attrs"]["fill"] = "green"


def test_clip_definition_stays_local_for_reference_transform():
    target = canvas(RecordingCanvas)
    scene = target.compile_scene()
    points = scene.native_display["definitions"]["axes-clip-path"]["geometry"]["points"]
    np.testing.assert_array_equal(points, target.background_element.points)


def test_native_manifest_cannot_strip_required_extension():
    from starplot.interactive.arrow_transport import encode_layer_stream
    from starplot.interactive.scene_manifest import (
        CapabilitiesModel,
        build_scene_manifest,
    )

    scene = canvas(RecordingCanvas).compile_scene()
    with pytest.raises(ValueError, match="native"):
        build_scene_manifest(
            scene_id="native",
            layers=scene.layers,
            layer_bytes={
                layer.id: encode_layer_stream(layer) for layer in scene.layers
            },
            viewport=scene.viewport,
            coordinate_spaces={},
            clips=(),
            capabilities=CapabilitiesModel(**scene.capabilities.__dict__),
        )


def test_native_manifest_does_not_lower_explicit_future_loader_requirement():
    from starplot.interactive.arrow_transport import encode_layer_stream
    from starplot.interactive.scene_manifest import (
        CapabilitiesModel,
        build_scene_manifest,
    )

    scene = canvas(RecordingCanvas).compile_scene()
    with pytest.raises(ValueError, match="minimum loader"):
        build_scene_manifest(
            scene_id="native",
            layers=scene.layers,
            layer_bytes={
                layer.id: encode_layer_stream(layer) for layer in scene.layers
            },
            viewport=scene.viewport,
            coordinate_spaces={},
            clips=(),
            capabilities=CapabilitiesModel(**scene.capabilities.__dict__),
            native_display=scene.native_display,
            minimum_loader_version="2.0",
        )


def test_native_wire_geometry_rejects_wrong_types_and_negative_sizes():
    from copy import deepcopy

    from starplot.interactive.native_display import validate_native_display
    from starplot.interactive.scene_manifest import _plain_json_value

    scene = canvas(RecordingCanvas).compile_scene()
    original = _plain_json_value(scene.native_display)
    for mutate in (
        lambda d: d.update(version=True),
        lambda d: d.update(nodes=None),
        lambda d: d["nodes"][0].update(attrs=None),
        lambda d: d["nodes"][0].update(matrix=None),
        lambda d: d["nodes"][0]["geometry"].update(width=-1),
    ):
        display = deepcopy(original)
        mutate(display)
        with pytest.raises(ValueError):
            validate_native_display(display, [layer.id for layer in scene.layers])


def test_source_group_id_is_not_replaced_by_paint_tree_node_id():
    target = canvas(RecordingCanvas)
    with target.group("constellations-line"):
        target._add_element(0, Line(x1=0, y1=0, x2=1, y2=1))
    scene = target.compile_scene()
    node = next(
        n
        for n in scene.native_display["nodes"]
        if n["source_id"] == "constellations-line"
    )
    child = next(n for n in scene.native_display["nodes"] if n["parent"] == node["id"])
    layer = next(layer for layer in scene.layers if layer.id == child["layer"])
    assert layer.group_id == "constellations-line"


@pytest.mark.parametrize("child_kind", ["polygon", "rectangle"])
@pytest.mark.parametrize(
    "attribute,value",
    [
        ("display", "none"),
        ("clip-rule", "evenodd"),
        ("onclick", "evil()"),
        ("style", "display:none"),
        ("visibility", "hidden"),
        ("fill-rule", "evenodd"),
        ("transform", "translate(10, 0)"),
    ],
)
def test_clip_child_unsupported_attrs_fail_at_child_path(child_kind, attribute, value):
    from copy import deepcopy

    target = canvas(RecordingCanvas)
    clip = target.layout.axes.defs["axes-clip-path"]
    child = (
        deepcopy(clip.children[0])
        if child_kind == "polygon"
        else Rectangle(x=0, y=0, width=target.width, height=target.height)
    )
    clip.children = [child]
    child.attrs[attribute] = value
    with pytest.raises(
        NotImplementedError,
        match=rf"{type(child).__name__} at figure/.*/defs/clip\[axes-clip-path\]/child\[0\].*{attribute}",
    ):
        target.compile_scene()


@pytest.mark.parametrize("child_kind", ["polygon", "rectangle"])
@pytest.mark.parametrize(
    "paint_attrs",
    [
        {},
        {
            "fill": "none",
            "stroke": "blue",
            "stroke-width": 20,
            "stroke-linecap": "square",
            "stroke-dasharray": "2,3",
            "fill-opacity": 0,
            "stroke-opacity": 0,
        },
    ],
)
def test_clip_child_default_and_geometry_neutral_paints_still_compile(
    child_kind, paint_attrs
):
    from copy import deepcopy

    target = canvas(RecordingCanvas)
    clip = target.layout.axes.defs["axes-clip-path"]
    child = (
        deepcopy(clip.children[0])
        if child_kind == "polygon"
        else Rectangle(x=0, y=0, width=target.width, height=target.height)
    )
    clip.children = [child]
    before = target.compile_scene().native_display["definitions"]["axes-clip-path"]
    child.attrs.update(paint_attrs)
    after = target.compile_scene().native_display["definitions"]["axes-clip-path"]
    assert before == after
