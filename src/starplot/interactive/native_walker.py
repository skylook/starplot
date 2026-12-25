"""Finalized native typed tree to immutable Scene, without serialization."""

import math
import re
from numbers import Real

import numpy as np

from starplot.interactive.canvas import DeferredMarkerBatch
from starplot.interactive.commands import ClipGeometry, CoordinateSpace, DrawingCommand
from starplot.interactive.native_display import REF, validate_attrs
from starplot.interactive.native_image import MAX_IMAGES, decode_image
from starplot.interactive.recorder import DrawingRecorder
from starplot.interactive.scene import readonly_array
from starplot.interactive.scene_compiler import SceneCompiler
from starplot.settings import settings
from starplot.svg import elements as e
from starplot.svg.layout import Composition, RegionPlacement

# Native axes clips reuse their background polygon, including its paint CSS.
# These paint-only attributes do not alter polygon/rectangle clip silhouettes;
# all other attributes require explicit support rather than silent removal.
_CLIP_CHILD_PAINT_ATTRS = frozenset(
    {
        "fill",
        "stroke",
        "stroke-width",
        "stroke-linecap",
        "stroke-dasharray",
        "fill-opacity",
        "stroke-opacity",
    }
)


def _matrix(value):
    """Read numeric transform attributes, never serialized SVG or path text."""
    result = np.eye(3)
    if value is None:
        return result
    pattern = re.compile(r"\s*(translate|scale|rotate|matrix)\s*\(([^()]*)\)\s*,?\s*")
    position = 0
    while position < len(value):
        match = pattern.match(value, position)
        if match is None:
            raise ValueError("unsupported native transform")
        values = [float(v) for v in re.split(r"[\s,]+", match[2].strip()) if v]
        if not all(math.isfinite(v) for v in values):
            raise ValueError("nonfinite native transform")
        matrix = np.eye(3)
        kind = match[1]
        if kind == "translate" and len(values) in (1, 2):
            matrix[:2, 2] = values if len(values) == 2 else [values[0], 0]
        elif kind == "scale" and len(values) in (1, 2):
            matrix[0, 0], matrix[1, 1] = values if len(values) == 2 else values * 2
        elif kind == "rotate" and len(values) in (1, 3):
            angle = math.radians(values[0])
            matrix[:2, :2] = [
                [math.cos(angle), -math.sin(angle)],
                [math.sin(angle), math.cos(angle)],
            ]
            if len(values) == 3:
                origin = np.asarray(values[1:])
                matrix[:2, 2] = origin - matrix[:2, :2] @ origin
        elif kind == "matrix" and len(values) == 6:
            a, b, c, d, x, y = values
            matrix = np.array([[a, c, x], [b, d, y], [0, 0, 1]])
        else:
            raise ValueError("unsupported native transform arguments")
        result = result @ matrix
        position = match.end()
    return result


def _affine(matrix):
    return tuple(
        float(matrix[i, j]) for i, j in ((0, 0), (1, 0), (0, 1), (1, 1), (0, 2), (1, 2))
    )


def _affine_term(coefficient, values):
    values = np.asarray(values)
    if coefficient != 0:
        return coefficient * values
    # Nonfinite projected coordinates must not contaminate an independent
    # output axis through 0 * inf/NaN. Keep finite multiplication (including
    # signed zero and dtype promotion) unchanged, using only a boolean mask
    # beyond the multiplication's normal result allocation.
    finite = np.isfinite(values)
    result = np.multiply(coefficient, values, where=finite, out=None)
    if result.ndim == 0:
        return result if finite else result.dtype.type(coefficient)
    np.logical_not(finite, out=finite)
    np.copyto(result, coefficient, where=finite)
    return result


def _xy(matrix, x, y):
    return (
        _affine_term(matrix[0, 0], x) + _affine_term(matrix[0, 1], y) + matrix[0, 2],
        _affine_term(matrix[1, 0], x) + _affine_term(matrix[1, 1], y) + matrix[1, 2],
    )


def _points(matrix, points):
    if not len(points):
        return []
    x, y = np.asarray(points, dtype=float).T
    return list(zip(*_xy(matrix, x, y)))


def _plain(value):
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, np.generic):
        return value.item()
    return value


class _Walker:
    def __init__(self, composition, fixed_glyph_roots=None):
        self.composition = composition
        self.recorder = DrawingRecorder()
        self.nodes = []
        self.definitions = {}
        self.clips = {}
        self.image_count = 0
        self.fixed_glyph_roots = fixed_glyph_roots or {}

    def fail(self, element, path, reason):
        raise NotImplementedError(f"{type(element).__name__} at {path}: {reason}")

    def definition(self, element, matrix, path):
        if element.id in self.definitions:
            self.fail(
                element, path, "duplicate/scoped definition ids require scope remapping"
            )
        if type(element) is e.ClipPath:
            if (
                element.attrs
                or len(element.children) != 1
                or type(element.children[0]) not in (e.Polygon, e.Rectangle)
            ):
                self.fail(element, path, "only one polygon/rectangle clip is supported")
            child = element.children[0]
            child_path = f"{path}/clip[{element.id}]/child[0]"
            try:
                validate_attrs(child.attrs)
                unsupported = set(child.attrs) - _CLIP_CHILD_PAINT_ATTRS
                if unsupported:
                    self.fail(
                        child,
                        child_path,
                        f"unsupported clip attributes: {sorted(unsupported)}",
                    )
            except (ValueError, TypeError) as error:
                self.fail(child, child_path, str(error))
            points = child.points if type(child) is e.Polygon else self.rectangle(child)
            geometry = {"points": points}
            kind = "clip"
            self.clips[element.id] = ClipGeometry(
                "polygon", tuple(_points(matrix, points))
            )
        elif type(element) in (e.LinearGradient, e.RadialGradient):
            if element.attrs:
                self.fail(element, path, "non-default gradient units/spread/transform")
            geometry = {key: getattr(element, key) for key in element.props}
            stops = []
            for child in element.children:
                if type(child) is not e.Stop or set(child.attrs) - {
                    "stop-color",
                    "stop-opacity",
                }:
                    self.fail(child, path, "unsupported gradient stop")
                # Match native Stop.render_offset's percent quantization.
                stops.append(
                    (
                        int(child.offset * 100) / 100,
                        child.attrs["stop-color"],
                        child.attrs.get("stop-opacity", 1),
                    )
                )
            geometry["stops"] = stops
            if type(element) is e.RadialGradient:
                for key in ("cx", "cy", "r"):
                    geometry[key] = int(geometry[key] * 100) / 100
            kind = element.name
        else:
            self.fail(element, path, "unsupported definition")
        self.definitions[element.id] = {"kind": kind, "geometry": geometry}

    @staticmethod
    def rectangle(element):
        x, y, w, h = element.x, element.y, element.width, element.height
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]

    @staticmethod
    def rounded_rectangle(element, rx, ry):
        # Leaf paths are polylines, so rounded corners become arc chords.  Eight
        # segments per quarter keep the sagitta under ~0.005r -- below a pixel
        # for legend backgrounds, whose paper-plane leaf never rescales.
        x, y, w, h = element.x, element.y, element.width, element.height
        rx, ry = min(rx, w / 2), min(ry, h / 2)
        if rx <= 0 or ry <= 0:
            return _Walker.rectangle(element)

        segments = 8
        points = []
        for cx, cy, a0, a1 in (
            (x + w - rx, y + ry, -math.pi / 2, 0),  # top-right
            (x + w - rx, y + h - ry, 0, math.pi / 2),  # bottom-right
            (x + rx, y + h - ry, math.pi / 2, math.pi),  # bottom-left
            (x + rx, y + ry, math.pi, math.pi * 3 / 2),  # top-left
        ):
            for index in range(segments + 1):
                angle = a0 + (a1 - a0) * index / segments
                points.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
        points.append(points[0])
        return points

    def walk(
        self,
        element,
        matrix,
        parent=None,
        inherited=None,
        clip=None,
        path="figure",
        gid="",
        fixed_anchor=None,
    ):
        if path.count("/") >= 64:
            self.fail(element, path, "native tree exceeds depth 64 or contains a cycle")
        attrs = dict(element.attrs)
        root = self.fixed_glyph_roots.get(id(element))
        if root is not None:
            if root[0] is not element or fixed_anchor is not None:
                self.fail(element, path, "inconsistent/nested fixed glyph root")
            # Canvas supplied the marker center in its parent's display
            # space. Apply the parent matrix, not the symbol's own transform;
            # every descendant shares this world anchor, including children
            # whose centers differ from the compound marker's center.
            fixed_anchor = tuple(float(v) for v in _xy(matrix, *root[1]))
            if not all(math.isfinite(v) for v in fixed_anchor):
                self.fail(element, path, "nonfinite fixed glyph anchor")
        # Rounded-rect radii are baked into the polygon ring below, so they
        # must not survive as attrs (leaf paths have no corner-radius channel).
        corner_rx = attrs.pop("rx", None) if type(element) is e.Rectangle else None
        corner_ry = attrs.pop("ry", None) if type(element) is e.Rectangle else None
        try:
            matrix = matrix @ _matrix(attrs.pop("transform", None))
            if type(element) is e.Image:
                if self.image_count >= MAX_IMAGES:
                    self.fail(element, path, "image overlay budget exceeded")
                self.image_count += 1
                if attrs.pop("preserveAspectRatio", None) != "none" or element.children:
                    self.fail(element, path, "unsupported native image layout")
                png = decode_image(attrs.pop("href", None))
            if type(element) is e.SVG:
                expected = f"0 0 {element.width} {element.height}"
                if attrs.pop("viewBox", expected) != expected:
                    self.fail(element, path, "custom SVG viewBox")
                matrix = matrix @ _matrix(
                    f"translate({element.x or 0}, {element.y or 0})"
                )
            validate_attrs(attrs)
        except (ValueError, TypeError) as error:
            self.fail(element, path, str(error))
        if type(element) is e.Defs:
            if element.attrs:
                self.fail(element, path, "styled/transformed defs are unsupported")
            for child in element.children:
                self.definition(child, matrix, path + "/defs")
            return
        if type(element) not in (
            e.SVG,
            e.Group,
            e.Line,
            e.Polyline,
            e.Polygon,
            e.Rectangle,
            e.Image,
            e.Circle,
            e.Ellipse,
            e.Text,
            DeferredMarkerBatch,
        ):
            self.fail(element, path, "unsupported typed element")
        effective = {
            **(inherited or {}),
            **{k: v for k, v in attrs.items() if k not in {"opacity", "clip-path"}},
        }
        if "clip-path" in attrs:
            reference = REF.fullmatch(attrs["clip-path"])[1]
            if clip is not None and clip != reference:
                self.fail(
                    element, path, "nested differing clips require clip-stack support"
                )
            clip = reference
        kind = "markers" if isinstance(element, DeferredMarkerBatch) else element.name
        geometry = {}
        if kind == "svg":
            geometry = {"width": element.width, "height": element.height}
        elif kind == "markers":
            geometry = {"symbol": element.symbol, "precision": settings.precision}
            if element.pick_only:
                geometry["pick_only"] = True
            if element.dense:
                geometry["dense"] = True
        elif kind != "g":
            geometry = {key: getattr(element, key) for key in element.props}
            if kind == "text":
                geometry["text"] = element.text
                element.validate_data_anchor()
                if element.data_anchor is not None:
                    geometry["attachment"] = {"kind": "data", "anchor": element.data_anchor}
        if fixed_anchor is not None and kind not in {"svg", "g"}:
            if kind not in {"line", "polyline", "polygon", "rect", "circle", "ellipse"} or clip is None:
                self.fail(element, path, "fixed glyph requires a clipped data glyph leaf")
            geometry["fixed_anchor"] = fixed_anchor
        node = {
            "id": f"node-{len(self.nodes)}",
            "parent": parent,
            "source_id": element.id,
            "kind": "group" if kind == "g" else kind,
            "matrix": _affine(matrix),
            "attrs": attrs,
            "geometry": geometry,
            "layer": None,
        }
        self.nodes.append(node)
        gid = element.id or gid
        if kind in {"svg", "g"}:
            for index, child in enumerate(element.children):
                self.walk(
                    child,
                    matrix,
                    node["id"],
                    effective,
                    clip,
                    f"{path}/{kind}[{index}]",
                    gid=gid,
                    fixed_anchor=fixed_anchor,
                )
            return
        index = len(self.recorder.commands)
        style = {"source_units": "svg_pixels", "native_attrs": effective}
        common = dict(
            style=style, gid=gid, zorder=index, space=CoordinateSpace.DATA, clip_id=clip
        )
        if kind == "markers":
            if element.metadata_schema is not None:
                from starplot.interactive.business_metadata import SCHEMA_STYLE_KEY

                style[SCHEMA_STYLE_KEY] = element.metadata_schema
            x, y = _xy(matrix, element.x, element.y)
            # The browser excludes nonfinite points as whole pairs. Do not let
            # a finite axis of such a point distort the compact encoding range
            # of valid rows after the independent affine arithmetic above.
            valid = np.isfinite(x)
            np.logical_and(valid, np.isfinite(y), out=valid)
            if not valid.all():
                np.logical_not(valid, out=valid)
                np.copyto(x, np.nan, where=valid)
                np.copyto(y, np.nan, where=valid)
            del valid
            x = readonly_array(x)
            y = readonly_array(y)
            self.recorder.record_scatter(
                x,
                y,
                element.sizes,
                element.colors,
                element.opacity_values,
                element.metadata or (),
                style_dict=style,
                gid=gid,
                zorder=index,
                clip_id=clip,
            )
            self.recorder.commands[-1]._owned_by_walker = True
            del x, y
        elif kind == "image":
            self.recorder.commands.append(
                DrawingCommand(kind="image", data={"png": png}, **common)
            )
        elif kind in {"circle", "ellipse"}:
            x, y = _xy(matrix, element.cx, element.cy)
            size = 2 * (element.r if kind == "circle" else element.rx)
            self.recorder.record_scatter(
                [x],
                [y],
                [size],
                effective.get("fill", "black"),
                effective.get("fill-opacity", 1),
                (),
                style_dict=style,
                gid=gid,
                zorder=index,
                clip_id=clip,
            )
        elif kind in {"rect", "polygon"}:
            if kind == "rect" and (corner_rx or corner_ry):
                points = self.rounded_rectangle(
                    element,
                    corner_rx if corner_rx is not None else corner_ry,
                    corner_ry if corner_ry is not None else corner_rx,
                )
            else:
                points = self.rectangle(element) if kind == "rect" else element.points
            self.recorder.commands.append(
                DrawingCommand(
                    kind="polygon",
                    data={"points": _points(matrix, points)},
                    metadata=(
                        [element.metadata]
                        if getattr(element, "metadata", None)
                        else []
                    ),
                    **common,
                )
            )
        elif kind in {"line", "polyline"}:
            points = (
                [(element.x1, element.y1), (element.x2, element.y2)]
                if kind == "line"
                else element.points
            )
            points = _points(matrix, points)
            x, y = zip(*points) if points else ([], [])
            self.recorder.commands.append(
                DrawingCommand(kind="line", data={"x": x, "y": y}, **common)
            )
        elif kind == "text":
            x, y = _xy(matrix, element.x, element.y)
            self.recorder.commands.append(
                DrawingCommand(
                    kind="text",
                    data={"x": float(x), "y": float(y), "text": element.text},
                    **common,
                )
            )
        node["layer"] = f"layer-{index:04d}-{self.recorder.commands[-1].kind.value}"


def compile_canvas(canvas):
    composition = canvas.layout.compose(canvas.style, canvas.scale)
    return compile_composition(
        composition, fixed_glyph_roots=getattr(canvas, "_fixed_glyph_roots", None)
    )


def compile_composition(composition, *, fixed_glyph_roots=None):
    """Compile a finalized source-display tree without composing or flushing picks."""
    if not isinstance(composition, Composition):
        raise TypeError("native compilation requires a Composition")
    if type(composition.svg) is not e.SVG:
        raise TypeError("native Composition requires an SVG root")
    axes = composition.placements.get("axes")
    if not isinstance(axes, RegionPlacement):
        raise ValueError("native Composition requires an axes placement")  # noqa: TRY004 - frame contract
    values = (
        composition.width,
        composition.height,
        axes.x,
        axes.y,
        axes.width,
        axes.height,
    )
    if any(
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, Real)
        or not math.isfinite(value)
        for value in values
    ):
        raise ValueError("native Composition frame must be finite numeric values")
    if min(composition.width, composition.height, axes.width, axes.height) <= 0:
        raise ValueError("native Composition dimensions must be positive")
    mode = composition.native_paint_surface
    if mode is not None and (type(mode) is not str or mode != "unified-leaf"):
        raise ValueError("native_paint_surface must be None or 'unified-leaf'")
    walker = _Walker(composition, fixed_glyph_roots)
    # The one and only y inversion. All coordinates have already undergone
    # upstream projection/inversion/layout and must never revisit the catalog.
    walker.walk(
        composition.svg,
        np.array([[1.0, 0, 0], [0, -1.0, composition.height], [0, 0, 1.0]]),
    )
    axes = composition.placements["axes"]
    width, height = composition.width, composition.height
    projection = {
        "x_min": axes.x,
        "x_max": axes.x + axes.width,
        "y_min": height - axes.y - axes.height,
        "y_max": height - axes.y,
        "axes_bbox": (
            axes.x / width,
            (height - axes.y - axes.height) / height,
            axes.width / width,
            axes.height / height,
        ),
        "clip_geometries": walker.clips,
    }
    display = _plain(
        {"version": 2 if any("attachment" in node["geometry"] for node in walker.nodes) else 1,
         "nodes": walker.nodes, "definitions": walker.definitions}
    )
    if mode is not None:
        display.update(version=3, paint_surface=mode)
    if any("fixed_anchor" in node["geometry"] for node in walker.nodes):
        display.update(version=4, paint_surface=mode or "classic")
    return SceneCompiler().compile(
        walker.recorder.commands,
        projection,
        {"source_axes_width": axes.width},
        width,
        height,
        False,
        native_display=display,
    )
