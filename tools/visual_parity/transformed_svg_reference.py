"""Transform original SVG paint roots; Chrome, not this module, paints them.

This infrastructure consumes reviewed source snapshots only. Its paper policies
declare source reference geometry, not candidate or product acceptance.
"""

import base64
import copy
import hashlib
import io
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from tools.visual_parity.source_svg_reference import SourceCapture

NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", NS)
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _values(values, count):
    if len(values) != count or any(
        isinstance(v, bool) or not math.isfinite(float(v)) for v in values
    ):
        raise ValueError("finite numeric coordinates required")
    return tuple(float(v) for v in values)


def multiply(left, right):
    a, b, c, d, e, f = left
    g, h, i, j, k, l = right
    return _values(
        (
            a * g + c * h,
            b * g + d * h,
            a * i + c * j,
            b * i + d * j,
            a * k + c * l + e,
            b * k + d * l + f,
        ),
        6,
    )


def point(matrix, value):
    a, b, c, d, e, f = matrix
    x, y = _values(value, 2)
    return a * x + c * y + e, b * x + d * y + f


def inverse(matrix):
    a, b, c, d, e, f = matrix
    determinant = a * d - b * c
    if determinant == 0:
        raise ValueError("singular source CTM")
    return _values(
        (
            d / determinant,
            -b / determinant,
            -c / determinant,
            a / determinant,
            (c * f - d * e) / determinant,
            (b * e - a * f) / determinant,
        ),
        6,
    )


def parse_transform(value):
    result = IDENTITY
    pattern = re.compile(r"([A-Za-z]+)\s*\(([^()]*)\)")
    cursor = 0
    for item in pattern.finditer(value or ""):
        if value[cursor : item.start()].strip(" ,\t\r\n"):
            raise ValueError("unsupported source transform syntax")
        args = tuple(float(v) for v in re.split(r"[\s,]+", item[2].strip()) if v)
        _values(args, len(args))
        name = item[1]
        if name == "matrix" and len(args) == 6:
            operation = args
        elif name == "translate" and len(args) in (1, 2):
            operation = (
                1.0,
                0.0,
                0.0,
                1.0,
                args[0],
                args[1] if len(args) == 2 else 0.0,
            )
        elif name == "scale" and len(args) in (1, 2):
            operation = (args[0], 0.0, 0.0, args[-1], 0.0, 0.0)
        elif name == "rotate" and len(args) in (1, 3):
            theta = math.radians(args[0])
            operation = (
                math.cos(theta),
                math.sin(theta),
                -math.sin(theta),
                math.cos(theta),
                0.0,
                0.0,
            )
            if len(args) == 3:
                x, y = args[1:]
                operation = multiply(
                    multiply((1.0, 0.0, 0.0, 1.0, x, y), operation),
                    (1.0, 0.0, 0.0, 1.0, -x, -y),
                )
        else:
            raise ValueError(f"unsupported source transform {name}")
        inverse(operation)
        result = multiply(result, operation)
        cursor = item.end()
    if (value or "")[cursor:].strip():
        raise ValueError("unsupported source transform syntax")
    return result


@dataclass(frozen=True)
class ReferenceState:
    name: str
    source_svg_sha256: str
    source_snapshot_sha256: str
    x_range: tuple[float, float]
    y_range: tuple[float, float]
    axes_box_css: tuple[float, float, float, float]
    figure_clip_css: tuple[float, float, float, float]
    canvas_css: tuple[int, int]
    paper_scale: tuple[float, float]
    paper_policy_id: str
    dpr: int

    def __post_init__(self):
        for name, count in (
            ("x_range", 2),
            ("y_range", 2),
            ("axes_box_css", 4),
            ("figure_clip_css", 4),
            ("paper_scale", 2),
        ):
            object.__setattr__(self, name, _values(getattr(self, name), count))
        if (
            self.x_range[0] >= self.x_range[1]
            or self.y_range[0] >= self.y_range[1]
            or min(*self.axes_box_css[2:], *self.figure_clip_css[2:], *self.paper_scale)
            <= 0
        ):
            raise ValueError("positive boxes/scales and ascending ranges required")
        if (
            len(self.canvas_css) != 2
            or any(type(v) is not int or v <= 0 for v in self.canvas_css)
            or type(self.dpr) is not int
            or self.dpr not in (1, 2)
        ):
            raise ValueError("integer canvas and DPR1/2 required")
        object.__setattr__(self, "canvas_css", tuple(self.canvas_css))
        if self.paper_policy_id not in (
            "raw-initial-v1",
            "integer-fixture-v1",
            "raw-figure-target-v1",
        ):
            raise ValueError("unknown paper policy; fractional resize is unresolved")
        for value in (self.source_svg_sha256, self.source_snapshot_sha256):
            if not re.fullmatch(r"[a-f0-9]{64}", value):
                raise ValueError("invalid source hash")


def data_matrix(state, source_height):
    left, top, width, height = state.axes_box_css
    x0, x1 = state.x_range
    y0, y1 = state.y_range
    sx, sy = width / (x1 - x0), height / (y1 - y0)
    return sx, 0.0, 0.0, sy, left - x0 * sx, top + (y1 - source_height) * sy


def paper_matrix(state):
    return state.paper_scale[0], 0.0, 0.0, state.paper_scale[1], 0.0, 0.0


def world_motion(motion, source_ctm, anchor, state, source_height):
    if motion == "paper":
        return paper_matrix(state)
    data = data_matrix(state, source_height)
    if motion == "data-geometry":
        return data
    if motion not in ("glyph", "data-text", "attached-text"):
        raise ValueError("unknown source motion")
    original = point(source_ctm, anchor)
    target = point(data, original)
    return 1.0, 0.0, 0.0, 1.0, target[0] - original[0], target[1] - original[1]


@dataclass(frozen=True)
class SourceFontBinding:
    requested_family: str
    requested_weight: int
    requested_style: str
    resolved_family: str
    resolved_weight: int
    resolved_style: str
    path: str
    sha256: str
    length: int
    routes: tuple[tuple[int, ...], ...]

    def __post_init__(self):
        object.__setattr__(self, "routes", tuple(tuple(r) for r in self.routes))


@dataclass(frozen=True)
class ReferenceRoute:
    route: tuple[int, ...]
    clone_route: tuple[int, ...]
    xml_tag: str
    motion: str
    source_ctm: tuple
    reference_ctm: tuple


@dataclass(frozen=True)
class ReferenceArtifact:
    svg_path: str
    html_path: str
    sidecar_path: str
    svg_sha256: str
    html_sha256: str
    sidecar_sha256: str
    routes: tuple[ReferenceRoute, ...]
    fonts: tuple[SourceFontBinding, ...]


def _plain(value):
    if is_dataclass(value):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(v) for v in value]
    return value


def _tag(element):
    return element.tag.removeprefix("{" + NS + "}")


def _canonical(element):
    return (
        _tag(element),
        tuple(sorted(element.attrib.items())),
        element.text if _tag(element) == "text" else (element.text or "").strip(),
        tuple(_canonical(c) for c in element),
    )


def _request(node):
    attrs = node.attrs
    try:
        family = attrs["font-family"].split(",")[0].strip().strip("\"'")
        weight = int(attrs["font-weight"])
        style = attrs["font-style"]
        if style not in ("normal", "italic") or not family:
            raise ValueError("unsupported font request")
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"source route {node.route}: unproven font request") from error
    return family, weight, style


def resolve_source_fonts(capture: SourceCapture):
    """Bind existing native-source files; never install fonts or copy browser CSS."""
    from starplot.svg.fonts import find_font, get_font_info

    requests = {}
    for node in capture.nodes:
        if node.kind == "text":
            requests.setdefault(_request(node), []).append(node)
    bindings = []
    for (family, weight, style), nodes in requests.items():
        font = find_font(family, weight, style == "italic")
        path = Path(font.reader.file.name).resolve()
        actual_family, actual_weight, italic = get_font_info(str(path))
        for node in nodes:
            missing = [
                c
                for c in node.properties["text"]
                if c != "\n" and ord(c) not in font.getBestCmap()
            ]
            if missing:
                raise ValueError(
                    f"source route {node.route}: missing source font glyphs {missing!r}"
                )
        data = path.read_bytes()
        bindings.append(
            SourceFontBinding(
                family,
                weight,
                style,
                actual_family,
                actual_weight,
                "italic" if italic else "normal",
                str(path),
                _sha(data),
                len(data),
                tuple(n.route for n in nodes),
            )
        )
    return tuple(bindings)


def _matrix(value):
    return "matrix(" + " ".join(repr(v) for v in value) + ")"


def _blocked(capture, route, reason):
    raise ValueError(f"BLOCKED source {capture.svg_sha256} route {route}: {reason}")


def _embedded_png(href):
    """Validate the native image independently of the candidate decoder."""
    from PIL import Image

    prefix = "data:image/png;base64,"
    if not isinstance(href, str) or not href.startswith(prefix):
        return False
    try:
        data = base64.b64decode(href[len(prefix) :], validate=True)
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            if image.is_animated or image.mode not in ("RGB", "RGBA"):
                return False
            image.verify()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        return False
    return True


def build_reference(
    capture: SourceCapture,
    state: ReferenceState,
    fonts: tuple[SourceFontBinding, ...],
    out: Path,
) -> ReferenceArtifact:
    """Clone admitted original roots, preserving tree/paint/outline authority."""
    width, height = capture.width, capture.height
    if state.paper_policy_id == "integer-fixture-v1" and (
        not float(width).is_integer() or not float(height).is_integer()
    ):
        raise ValueError("fractional paper resize policy remains unresolved")
    raw = Path(capture.svg_path).read_bytes()
    snapshot_bytes = (
        Path(capture.svg_path).parent / "source-capture.json"
    ).read_bytes()
    provenance = json.loads(
        (Path(capture.svg_path).parent / "source-provenance.json").read_text()
    )
    if (
        raw != capture.svg_bytes
        or _sha(raw) != capture.svg_sha256
        or state.source_svg_sha256 != capture.svg_sha256
        or _sha(snapshot_bytes) != state.source_snapshot_sha256
        or provenance["snapshot_sha256"] != state.source_snapshot_sha256
    ):
        raise ValueError("source SVG/snapshot hash mismatch")
    if (
        provenance["source"] != _plain(capture.source)
        or provenance["seed"] != capture.seed
    ):
        raise ValueError("source provenance mismatch")
    row = json.loads(snapshot_bytes)[capture.ordinal]
    for key in (
        "width",
        "height",
        "nodes",
        "receiver_ordinal",
        "receiver_names",
        "runtime_filename",
        "text_as_path",
        "placements",
    ):
        if row[key] != _plain(getattr(capture, key)):
            raise ValueError(f"source snapshot mismatch: {key}")
    if state.paper_policy_id == "raw-initial-v1":
        if state.paper_scale != (1.0, 1.0) or state.figure_clip_css != (
            0.0,
            0.0,
            width,
            height,
        ):
            raise ValueError(
                "raw initial paper policy requires unit paint and raw figure clip"
            )
        if state.name in ("initial", "reset") and any(
            not math.isclose(a, b, abs_tol=1e-10, rel_tol=0)
            for a, b in zip(data_matrix(state, height), IDENTITY, strict=True)
        ):
            raise ValueError("initial source D must be identity")
    elif state.paper_policy_id == "raw-figure-target-v1":
        x, y, target_width, target_height = state.figure_clip_css
        if (x, y) != (0.0, 0.0):
            raise ValueError("raw figure target policy requires zero clip origin")
        if (target_width, target_height) == (math.ceil(width), math.ceil(height)):
            raise ValueError(
                "raw figure target policy excludes public no-op; retain raw-initial-v1"
            )
        if state.paper_scale != (target_width / width, target_height / height):
            raise ValueError("raw figure target paper scale must use raw source extent")
    elif state.paper_scale != (
        state.figure_clip_css[2] / width,
        state.figure_clip_css[3] / height,
    ):
        raise ValueError("integer fixture paper/figure clip policy mismatch")
    if state.canvas_css[0] < math.ceil(
        max(width, state.figure_clip_css[0] + state.figure_clip_css[2])
    ) or state.canvas_css[1] < math.ceil(
        max(height, state.figure_clip_css[1] + state.figure_clip_css[3])
    ):
        raise ValueError(
            "common canvas must retain raw source and declared figure clipping"
        )
    tree = ET.fromstring(raw)
    if float(tree.get("width")) != width or float(tree.get("height")) != height:
        raise ValueError("source viewport dimensions mismatch")
    source_elements = {}

    def inventory(element, route=()):
        source_elements[route] = element
        for i, child in enumerate(element):
            inventory(child, (*route, i))

    inventory(tree)
    nodes = {n.route: n for n in capture.nodes}
    ids = {}
    for route, element in source_elements.items():
        if element.get("id") is not None:
            ids.setdefault(element.get("id"), []).append(element)
    admitted_opaque = {
        n.route for n in capture.nodes if n.kind == "text" or n.source_call is not None
    }
    outline_roots = {
        n.route for n in capture.nodes if n.kind == "text" and capture.text_as_path
    }
    font_bindings = tuple(fonts)
    expected_fonts = resolve_source_fonts(capture)
    if sorted((_plain(f) for f in font_bindings), key=lambda f: f["routes"]) != sorted(
        (_plain(f) for f in expected_fonts), key=lambda f: f["routes"]
    ):
        raise ValueError("source font binding mismatch")
    for font in font_bindings:
        data = Path(font.path).read_bytes()
        if _sha(data) != font.sha256 or len(data) != font.length:
            raise ValueError("source font bytes/hash mismatch")
    from starplot.svg.elements import Text

    for node in capture.nodes:
        element = source_elements.get(node.route)
        if (
            element is None
            or _tag(element)
            != ("g" if node.kind == "text" and capture.text_as_path else node.kind)
            or element.get("id") != node.source_id
        ):
            _blocked(capture, node.route, "typed/XML root disagreement")
        if node.kind == "text":
            if capture.text_as_path:
                supported = {
                    "font-family",
                    "font-weight",
                    "font-style",
                    "font-size",
                    "text-anchor",
                    "fill",
                    "fill-opacity",
                    "transform",
                    "stroke",
                    "stroke-width",
                    "stroke-opacity",
                    "paint-order",
                }
                if set(node.attrs) - supported or (
                    "fill-opacity" in node.attrs and not node.attrs["fill-opacity"]
                ):
                    _blocked(
                        capture,
                        node.route,
                        "typed Text paint attrs omitted by stock outline serialization",
                    )
            expected = ET.fromstring(
                Text(
                    id=node.source_id,
                    attrs=_plain(node.attrs),
                    **_plain(node.properties),
                ).render(text_as_path=capture.text_as_path)
            )
            if _canonical(expected) != _canonical(element):
                _blocked(
                    capture,
                    node.route,
                    "source text/font outline disagreement; refresh capture under font binding",
                )
    allowed = {
        "svg",
        "g",
        "defs",
        "clipPath",
        "rect",
        "circle",
        "ellipse",
        "line",
        "polyline",
        "polygon",
        "image",
        "text",
        "linearGradient",
        "radialGradient",
        "stop",
    }
    for route, element in source_elements.items():
        opaque = any(route[:i] in admitted_opaque for i in range(1, len(route) + 1))
        if _tag(element) not in allowed and not (_tag(element) == "path" and opaque):
            _blocked(capture, route, "unsupported source element " + _tag(element))
        if _tag(element) == "image":
            node = nodes.get(route)
            if (
                node is None
                or node.kind != "image"
                or node.in_defs
                or opaque
                or len(element)
                or set(element.attrib)
                - {
                    "id",
                    "x",
                    "y",
                    "width",
                    "height",
                    "opacity",
                    "href",
                    "preserveAspectRatio",
                    "transform",
                    "clip-path",
                }
                or element.get("preserveAspectRatio") != "none"
                or element.get("href") != node.attrs.get("href")
                or not _embedded_png(element.get("href"))
            ):
                _blocked(capture, route, "unsupported image resource or geometry")
        elif any(
            k in element.attrib
            for k in (
                "mask",
                "filter",
                "style",
                "href",
                "{http://www.w3.org/1999/xlink}href",
            )
        ):
            _blocked(capture, route, "unsupported source mask/filter/style/resource")
        if not any(route[:i] in outline_roots for i in range(1, len(route))):
            try:
                parse_transform(element.get("transform", ""))
            except ValueError as error:
                _blocked(capture, route, str(error))
        if "clip-path" in element.attrib and route not in nodes:
            _blocked(capture, route, "clip inside opaque generated subtree")
        for key in ("fill", "stroke"):
            value = element.get(key, "")
            if "url(" in value:
                match = re.fullmatch(r"url\(#([^()]+)\)", value)
                target = ids.get(match[1], []) if match else []
                if len(target) != 1 or _tag(target[0]) not in (
                    "linearGradient",
                    "radialGradient",
                ):
                    _blocked(capture, route, "ambiguous/unsupported source paint def")
    root = ET.Element(
        "{" + NS + "}svg",
        {
            "width": str(state.canvas_css[0]),
            "height": str(state.canvas_css[1]),
            "viewBox": f"0 0 {state.canvas_css[0]} {state.canvas_css[1]}",
        },
    )
    definitions = ET.SubElement(root, "{" + NS + "}defs")
    used_ids = set(ids)

    def unique(prefix):
        name = prefix
        while name in used_ids:
            name += "_"
        used_ids.add(name)
        return name

    figure_id = unique("reference-figure-clip")
    figure_clip = ET.SubElement(
        definitions,
        "{" + NS + "}clipPath",
        {"id": figure_id, "clipPathUnits": "userSpaceOnUse"},
    )
    x, y, w, h = state.figure_clip_css
    ET.SubElement(
        figure_clip,
        "{" + NS + "}rect",
        dict(zip(("x", "y", "width", "height"), map(repr, (x, y, w, h)), strict=True)),
    )
    frame = ET.SubElement(root, "{" + NS + "}g")
    frame.append(tree)
    routes = []
    data = data_matrix(state, height)

    def attach_clip(
        element, source_ctm, reference_ctm, clip_children, clip_transform, label
    ):
        identity = unique("reference-source-clip-" + str(len(definitions)))
        clip = ET.SubElement(
            definitions,
            "{" + NS + "}clipPath",
            {"id": identity, "clipPathUnits": "userSpaceOnUse"},
        )
        compensation = multiply(
            multiply(multiply(inverse(reference_ctm), data), source_ctm), clip_transform
        )
        # clipPath's transform participates in its user coordinate system.
        # A newly inserted <g> here is not an admitted clipping primitive in
        # Chrome and would silently erase all clipped source paint.
        clip.set("transform", _matrix(compensation))
        clip.extend(copy.deepcopy(clip_children))
        element.set("clip-path", f"url(#{identity})")
        return label

    def visit(
        element,
        route,
        parent_source,
        parent_reference,
        in_defs=False,
        clipped=False,
        opaque=False,
        paint=None,
    ):
        tag = _tag(element)
        original_attrs = dict(element.attrib)
        paint = dict(paint or {})
        paint.update(
            {
                key: value
                for key, value in original_attrs.items()
                if key
                in (
                    "stroke",
                    "stroke-width",
                    "stroke-dasharray",
                    "stroke-dashoffset",
                    "vector-effect",
                )
            }
        )
        local = parse_transform(element.get("transform", ""))
        viewport = None
        if tag == "svg":
            x, y = float(element.get("x", 0)), float(element.get("y", 0))
            w, h = float(element.get("width")), float(element.get("height"))
            if (
                element.get("viewBox")
                != f"0 0 {element.get('width')} {element.get('height')}"
                or element.get("preserveAspectRatio") is not None
                or element.get("overflow") not in (None, "hidden")
            ):
                _blocked(capture, route, "unsupported source viewport semantics")
            local = multiply(local, (1.0, 0.0, 0.0, 1.0, x, y))
            if route:
                viewport = ET.Element(
                    "{" + NS + "}rect",
                    {"x": "0", "y": "0", "width": repr(w), "height": repr(h)},
                )
                element.tag = "{" + NS + "}g"
                for attr in (
                    "x",
                    "y",
                    "width",
                    "height",
                    "viewBox",
                    "preserveAspectRatio",
                    "overflow",
                ):
                    element.attrib.pop(attr, None)
                element.set("transform", _matrix(local))
            else:
                # Native viewport clipping, not a second antialiased shape clip.
                # Equal viewport/viewBox extents preserve unit scale, including
                # fractional raw dimensions and explicit target clipping.
                fx, fy, fw, fh = state.figure_clip_css
                element.set("x", repr(fx))
                element.set("y", repr(fy))
                element.set("width", repr(fw))
                element.set("height", repr(fh))
                element.set("viewBox", f"{fx} {fy} {fw} {fh}")
        original = multiply(parent_source, local)
        current = multiply(parent_reference, local)
        node = nodes.get(route)
        in_defs = in_defs or tag in (
            "defs",
            "clipPath",
            "linearGradient",
            "radialGradient",
            "stop",
        )
        is_clipped = clipped or "clip-path" in original_attrs or viewport is not None
        motion = "container"
        if node is not None and not in_defs and not opaque:
            anchor = None
            if node.source_call is not None:
                call = node.source_call
                if (
                    call["method"] not in ("marker", "_emit_marker_batch")
                    or len(call["anchor"]) != 2
                    or not math.isfinite(call["size"])
                    or call["size"] <= 0
                ):
                    _blocked(capture, route, "incompatible source glyph origin")
                motion, anchor = "glyph", _values(call["anchor"], 2)
            elif node.kind == "text":
                anchor = node.properties["data_anchor"] if not is_clipped else None
                motion = (
                    "attached-text"
                    if anchor is not None
                    else "data-text"
                    if is_clipped
                    else "paper"
                )
                anchor = (
                    anchor
                    if anchor is not None
                    else (node.properties["x"], node.properties["y"])
                )
            elif tag == "image":
                # Canvas.image embeds the entire projected pixel plane, not
                # a screen-sized glyph positioned by a single data anchor.
                motion = "data-geometry"
            elif tag in ("rect", "circle", "ellipse", "line", "polyline", "polygon"):
                motion = "data-geometry" if is_clipped else "paper"
            if motion != "container":
                anchor_frame = original
                if node.kind == "text":
                    anchor_frame = multiply(
                        parent_source, parse_transform(node.attrs.get("transform", ""))
                    )
                desired = multiply(
                    world_motion(motion, anchor_frame, anchor, state, height), original
                )
                if state.paper_policy_id == "raw-initial-v1" and state.name in (
                    "initial",
                    "reset",
                ):
                    # Calibration is a literal paint no-op. Re-expressing a
                    # native rotate() as an equivalent floating matrix can
                    # change Chrome's subpixel rasterization at DPR2.
                    desired = original
                else:
                    element.set(
                        "transform",
                        _matrix(multiply(inverse(parent_reference), desired)),
                    )
                current = desired
                if (
                    motion == "data-geometry"
                    and paint.get("stroke", "none") != "none"
                    and float(paint.get("stroke-width", 1)) > 0
                ):
                    a, b, c, d, _, _ = original
                    scale = math.hypot(a, b)
                    if not math.isclose(
                        a * c + b * d, 0, abs_tol=1e-10
                    ) or not math.isclose(
                        scale, math.hypot(c, d), rel_tol=1e-10, abs_tol=1e-10
                    ):
                        _blocked(
                            capture,
                            route,
                            f"non-similarity source matrix {original} with stroke {paint}; physical stroke preservation requires separately reviewed outlining",
                        )
                    if not all(
                        math.isclose(v, w, abs_tol=1e-10)
                        for v, w in zip(data[:4], IDENTITY[:4], strict=True)
                    ):
                        physical_scale = (
                            1
                            if paint.get("vector-effect") == "non-scaling-stroke"
                            else scale
                        )
                        element.set(
                            "stroke-width",
                            repr(float(paint.get("stroke-width", 1)) * physical_scale),
                        )
                        for key in ("stroke-dasharray", "stroke-dashoffset"):
                            if key in paint and paint[key] != "none":
                                try:
                                    values = [
                                        float(value)
                                        for value in re.split(
                                            r"[ ,]+", paint[key].strip()
                                        )
                                    ]
                                except ValueError:
                                    _blocked(
                                        capture,
                                        route,
                                        "unsupported source stroke units",
                                    )
                                element.set(
                                    key,
                                    " ".join(
                                        repr(value * physical_scale) for value in values
                                    ),
                                )
                        element.set("vector-effect", "non-scaling-stroke")
        clip_value = original_attrs.get("clip-path")
        if clip_value:
            match = re.fullmatch(r"url\(#([^()]+)\)", clip_value)
            clips = ids.get(match[1], []) if match else []
            if (
                len(clips) != 1
                or _tag(clips[0]) != "clipPath"
                or clips[0].get("clipPathUnits", "userSpaceOnUse") != "userSpaceOnUse"
            ):
                _blocked(capture, route, "ambiguous/unsupported source clip")
            definition = clips[0]
            if any(
                _tag(child)
                not in ("rect", "circle", "ellipse", "line", "polyline", "polygon", "g")
                for child in definition
            ):
                _blocked(capture, route, "unsupported clip geometry")
            attach_clip(
                element,
                original,
                current,
                list(definition),
                parse_transform(definition.get("transform", "")),
                "source",
            )
        if viewport is not None:
            if clip_value:
                _blocked(
                    capture,
                    route,
                    "combined explicit clip and nested viewport needs separate source owner",
                )
            attach_clip(element, original, current, [viewport], IDENTITY, "viewport")
        if node is not None:
            routes.append(
                ReferenceRoute(route, (1, 0, *route), tag, motion, original, current)
            )
        if node is not None and node.kind == "text" and capture.text_as_path:
            return  # Verified opaque original outline/stroke/fill subtree.
        opaque = opaque or (
            node is not None and (node.kind == "text" or node.source_call is not None)
        )
        for i, child in enumerate(element):
            visit(
                child,
                (*route, i),
                original,
                current,
                in_defs,
                is_clipped,
                opaque,
                paint,
            )

    visit(tree, (), IDENTITY, IDENTITY)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    rules = []
    for i, font in enumerate(font_bindings):
        suffix = Path(font.path).suffix
        filename = f"source-font-{i}{suffix}"
        (out / filename).write_bytes(Path(font.path).read_bytes())
        rules.append(
            f"@font-face{{font-family:{json.dumps(font.requested_family)};font-weight:{font.requested_weight};font-style:{font.requested_style};src:url({json.dumps(filename)})}}"
        )
    css = (
        "html,body{margin:0;padding:0;background:transparent}svg{display:block;font-synthesis:none}"
        + "".join(rules)
    )
    svg = ET.tostring(root, encoding="utf-8")
    wrapper = (
        "<!doctype html><meta charset=utf-8><style>" + css + "</style>" + svg.decode()
    ).encode()
    svg_path, html_path, sidecar_path = (
        out / "reference.svg",
        out / "reference.html",
        out / "reference.json",
    )
    svg_path.write_bytes(svg)
    html_path.write_bytes(wrapper)
    sidecar = {
        "source_svg_sha256": capture.svg_sha256,
        "source_snapshot_sha256": state.source_snapshot_sha256,
        "state": _plain(state),
        "routes": _plain(routes),
        "fonts": _plain(font_bindings),
        "font_policy": "resolved-source-file-v1",
        "svg_sha256": _sha(svg),
        "html_sha256": _sha(wrapper),
        "transparent_padding_css": [
            state.canvas_css[0] - state.figure_clip_css[2],
            state.canvas_css[1] - state.figure_clip_css[3],
        ],
    }
    payload = json.dumps(sidecar, indent=2).encode()
    sidecar_path.write_bytes(payload)
    return ReferenceArtifact(
        str(svg_path),
        str(html_path),
        str(sidecar_path),
        _sha(svg),
        _sha(wrapper),
        _sha(payload),
        tuple(routes),
        font_bindings,
    )
