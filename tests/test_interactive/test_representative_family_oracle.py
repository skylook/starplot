"""Source-oracle controls, not measured family/browser acceptance evidence."""

import importlib
import importlib.util
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from starplot.interactive.canvas import DeferredMarkerBatch, RecordingCanvas
from starplot.interactive.scene import ColumnarData, CoordinateEncoding
from starplot.styles import MarkerStyle
from starplot.svg import elements as e
from tests.test_interactive.test_canvas_bridge import canvas


def load_oracle():
    name = "benchmarks.representative_family_oracle"
    assert importlib.util.find_spec(name) is not None, (
        "the source-address/full-geometry oracle has not been implemented"
    )
    return importlib.import_module(name)


def batch(*, gid="repeated", x=(20, 40), symbol="circle", opacity=(1, 0)):
    return DeferredMarkerBatch(
        x,
        [30] * len(x),
        [4] * len(x),
        ["red"] * len(x),
        opacity,
        symbol,
        gid=gid,
        attrs={"fill": "red", "stroke": "blue", "stroke-width": 1},
        metadata=[
            {
                "object_id": f"hip:{value}",
                "type": "star",
                "magnitude": 1.1,
                "ra": value / 2,
                "dec": None,
                "name": "",
            }
            for value in x
        ],
    )


def finish(target, oracle):
    scene = target.compile_scene()
    captured = oracle.capture_example_source(SimpleNamespace(canvas=target))
    return scene, captured, oracle.bind_family_oracle(scene, captured)


def test_fixed_compound_glyph_anchor_is_independently_bound_in_parent_space():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    # The marker's own transform and each child's differing center must not
    # change the authored marker center in its parent's coordinate space.
    glyph = e.Group(id="fixed-capture", attrs={"transform": "translate(5,7)"}, children=[
        e.Circle(cx=12, cy=14, r=2, attrs={"fill": "red"}),
        e.Rectangle(x=20, y=25, width=4, height=5, attrs={"fill": "red"}),
    ])
    target._record_fixed_glyph(glyph, 12, 14)
    target.layout.axes.elements.extend([(2, e.Group(attrs={"transform": "translate(10,15)"}, children=[glyph])), (3, batch())])
    scene, captured, bound = finish(target, oracle)
    fixed = [node for node in captured.nodes if "fixed_anchor" in node["geometry"]]
    assert {node["kind"] for node in fixed} == {"circle", "rect"}
    expected = (captured.axes_bounds["x_min"] + 22, captured.axes_bounds["y_max"] - 29)
    assert all(node["geometry"]["fixed_anchor"] == pytest.approx(expected) for node in fixed)
    assert len(bound) == 1
    display = dict(scene.native_display)
    nodes = [dict(node) for node in display["nodes"]]
    forged = next(node for node in nodes if "fixed_anchor" in node["geometry"])
    forged["geometry"] = {**forged["geometry"], "fixed_anchor": (expected[0] + 1, expected[1])}
    display["nodes"] = nodes
    with pytest.raises(ValueError, match="source tree address/geometry/order drift"):
        oracle.bind_family_oracle(replace(scene, native_display=display), captured)


def test_repeated_gid_and_count_bind_by_source_address_and_entire_geometry():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.extend([(2, batch()), (2, batch(x=(50, 60)))])
    scene, captured, bound = finish(target, oracle)
    assert len(captured.objects) == len(bound) == 2
    assert bound[0]["source_address"] != bound[1]["source_address"]
    assert [r["business_metadata"][0]["object_id"] for r in bound] == [
        "hip:20",
        "hip:50",
    ]
    assert all(r["kind"] == "markers" for r in bound)
    assert bound[0]["geometry"]["symbol"] == "circle"
    assert bound[0]["geometry"]["opacity"] == (1.0, 0.0)
    assert bound[0]["clip"] is not None
    assert bound[0]["paint_order"] < bound[1]["paint_order"]
    with pytest.raises(TypeError):
        captured.objects[0]["business_metadata"][0]["object_id"] = "forged"
    # Equal gid/count is insufficient; swapping complete layers still fails.
    layers = list(scene.layers)
    indices = [i for i, layer in enumerate(layers) if layer.group_id == "repeated"]
    a, b = indices
    layers[a] = replace(layers[a], data=layers[b].data)
    layers[b] = replace(layers[b], data=scene.layers[a].data)
    with pytest.raises(ValueError, match="geometry|metadata"):
        oracle.bind_family_oracle(replace(scene, layers=tuple(layers)), captured)


@pytest.mark.parametrize(
    "column,value",
    [
        ("object_id", "forged"),
        ("ra", 999),
        ("magnitude", 9),
        ("size", 99),
        ("opacity", 0.5),
        ("color_index", 1),
    ],
)
def test_binding_rejects_row_metadata_and_paint_drift(column, value):
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append((2, batch()))
    scene, captured, _ = finish(target, oracle)
    index = next(
        i for i, layer in enumerate(scene.layers) if layer.group_id == "repeated"
    )
    layer = scene.layers[index]
    columns = {name: np.array(values) for name, values in layer.data.columns.items()}
    columns[column][0] = value
    layers = list(scene.layers)
    layers[index] = replace(layer, data=ColumnarData.from_mapping(columns))
    with pytest.raises(ValueError):
        oracle.bind_family_oracle(replace(scene, layers=tuple(layers)), captured)


@pytest.mark.parametrize(
    "field,value",
    [
        ("group_id", "other"),
        ("zorder", 999),
        ("clip_id", None),
        ("hover_fields", ("object_id",)),
    ],
)
def test_binding_rejects_layer_address_policy_drift(field, value):
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append((2, batch()))
    scene, captured, _ = finish(target, oracle)
    layers = list(scene.layers)
    index = next(i for i, layer in enumerate(layers) if layer.group_id == "repeated")
    layers[index] = replace(layers[index], **{field: value})
    with pytest.raises(ValueError):
        oracle.bind_family_oracle(replace(scene, layers=tuple(layers)), captured)


def test_scalar_pick_only_is_one_object_not_a_second_paint_glyph():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.marker(
        40,
        0,
        MarkerStyle(symbol="circle", fill="red"),
        metadata={"object_id": "scalar:source", "type": "dso"},
    )
    with pytest.raises(ValueError, match="pending"):
        oracle.capture_example_source(SimpleNamespace(canvas=target))
    _, captured, bound = finish(target, oracle)
    assert len(captured.objects) == len(bound) == 1
    assert bound[0]["geometry"]["pick_only"] is True
    assert bound[0]["object_count"] == 1
    assert bound[0]["business_metadata"][0]["object_id"] == "scalar:source"


@pytest.mark.parametrize("symbol", ["circle", "square"])
def test_clip_silhouette_and_marker_hull_are_source_retained(symbol):
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append((2, batch(symbol=symbol)))
    _, _, bound = finish(target, oracle)
    assert bound[0]["geometry"]["symbol"] == symbol
    assert len(bound[0]["clip"]["points"]) >= 4
    assert bound[0]["geometry"]["sizes"] == (4.0, 4.0)
    # Transparent source rows remain present; choosing a visible hit is later work.
    assert len(bound[0]["business_metadata"]) == 2


def polygon(points, metadata=None):
    return e.Polygon(
        points=points,
        attrs={"fill": "red", "fill-opacity": 0.4},
        metadata=metadata or {"type": "dso", "object_id": "ngc:source"},
    )


def test_polygon_affine_parts_preserve_object_vs_vertex_and_mixed_order():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    ring = [(1, 1), (8, 1), (8, 8), (1, 1)]
    target.layout.axes.elements.extend(
        [
            (2, batch()),
            (
                3,
                e.Group(
                    attrs={
                        "transform": "translate(10, 15) scale(2, 3)",
                        "opacity": 0.5,
                    },
                    children=[polygon(ring), polygon([(20, 1), (25, 1), (25, 6)])],
                ),
            ),
        ]
    )
    _, _, bound = finish(target, oracle)
    paths = [record for record in bound if record["kind"] == "polygon"]
    assert len(paths) == 2
    assert all(record["object_count"] == 1 for record in paths)
    assert paths[0]["source_rows"] == (0, 0, 0)
    assert paths[0]["geometry"]["rings"][0][0][0] != 1
    assert paths[0]["ancestor_opacity"] == 0.5
    assert bound[0]["paint_order"] < paths[0]["paint_order"] < paths[1]["paint_order"]
    assert paths[0]["business_metadata"] == paths[1]["business_metadata"]


@pytest.mark.parametrize(
    "bad",
    [
        "skewX(10)",
        "matrix(1,0,0,0,0,0)",
        "translate(nan,0)",
    ],
)
def test_capture_refuses_unimplemented_or_degenerate_transform(bad):
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append(
        (2, e.Group(attrs={"transform": bad}, children=[batch()]))
    )
    with pytest.raises(ValueError, match="transform"):
        oracle.capture_example_source(SimpleNamespace(canvas=target))


def test_nested_polygon_rings_are_explicitly_unsupported_not_flattened():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append(
        (
            2,
            polygon(
                [
                    [(0, 0), (20, 0), (20, 20)],
                    [(5, 5), (6, 5), (6, 6)],
                ]
            ),
        )
    )
    with pytest.raises(ValueError, match="ring|polygon"):
        oracle.capture_example_source(SimpleNamespace(canvas=target))


def test_capture_snapshot_is_not_changed_by_mutating_original_metadata():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    metadata = {"object_id": "original", "type": "dso"}
    shape = polygon([(1, 1), (9, 1), (9, 9)], metadata)
    target.layout.axes.elements.append((2, shape))
    scene, captured, _ = finish(target, oracle)
    metadata["object_id"] = "later-mutation"
    assert (
        oracle.bind_family_oracle(scene, captured)[0]["business_metadata"][0][
            "object_id"
        ]
        == "original"
    )
    with pytest.raises(ValueError, match="metadata"):
        oracle.bind_family_oracle(target.compile_scene(), captured)


def test_binding_refuses_changed_reference_viewport():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append((2, batch()))
    scene, captured, _ = finish(target, oracle)
    viewport = dict(scene.viewport)
    viewport["reference_width"] *= 2
    with pytest.raises(ValueError, match="viewport"):
        oracle.bind_family_oracle(replace(scene, viewport=viewport), captured)


def test_binding_refuses_axis_frame_drift():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append((2, batch()))
    scene, captured, _ = finish(target, oracle)
    viewport = dict(scene.viewport)
    viewport["data_bounds"] = {**viewport["data_bounds"], "x_min": 99}
    with pytest.raises(ValueError, match="viewport"):
        oracle.bind_family_oracle(replace(scene, viewport=viewport), captured)


@pytest.mark.parametrize("indices", [np.array([-1, 0]), np.array([0.0, 0.0])])
def test_binding_refuses_invalid_palette_indices_even_when_colors_would_match(indices):
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append((2, batch()))
    scene, captured, _ = finish(target, oracle)
    layers = list(scene.layers)
    index = next(i for i, layer in enumerate(layers) if layer.group_id == "repeated")
    columns = dict(layers[index].data.columns)
    columns["color_index"] = indices
    layers[index] = replace(layers[index], data=ColumnarData.from_mapping(columns))
    with pytest.raises(ValueError, match="palette"):
        oracle.bind_family_oracle(replace(scene, layers=tuple(layers)), captured)


def test_binding_rejects_encoding_that_erases_distinct_source_geometry():
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append((2, batch()))
    scene, captured, _ = finish(target, oracle)
    layers = list(scene.layers)
    index = next(i for i, layer in enumerate(layers) if layer.group_id == "repeated")
    columns = dict(layers[index].data.columns)
    columns["x"] = np.array([0, 0], dtype=np.float32)
    encodings = dict(layers[index].coordinate_encoding)
    encodings["x"] = CoordinateEncoding("relative-f32", scale=1e300)
    layers[index] = replace(
        layers[index],
        data=ColumnarData.from_mapping(columns),
        coordinate_encoding=encodings,
    )
    with pytest.raises(ValueError, match="encoding|geometry"):
        oracle.bind_family_oracle(replace(scene, layers=tuple(layers)), captured)


@pytest.mark.parametrize("width,declared_error", [(1e8, 0.0), (1e8, 0.05), (87.5, 0.0)])
def test_binding_measures_source_precision_instead_of_trusting_error_certificate(
    width, declared_error
):
    oracle = load_oracle()
    target = canvas(RecordingCanvas)
    target.layout.axes.width = width
    target.layout.axes.elements.append(
        (2, batch(x=(0, 0.123456789, 1), opacity=(1, 1, 1)))
    )
    scene, captured, bound = finish(target, oracle)
    layers = list(scene.layers)
    index = next(i for i, layer in enumerate(layers) if layer.group_id == "repeated")
    source = np.asarray(bound[0]["geometry"]["x"])
    origin, scale = float(source.min()), float(np.ptp(source))
    relative = ((source - origin) / scale).astype(np.float32)
    decoded = relative.astype(np.float64) * scale + origin
    # The actual native compiler uses full reference width, not axes width or
    # a transport-provided max_error_pixels certificate, and supported_zoom=1.
    actual_error = float(np.max(np.abs(decoded - source))) / scale * captured.width
    if width == 1e8:
        assert actual_error > 0.2
        assert layers[index].coordinate_encoding["x"].kind == "absolute-f64"
    else:
        assert 0 < actual_error < 0.05
    columns = dict(layers[index].data.columns)
    columns["x"] = relative
    encodings = dict(layers[index].coordinate_encoding)
    encodings["x"] = CoordinateEncoding(
        "relative-f32", origin=origin, scale=scale, max_error_pixels=declared_error
    )
    layers[index] = replace(
        layers[index],
        data=ColumnarData.from_mapping(columns),
        coordinate_encoding=encodings,
    )
    with pytest.raises(ValueError, match="precision|encoding"):
        oracle.bind_family_oracle(replace(scene, layers=tuple(layers)), captured)
