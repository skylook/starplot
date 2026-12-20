"""Bounded native display descriptors, gated from legacy renderers.

This is data, never SVG markup. Matrices map native local coordinates to final
Scene coordinates. Node order is preorder paint order; parent ids express
isolated compositing, independently of the legacy legend group_id.
"""

import math
import re
from collections.abc import Mapping, Sequence

from pydantic_extra_types.color import Color

KINDS = {
    "svg",
    "group",
    "line",
    "polyline",
    "polygon",
    "rect",
    "image",
    "circle",
    "ellipse",
    "text",
    "markers",
}
FIXED_GLYPH_KINDS = {"line", "polyline", "polygon", "rect", "circle", "ellipse"}
SYMBOLS = {
    "plus",
    "circle",
    "square",
    "star",
    "diamond",
    "triangle",
    "circle_cross",
    "circle_crosshair",
    "circle_line",
    "comet",
    "star_4",
    "star_8",
    "ellipse",
    "satellite",
}
NUMERIC_ATTRS = {
    "opacity",
    "fill-opacity",
    "stroke-opacity",
    "stroke-width",
    "font-size",
    "stroke-miterlimit",
    "pathLength",
    "letter-spacing",
}
TEXT_ATTRS = {
    "font-family",
    "font-weight",
    "font-style",
    "text-anchor",
    "dominant-baseline",
    "alignment-baseline",
    "stroke-linecap",
    "stroke-linejoin",
    "fill-rule",
    "paint-order",
    "stroke-dasharray",
}
PAINT_ATTRS = {"fill", "stroke"}
ALLOWED_ATTRS = NUMERIC_ATTRS | TEXT_ATTRS | PAINT_ATTRS | {"clip-path"}
# SVG/HTML5 allow digit-leading ids and the native canvas emits them via
# gradient_hash(); requiring an alpha first char would fail closed on a
# legitimate native paint reference.
ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:-]*$")
REF = re.compile(r"^url\(#([A-Za-z0-9_][A-Za-z0-9_.:-]*)\)$")


def _finite(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError("native display numbers must be finite")


def validate_attrs(attrs, definitions=None):
    if not isinstance(attrs, Mapping):
        raise ValueError("native attributes must be a mapping")  # noqa: TRY004
    if set(attrs) - ALLOWED_ATTRS:
        raise ValueError(f"unsupported native attributes: {set(attrs) - ALLOWED_ATTRS}")
    for key, value in attrs.items():
        if key in NUMERIC_ATTRS:
            _finite(value)
            if "opacity" in key and not 0 <= value <= 1:
                raise ValueError("native opacity must be between zero and one")
        elif key in PAINT_ATTRS or key == "clip-path":
            if not isinstance(value, str):
                raise ValueError("native paint must be a string")
            match = REF.fullmatch(value)
            if match:
                if definitions is not None and match[1] not in definitions:
                    raise ValueError("unknown native definition reference")
                if definitions is not None:
                    is_clip = definitions[match[1]]["kind"] == "clip"
                    if is_clip != (key == "clip-path"):
                        raise ValueError(
                            "native paint/clip reference has the wrong definition kind"
                        )
            elif key == "clip-path" or value != "none":
                if key == "clip-path":
                    raise ValueError("native clips require local references")
                Color(value)
        elif not isinstance(value, (str, int)) or any(
            c in str(value) for c in "<>;{}\\"
        ):
            raise ValueError("unsafe native text attribute")


def validate_native_display(value, layer_ids, *, layer_planes=None):
    if not isinstance(value, Mapping):
        raise ValueError("invalid native display envelope")  # noqa: TRY004 - wire validation contract
    version = value.get("version")
    if type(version) is not int or version not in (1, 2, 3, 4):
        raise ValueError("unsupported native display version")
    keys = {"version", "nodes", "definitions"}
    if version in (3, 4):
        keys.add("paint_surface")
    if set(value) != keys:
        raise ValueError("invalid native display envelope")
    if version in (3, 4) and (
        type(value["paint_surface"]) is not str
        or value["paint_surface"] not in (
            ("unified-leaf",) if version == 3 else ("unified-leaf", "classic")
        )
    ):
        raise ValueError("unsupported native paint surface")
    definitions = value["definitions"]
    if not isinstance(definitions, Mapping):
        raise ValueError("native definitions must be a mapping")  # noqa: TRY004 - wire validation contract
    for key, definition in definitions.items():
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise ValueError("invalid native definition id")
        if (
            not isinstance(definition, Mapping)
            or set(definition) != {"kind", "geometry"}
            or definition["kind"]
            not in {
                "clip",
                "linearGradient",
                "radialGradient",
            }
        ):
            raise ValueError("invalid native definition")
        geometry = definition["geometry"]
        if not isinstance(geometry, Mapping):
            raise ValueError("invalid native definition geometry")  # noqa: TRY004
        if definition["kind"] == "clip":
            if set(geometry) != {"points"}:
                raise ValueError("invalid native clip")
            _points(geometry["points"])
        else:
            expected = (
                {"x1", "y1", "x2", "y2", "stops"}
                if definition["kind"] == "linearGradient"
                else {"cx", "cy", "r", "stops"}
            )
            if set(geometry) != expected:
                raise ValueError("invalid native gradient")
            for name, number in geometry.items():
                if name != "stops":
                    _finite(number)
            for stop in geometry["stops"]:
                if len(stop) != 3:
                    raise ValueError("invalid native gradient stop")
                _finite(stop[0])
                _finite(stop[2])
                if not 0 <= stop[0] <= 1 or not 0 <= stop[2] <= 1:
                    raise ValueError("invalid native gradient stop range")
                Color(stop[1])
    seen = set()
    leaves = []
    parents = {}
    clips = {}
    ancestry = []
    _sequence(value["nodes"])
    for node in value["nodes"]:
        if not isinstance(node, Mapping) or set(node) != {
            "id",
            "parent",
            "source_id",
            "kind",
            "matrix",
            "attrs",
            "geometry",
            "layer",
        }:
            raise ValueError("invalid native node fields")
        identity, parent = node["id"], node["parent"]
        if parent is not None and not isinstance(parent, str):
            raise ValueError("native parent must be an id")
        if (
            not isinstance(identity, str)
            or not ID.fullmatch(identity)
            or identity in seen
        ):
            raise ValueError("invalid or duplicate native node id")
        if parent is not None and (
            parent not in seen or parents[parent] not in {"group", "svg"}
        ):
            raise ValueError("native parent must precede its child and be a container")
        if parent is None:
            if seen:
                raise ValueError("native display must have one root")
        else:
            if parent not in ancestry:
                raise ValueError("native nodes must follow contiguous preorder")
            ancestry = ancestry[: ancestry.index(parent) + 1]
        ancestry.append(identity)
        if len(ancestry) > 64:
            raise ValueError("native display exceeds maximum tree depth 64")
        if node["kind"] not in KINDS:
            raise ValueError("unsupported native node kind")
        if node["source_id"] is not None and not isinstance(node["source_id"], str):
            raise ValueError("native source id must be text")
        _sequence(node["matrix"])
        if len(node["matrix"]) != 6:
            raise ValueError("native matrix must have six numbers")
        for number in node["matrix"]:
            _finite(number)
        validate_attrs(node["attrs"], definitions)
        _geometry(node["kind"], node["geometry"], value["version"])
        local_clip = node["attrs"].get("clip-path")
        clip = REF.fullmatch(local_clip)[1] if local_clip else clips.get(parent)
        clips[identity] = clip
        if "fixed_anchor" in node["geometry"] and (
            not isinstance(node["layer"], str) or clip is None or (
                layer_planes is not None
                and layer_planes.get(node["layer"]) != ("data", clip)
            )
        ):
            raise ValueError("fixed glyph requires a clipped data glyph leaf")
        if node["kind"] in {"group", "svg"}:
            if node["layer"] is not None:
                raise ValueError("native container cannot reference a layer")
        else:
            leaves.append(node["layer"])
        seen.add(identity)
        parents[identity] = node["kind"]
    if leaves != list(layer_ids):
        raise ValueError(
            "native leaves must reference every Scene layer once in paint order"
        )
    return value


def _points(points):
    _sequence(points)
    for point in points:
        _sequence(point)
        if len(point) != 2:
            raise ValueError("native point must have two numbers")
        for value in point:
            _finite(value)


def _geometry(kind, geometry, version=1):
    keys = {
        "svg": {"width", "height"},
        "group": set(),
        "line": {"x1", "y1", "x2", "y2"},
        "polyline": {"points"},
        "polygon": {"points"},
        "rect": {"x", "y", "width", "height"},
        "image": {"x", "y", "width", "height"},
        "circle": {"cx", "cy", "r"},
        "ellipse": {"cx", "cy", "rx", "ry"},
        "text": {"x", "y", "text"},
        "markers": {"symbol", "precision"},
    }[kind]
    if version in (2, 3, 4) and kind == "text" and isinstance(geometry, Mapping) and "attachment" in geometry:
        keys = keys | {"attachment"}
    if version == 4 and kind in FIXED_GLYPH_KINDS and isinstance(geometry, Mapping) and "fixed_anchor" in geometry:
        keys = keys | {"fixed_anchor"}
    # pick_only marks identity-carrying batches that paint nothing; dense marks
    # batches that paint through the leaf plane regardless of row count.
    if kind == "markers" and isinstance(geometry, Mapping):
        keys = keys | {flag for flag in ("pick_only", "dense") if geometry.get(flag)}
    if not isinstance(geometry, Mapping) or set(geometry) != keys:
        raise ValueError("invalid native geometry fields")
    for key, value in geometry.items():
        if key == "attachment":
            if not isinstance(value, Mapping) or set(value) != {"kind", "anchor"} or value["kind"] != "data":
                raise ValueError("invalid native text attachment")
            _points([value["anchor"]])
            continue
        if key == "fixed_anchor":
            _points([value])
            continue
        if key in ("pick_only", "dense"):
            if value is not True:
                raise ValueError("native pick_only/dense flags must be true")
            continue
        if key == "points":
            _points(value)
        elif key == "symbol":
            if value not in SYMBOLS:
                raise ValueError("unknown native marker symbol")
        elif key == "text":
            if not isinstance(value, str):
                raise ValueError("native text must be a string")
        else:
            _finite(value)
            if key in {"width", "height", "r", "rx", "ry"} and value < 0:
                raise ValueError("native geometry sizes must be nonnegative")
            if key == "precision" and (type(value) is not int or not 0 <= value <= 16):
                raise ValueError("native precision must be an integer from 0 to 16")


def _sequence(value):
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError("native geometry requires a sequence")  # noqa: TRY004 - wire validation contract


def require_legacy_scene(scene):
    if scene.native_display is not None or any(
        "native_attrs" in layer.style for layer in scene.layers
    ):
        raise NotImplementedError(
            "native-display Scene requires the P2b native clipping/paint renderer; "
            "legacy Plotly/HTML rendering is disabled to prevent silent loss"
        )
