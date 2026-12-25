"""Source-backed binding for the five unchanged example recordings.

This is a benchmark control, not a renderer or a browser hit-test oracle. Capture
after the first compile has flushed scalar picks. Expectations come from the
genuine finalized typed tree and original metadata, never emitted events. No
celestial coordinates are projected here. Only flat native polygon rings are
supported: separate polygon pieces keep their original shared business identity;
nested rings/holes are refused rather than fabricated from transport vertices.
Only metadata-bearing interactive Arrow rows are bound; noninteractive Arrow
paint columns are outside this identity helper even though their typed source
nodes/descriptors remain part of the preorder snapshot.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np
from shapely.geometry import Polygon

from starplot.interactive.canvas import DeferredMarkerBatch, RecordingCanvas
from starplot.settings import settings
from starplot.svg import elements as e

FIELDS = (
    "name",
    "magnitude",
    "type",
    "object_id",
    "ra",
    "dec",
    "bayer",
    "constellation",
    "dso_type",
)
NUMERIC_FIELDS = frozenset({"magnitude", "ra", "dec"})
_TRANSFORM = re.compile(r"\s*(translate|scale|rotate|matrix)\s*\(([^()]*)\)\s*,?\s*")


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple, np.ndarray)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, np.generic):
        return value.item()
    return value


@dataclass(frozen=True)
class SourceCapture:
    """Immutable source snapshot; addresses disambiguate repeated group IDs."""

    width: float
    height: float
    nodes: tuple
    objects: tuple
    clips: Mapping
    axes_bounds: Mapping


def _transform(value):
    """Interpret numeric affine attributes only, never SVG/path text."""
    result = np.eye(3)
    position = 0
    while value and position < len(value):
        match = _TRANSFORM.match(value, position)
        if match is None:
            raise ValueError(f"unsupported source transform: {value}")
        try:
            values = [
                float(part) for part in re.split(r"[\s,]+", match[2].strip()) if part
            ]
        except ValueError as error:
            raise ValueError("non-numeric source transform") from error
        if not all(math.isfinite(part) for part in values):
            raise ValueError("nonfinite source transform")
        part = np.eye(3)
        kind = match[1]
        if kind == "translate" and len(values) in (1, 2):
            part[:2, 2] = (values[0], values[1] if len(values) == 2 else 0)
        elif kind == "scale" and len(values) in (1, 2):
            part[0, 0], part[1, 1] = values[0], values[-1]
        elif kind == "matrix" and len(values) == 6:
            a, b, c, d, x, y = values
            part = np.array([[a, c, x], [b, d, y], [0, 0, 1]])
        elif kind == "rotate" and len(values) in (1, 3):
            angle = math.radians(values[0])
            part[:2, :2] = [
                [math.cos(angle), -math.sin(angle)],
                [math.sin(angle), math.cos(angle)],
            ]
            if len(values) == 3:
                origin = np.asarray(values[1:])
                part[:2, 2] = origin - part[:2, :2] @ origin
        else:
            raise ValueError("unsupported source transform arguments")
        if abs(np.linalg.det(part[:2, :2])) == 0:
            raise ValueError("degenerate source transform")
        result = result @ part
        position = match.end()
    return result


def _points(matrix, points):
    values = np.asarray(points, dtype=float)
    if values.ndim != 2 or values.shape[1] != 2 or not np.isfinite(values).all():
        raise ValueError(
            "only finite flat polygon rings/marker coordinates are supported"
        )
    x, y = values.T
    return np.column_stack(
        (
            matrix[0, 0] * x + matrix[0, 1] * y + matrix[0, 2],
            matrix[1, 0] * x + matrix[1, 1] * y + matrix[1, 2],
        )
    )


def _rectangle(element):
    x, y, w, h = element.x, element.y, element.width, element.height
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]


def capture_example_source(plot):
    """Snapshot source identities after compile; do not flush or mutate the plot."""
    canvas = plot.canvas
    if not isinstance(canvas, RecordingCanvas):
        raise TypeError("source capture requires the genuine RecordingCanvas")
    if canvas._pending_picks:
        raise ValueError("compile first: pending scalar identity picks remain")
    composition = canvas.layout.compose(canvas.style, canvas.scale)
    nodes, objects, clips = [], [], {}
    leaves = 0

    def visit(
        element,
        matrix,
        parent=None,
        inherited=None,
        clip=None,
        address="figure",
        gid="",
        opacity=1.0,
        fixed_anchor=None,
    ):
        nonlocal leaves
        if address.count("/") >= 64:
            raise ValueError("unsupported source tree depth/cycle")
        if type(element) is e.Defs:
            if element.attrs:
                raise ValueError("unsupported styled source definitions")
            for definition in element.children:
                if type(definition) in (e.LinearGradient, e.RadialGradient):
                    continue  # Paint definitions are not identity geometry.
                if type(definition) is not e.ClipPath or definition.attrs:
                    raise ValueError("unsupported source definition/clip")
                if definition.id in clips or len(definition.children) != 1:
                    raise ValueError("ambiguous source clip definition")
                child = definition.children[0]
                if type(child) not in (e.Polygon, e.Rectangle):
                    raise ValueError("unsupported source clip silhouette")
                paint_only = {
                    "fill",
                    "stroke",
                    "stroke-width",
                    "stroke-linecap",
                    "stroke-dasharray",
                    "fill-opacity",
                    "stroke-opacity",
                }
                if set(child.attrs) - paint_only:
                    raise ValueError("unsupported source clip attributes")
                points = child.points if type(child) is e.Polygon else _rectangle(child)
                points = _points(matrix, points)
                shape = Polygon(points)
                if not shape.is_valid or shape.is_empty or shape.area <= 0:
                    raise ValueError("invalid source clip polygon")
                clips[definition.id] = {"kind": "polygon", "points": points}
            return
        allowed = (
            e.SVG,
            e.Group,
            e.Line,
            e.Polyline,
            e.Polygon,
            e.Rectangle,
            e.Circle,
            e.Ellipse,
            e.Text,
            DeferredMarkerBatch,
        )
        if type(element) not in allowed:
            raise ValueError(
                f"unsupported source element at {address}: {type(element).__name__}"
            )
        # Marker calls record their authored center in the parent's display
        # space separately from the typed SVG tree. Recover it from that
        # source record, not from the compiled geometry. A compound marker's
        # own transform and off-center children must not move this anchor.
        recorded_root = canvas._fixed_glyph_roots.get(id(element))
        if recorded_root is not None:
            if recorded_root[0] is not element or fixed_anchor is not None:
                raise ValueError("inconsistent/nested source fixed glyph root")
            fixed_anchor = tuple(float(v) for v in _points(matrix, [recorded_root[1]])[0])
        attrs = dict(element.attrs)
        # Rounded rectangles retain their authored rectangle geometry in the
        # descriptor; rx/ry are consumed only when compiling their paint ring.
        if type(element) is e.Rectangle:
            attrs.pop("rx", None)
            attrs.pop("ry", None)
        matrix = matrix @ _transform(attrs.pop("transform", None))
        if type(element) is e.SVG:
            if (
                attrs.pop("viewBox", f"0 0 {element.width} {element.height}")
                != f"0 0 {element.width} {element.height}"
            ):
                raise ValueError("unsupported source SVG viewBox")
            matrix = matrix @ _transform(
                f"translate({element.x or 0},{element.y or 0})"
            )
        effective = {
            **(inherited or {}),
            **{
                key: value
                for key, value in attrs.items()
                if key not in {"opacity", "clip-path"}
            },
        }
        opacity *= float(attrs.get("opacity", 1))
        if not math.isfinite(opacity) or not 0 <= opacity <= 1:
            raise ValueError("unsupported source opacity")
        if "clip-path" in attrs:
            match = re.fullmatch(r"url\(#([^()]+)\)", attrs["clip-path"])
            if match is None or (clip is not None and clip != match[1]):
                raise ValueError("unsupported nested source clip policy")
            clip = match[1]
        kind = "markers" if type(element) is DeferredMarkerBatch else element.name
        if kind == "svg":
            geometry = {"width": element.width, "height": element.height}
        elif kind == "markers":
            geometry = {"symbol": element.symbol, "precision": settings.precision}
            if element.pick_only:
                geometry["pick_only"] = True
            if element.dense:
                geometry["dense"] = True
        else:
            geometry = {key: getattr(element, key) for key in element.props}
            if kind == "text":
                geometry["text"] = element.text
                if element.data_anchor is not None:
                    geometry["attachment"] = {
                        "kind": "data",
                        "anchor": element.data_anchor,
                    }
        group = kind in {"svg", "g"}
        if fixed_anchor is not None and not group:
            if kind not in {"line", "polyline", "polygon", "rect", "circle", "ellipse"} or clip is None:
                raise ValueError("source fixed glyph requires a clipped data leaf")
            geometry["fixed_anchor"] = fixed_anchor
        layer_kind = {
            "markers": "scatter",
            "circle": "scatter",
            "ellipse": "scatter",
            "rect": "polygon",
            "polygon": "polygon",
            "line": "line",
            "polyline": "line",
            "text": "text",
        }.get(kind)
        layer = None if group else f"layer-{leaves:04d}-{layer_kind}"
        identifier = f"node-{len(nodes)}"
        node = {
            "id": identifier,
            "parent": parent,
            "source_id": element.id,
            "kind": "group" if kind == "g" else kind,
            "matrix": tuple(
                float(matrix[i, j])
                for i, j in ((0, 0), (1, 0), (0, 1), (1, 1), (0, 2), (1, 2))
            ),
            "attrs": attrs,
            "geometry": geometry,
            "layer": layer,
        }
        nodes.append(_freeze(node))
        gid = element.id or gid
        if group:
            for index, child in enumerate(element.children):
                visit(
                    child,
                    matrix,
                    identifier,
                    effective,
                    clip,
                    f"{address}/{kind}[{index}]",
                    gid,
                    opacity,
                    fixed_anchor,
                )
            return
        order = leaves
        leaves += 1
        metadata = (
            element.metadata
            if type(element) in (DeferredMarkerBatch, e.Polygon)
            else None
        )
        if not metadata:
            return
        if kind == "markers":
            if element.symbol not in {"circle", "square"}:
                raise ValueError("unsupported source marker hull")
            points = _points(matrix, np.column_stack((element.x, element.y)))
            shape = {
                "symbol": element.symbol,
                "x": points[:, 0],
                "y": points[:, 1],
                "sizes": element.sizes,
                "colors": element.colors,
                "opacity": element.opacity_values,
                "pick_only": element.pick_only,
                "dense": element.dense,
            }
            metadata = tuple(metadata)
            source_rows = tuple(range(len(metadata)))
        else:
            points = _points(matrix, element.points)
            if len(points) > 1 and np.array_equal(points[0], points[-1]):
                points = points[:-1]
            if len(points) < 3 or not Polygon(points).is_valid:
                raise ValueError("unsupported invalid source polygon ring")
            shape = {"rings": (points,), "x": points[:, 0], "y": points[:, 1]}
            metadata = (metadata,)
            source_rows = (0,) * len(points)
        if not all(
            isinstance(item, Mapping)
            and isinstance(item.get("object_id"), str)
            and item["object_id"]
            for item in metadata
        ):
            raise ValueError("source business identity is missing")
        if any(set(item) - set(FIELDS) for item in metadata):
            raise ValueError("unsupported source business metadata fields")
        objects.append(
            _freeze(
                {
                    "source_address": address,
                    "node_id": identifier,
                    "layer_id": layer,
                    "group_id": gid,
                    "kind": kind,
                    "paint_order": order,
                    "geometry": shape,
                    "business_metadata": metadata,
                    "source_rows": source_rows,
                    "object_count": len(metadata),
                    "attrs": effective,
                    "ancestor_opacity": opacity,
                    "clip_id": clip,
                }
            )
        )

    visit(
        composition.svg,
        np.array([[1.0, 0, 0], [0, -1.0, composition.height], [0, 0, 1.0]]),
    )
    for record in objects:
        if record["clip_id"] is not None and record["clip_id"] not in clips:
            raise ValueError("unresolved source clip")
    axes = composition.placements["axes"]
    bounds = {
        "x_min": axes.x,
        "x_max": axes.x + axes.width,
        "y_min": composition.height - axes.y - axes.height,
        "y_max": composition.height - axes.y,
    }
    return SourceCapture(
        composition.width,
        composition.height,
        tuple(nodes),
        tuple(objects),
        _freeze(clips),
        _freeze(bounds),
    )


def _same_array(actual, expected, label):
    try:
        np.testing.assert_array_equal(actual, expected)
    except AssertionError as error:
        raise ValueError(f"source binding {label} drift") from error


def _metadata_columns(metadata, source_rows):
    result = {}
    for name in FIELDS:
        if not any(name in item for item in metadata):
            continue
        values = [item.get(name) for item in metadata]
        if name in NUMERIC_FIELDS:
            if any(
                value is not None
                and (
                    isinstance(value, (bool, np.bool_))
                    or not isinstance(value, (int, float, np.number))
                )
                for value in values
            ):
                raise ValueError(f"unsupported source metadata type: {name}")
            values = [np.nan if value is None else value for value in values]
            dtype = np.float64
        else:
            if any(
                value is not None and not isinstance(value, str) for value in values
            ):
                raise ValueError(f"unsupported source metadata type: {name}")
            values = ["" if value is None else value for value in values]
            dtype = str
        result[name] = np.asarray([values[index] for index in source_rows], dtype=dtype)
    return result


def bind_family_oracle(scene, captured):
    """Fail closed on descriptor/layer/row/paint/identity drift; return source records.

    Geometry is checked in its declared transport encoding, avoiding a loose
    absolute tolerance that could hide swapped nearby rows. Numeric metadata is
    normalized to float64 on the wire. Polygon source_rows are object indices
    (all zero for one source polygon), not fabricated per-vertex identities.
    """
    if (
        scene.viewport.get("reference_width") != captured.width
        or scene.viewport.get("reference_height") != captured.height
        or scene.viewport.get("data_bounds") != captured.axes_bounds
        or any(
            scene.projection_info.get(key) != value
            for key, value in captured.axes_bounds.items()
        )
    ):
        raise ValueError("source viewport/frame drift")
    display = scene.native_display
    if display is None or tuple(display["nodes"]) != captured.nodes:
        raise ValueError("source tree address/geometry/order drift")
    expected_layers = tuple(node["layer"] for node in captured.nodes if node["layer"])
    if tuple(layer.id for layer in scene.layers) != expected_layers:
        raise ValueError("source layer address/order drift")
    if set(scene.clips) != set(captured.clips):
        raise ValueError("source clip inventory drift")
    for key, clip in captured.clips.items():
        if scene.clips[key].kind != clip["kind"]:
            raise ValueError("source clip policy drift")
        _same_array(scene.clips[key].points, clip["points"], "clip geometry")
    layers = {layer.id: layer for layer in scene.layers}
    bound = []
    for record in captured.objects:
        layer = layers[record["layer_id"]]
        kind = "scatter" if record["kind"] == "markers" else "polygon"
        if (
            layer.kind != kind
            or layer.group_id != record["group_id"]
            or layer.zorder != record["paint_order"]
            or layer.space != "data"
            or layer.clip_id != record["clip_id"]
            or layer.interaction != "hover-and-detail"
        ):
            raise ValueError("source layer address/policy drift")
        if dict(layer.style.get("native_attrs", {})) != dict(record["attrs"]):
            raise ValueError("source paint attributes drift")
        metadata_columns = _metadata_columns(
            record["business_metadata"], record["source_rows"]
        )
        if tuple(metadata_columns) != layer.hover_fields:
            raise ValueError("source metadata fields drift")
        shape = record["geometry"]
        expected_columns = set(metadata_columns) | {"x", "y"}
        for axis in ("x", "y"):
            encoding = layer.coordinate_encoding.get(axis)
            if encoding is None:
                raise ValueError("source geometry encoding missing")
            values = np.asarray(shape[axis], dtype=float)
            if encoding.kind == "relative-f32":
                origin = float(values.min())
                scale = float(values.max() - origin) or 1.0
                if (
                    encoding.origin != origin
                    or encoding.scale != scale
                    or encoding.max_error_pixels > 0.05
                ):
                    raise ValueError("source geometry encoding policy drift")
                expected = ((values - origin) / scale).astype(np.float32)
                reconstructed = expected.astype(np.float64) * scale + origin
                # Native compile_canvas supplies full composition width/height
                # to _encode_xy and supported_zoom=1. Independently measure the
                # source error: a forged certificate must not authorize a lossy
                # relative-f32 encoding when the real compiler chose float64.
                pixel_span = captured.width if axis == "x" else captured.height
                error_pixels = (
                    float(np.max(np.abs(reconstructed - values))) / scale * pixel_span
                )
                if (
                    not math.isfinite(error_pixels)
                    or error_pixels > 0.05
                    or encoding.max_error_pixels < error_pixels
                ):
                    raise ValueError("source geometry encoding precision drift")
            elif encoding.kind == "absolute-f64":
                if encoding.origin != 0 or encoding.scale != 1:
                    raise ValueError("source geometry encoding policy drift")
                expected = values
            else:
                raise ValueError("unsupported source geometry encoding")
            _same_array(layer.data[axis], expected, f"{axis} geometry")
        for name, values in metadata_columns.items():
            _same_array(layer.data[name], values, f"{name} metadata")
        if kind == "scatter":
            expected_columns |= {"size", "opacity", "color_index"}
            _same_array(
                layer.data["size"], np.asarray(shape["sizes"], dtype=np.float32), "size"
            )
            _same_array(
                layer.data["opacity"],
                np.asarray(shape["opacity"], dtype=np.float32),
                "opacity",
            )
            indices = np.asarray(layer.data["color_index"])
            if (
                layer.palette is None
                or indices.dtype.kind not in {"i", "u"}
                or np.any(indices < 0)
                or np.any(indices >= len(layer.palette))
            ):
                raise ValueError("source palette index drift")
            _same_array(
                np.asarray(layer.palette)[indices], shape["colors"], "paint color"
            )
        else:
            expected_columns |= {"polygon_id", "ring_id", "vertex_index"}
            count = len(record["source_rows"])
            _same_array(layer.data["polygon_id"], np.zeros(count), "polygon object")
            _same_array(layer.data["ring_id"], np.zeros(count), "polygon ring")
            _same_array(layer.data["vertex_index"], np.arange(count), "polygon vertex")
        if set(layer.data.columns) != expected_columns:
            raise ValueError("source row columns drift")
        bound.append(_freeze({**record, "clip": captured.clips.get(record["clip_id"])}))
    interactive = {layer.id for layer in scene.layers if layer.interaction != "none"}
    if interactive != {record["layer_id"] for record in captured.objects}:
        raise ValueError("unbound interactive source layer")
    return tuple(bound)
