"""Bounded-memory native reference for the plain Mollweide star catalog.

This deliberately admits only the source figure/axes/clip/background/circle
batch/paper-border structure. It does not inspect candidate data or pixels.
The captured SVG and every typed source marker anchor are authenticated once;
subsequent states transform the original SVG circles in streaming order.
"""

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

from tools.visual_parity.transformed_svg_reference import (
    IDENTITY,
    ReferenceState,
    data_matrix,
    inverse,
    multiply,
    paper_matrix,
    parse_transform,
)

_NS = "http://www.w3.org/2000/svg"
_CIRCLE = re.compile(
    rb'\s*<circle cx="([^"<>]+)" cy="([^"<>]+)" r="([^"<>]+)" '
    rb'fill="([^"<>]+)"(?: fill-opacity="([^"<>]+)")? />\s*'
)
_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}|none")
_STATIC_ROUTES = (
    (),
    (0,),
    (1,),
    (1, 0),
    (1, 0, 0),
    (1, 0, 0, 0),
    (1, 1),
    (1, 1, 0),
    (1, 1, 1),
    (2,),
    (2, 0),
)


def _hash(path):
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _require(ok, reason):
    if not ok:
        raise ValueError(f"BLOCKED dense source reference: {reason}")


def _numbers(values):
    result = tuple(float(v) for v in values)
    _require(all(math.isfinite(v) for v in result), "nonfinite geometry")
    return result


def _tag(element):
    return element.tag.removeprefix("{" + _NS + "}")


def _matrix(value):
    return "matrix(" + " ".join(map(repr, value)) + ")"


def _xml(tag, attrs, *, empty=False):
    return (
        "<"
        + tag
        + "".join(f" {k}={quoteattr(str(v))}" for k, v in attrs.items())
        + (" />\n" if empty else ">\n")
    ).encode()


class _Snapshot:
    """Decoder for the one-output, source-capture writer's JSON node stream."""

    def __init__(self, path):
        self.path = Path(path)

    def __enter__(self):
        self.file = self.path.open(encoding="utf-8")
        self.buffer = self.file.read(1 << 20)
        marker = '"nodes": ['
        pos = self.buffer.find(marker)
        _require(pos > 0, "missing bounded snapshot header")
        self.header = json.loads(self.buffer[:pos] + '"nodes": []}]')[0]
        self.pos = pos + len(marker)
        self.decoder = json.JSONDecoder()
        self.count = 0
        return self

    def __exit__(self, *args):
        self.file.close()

    def node(self):
        if len(self.buffer) - self.pos < 65536:
            self.buffer = self.buffer[self.pos :] + self.file.read(1 << 20)
            self.pos = 0
        if self.count:
            _require(
                self.buffer[self.pos : self.pos + 2] == ", ",
                "malformed snapshot node separator",
            )
            self.pos += 2
        node, self.pos = self.decoder.raw_decode(self.buffer, self.pos)
        _require(node["preorder"] == self.count, "snapshot preorder changed")
        self.count += 1
        return node

    def finish(self):
        suffix = self.buffer[self.pos :] + self.file.read(65536)
        _require(
            suffix == '], "text_as_path": true}]' and not self.file.read(1),
            "unexpected snapshot suffix",
        )


@dataclass(frozen=True)
class DenseCatalogSource:
    svg_path: Path
    snapshot_path: Path
    svg_sha256: str
    snapshot_sha256: str
    width: float
    height: float
    axes_box: tuple
    rows: int
    header: bytes
    footer: bytes
    snapshot_stat: tuple
    source_input_sha256: str
    candidate_input_sha256: str
    generation_sha256: str


@dataclass(frozen=True)
class DenseReferenceArtifact:
    svg_path: str
    html_path: str
    sidecar_path: str
    svg_sha256: str
    html_sha256: str
    sidecar_sha256: str
    rows: int


def _descriptor(header, footer):
    """Parse the small non-catalog tree and enforce a strict, known topology."""
    tree = ET.fromstring(header + footer)
    expected_tags = (
        "svg",
        "rect",
        "svg",
        "defs",
        "clipPath",
        "polygon",
        "g",
        "polygon",
        "g",
        "g",
        "polyline",
    )
    nodes = []

    def visit(el, route=()):
        nodes.append((route, el))
        for i, child in enumerate(el):
            visit(child, (*route, i))

    visit(tree)
    _require(
        tuple(route for route, _ in nodes) == _STATIC_ROUTES
        and tuple(_tag(el) for _, el in nodes) == expected_tags,
        "unexpected SVG topology",
    )
    fig, _rect, axes, _defs, clip, cpoly, group, bg, stars, border, _line = [
        el for _, el in nodes
    ]
    _require(
        fig.get("id") == "figure"
        and axes.get("id") == group.get("id") == "axes"
        and clip.get("id") == "axes-clip-path"
        and cpoly.get("id") == bg.get("id") == "axes-background"
        and stars.get("id") == "stars"
        and group.get("clip-path") == "url(#axes-clip-path)"
        and cpoly.attrib == bg.attrib,
        "unexpected IDs or source clip/background mismatch",
    )
    paint = {
        "fill",
        "stroke",
        "stroke-width",
        "stroke-opacity",
        "stroke-linecap",
        "fill-opacity",
    }
    expected = (
        {"id", "height", "width", "viewBox"},
        {"x", "y", "height", "width"} | paint,
        {"id", "x", "y", "height", "width", "viewBox"},
        set(),
        {"id"},
        {"id", "points"} | paint,
        {"id", "clip-path"},
        {"id", "points"} | paint,
        {"id"} | paint,
        {"transform"},
        {"points"} | paint,
    )
    for (_, el), keys in zip(nodes, expected, strict=True):
        _require(not (set(el.attrib) - keys), "unsupported static SVG attributes")
        for key in ("stroke", "fill"):
            if key in el.attrib:
                _require(_COLOR.fullmatch(el.get(key)), "unsupported source paint")
    w, h = _numbers((fig.get("width"), fig.get("height")))
    ax, ay, aw, ah = _numbers(axes.get(key) for key in ("x", "y", "width", "height"))
    _require(
        min(w, h, aw, ah) > 0
        and fig.get("viewBox") == f"0 0 {fig.get('width')} {fig.get('height')}"
        and axes.get("viewBox") == f"0 0 {axes.get('width')} {axes.get('height')}"
        and parse_transform(border.get("transform")) == (1, 0, 0, 1, ax, ay),
        "unsupported source viewports",
    )
    _require(
        float(bg.get("stroke-width", 0)) == 0,
        "stroked data background requires general reference",
    )
    return nodes, (w, h), (ax, ay, aw, ah)


def _circle(line):
    match = _CIRCLE.fullmatch(line)
    _require(match is not None, "unexpected catalog row serialization")
    x, y, r = _numbers(match.group(i) for i in (1, 2, 3))
    color = match.group(4).decode("ascii")
    opacity = match.group(5)
    _require(
        r > 0
        and _COLOR.fullmatch(color)
        and (opacity is None or 0 <= float(opacity) <= 1),
        "unsupported source circle paint/size",
    )
    return match, x, y, r, color, opacity


def _static_node(node, route, element):
    _require(
        tuple(node["route"]) == route
        and node["kind"] == _tag(element)
        and node["source_id"] == element.get("id")
        and node["source_call"] is None,
        "static typed/XML root disagreement",
    )
    props = node["properties"]
    for key, value in props.items():
        if key == "xmlns" or value is None:
            continue
        if key == "points":
            actual = [
                tuple(_numbers(p.split(","))) for p in element.get("points").split()
            ]
            _require(
                actual == [tuple(p) for p in value], "static source points mismatch"
            )
        else:
            _require(
                float(element.get(key)) == value, "static source geometry mismatch"
            )
    for key, value in node["attrs"].items():
        actual = element.get(key)
        _require(
            (
                float(actual) == value
                if isinstance(value, (int, float))
                else actual == value
            ),
            "static source paint mismatch",
        )


def authenticate_dense_catalog(
    source_dir, *, expected_rows=None, root=None, marker_observer=None
):
    """Verify original one-output capture, retaining only small static data.

    ``root`` optionally rechecks original and interactive script hashes.
    No candidate scene, layer, screenshot, or coordinate data is read.
    An optional marker observer receives ``(node, row_index)`` after each
    row matches the SVG. Its output is valid only if authentication returns.
    """
    source_dir = Path(source_dir)
    svg = source_dir / "source-0000.svg"
    snapshot = source_dir / "source-capture.json"
    provenance = json.loads((source_dir / "source-provenance.json").read_text())
    generation_path = source_dir.parent / "generation.json"
    generation = json.loads(generation_path.read_text())
    (binding,) = generation["bindings"]
    observed = generation["actual_read_provenance"]
    source_input = _hash(source_dir / "source-input-data.json")
    candidate_input = _hash(source_dir.parent / "candidate/candidate-input-data.json")
    _require(
        generation["source"] == provenance["source"]
        and generation["generator_random_seed"] == provenance["seed"]
        and observed["status"] == "OBSERVED_READER_INPUTS_V1:PASS"
        and observed["comparison"]["status"] == "PASS"
        and observed["source_manifest_sha256"] == source_input
        and observed["candidate_manifest_sha256"] == candidate_input,
        "source/candidate input provenance mismatch",
    )
    snapshot_hash = _hash(snapshot)
    _require(
        snapshot_hash
        == provenance["snapshot_sha256"]
        == binding["source_snapshot_sha256"],
        "source snapshot hash mismatch",
    )
    if root is not None:
        for key in ("original", "interactive"):
            _require(
                _hash(Path(root) / provenance["source"][key])
                == provenance["source"][key + "_sha256"],
                "source script hash mismatch",
            )
    digest = hashlib.sha256()
    count = 0
    with svg.open("rb") as file, _Snapshot(snapshot) as typed:
        header = bytearray()
        for line in file:
            if line.lstrip().startswith(b"<circle "):
                break
            header.extend(line)
            _require(len(header) < 1 << 20, "unbounded source SVG header")
        else:
            raise ValueError("BLOCKED dense source reference: missing circle batch")
        digest.update(header)
        static_nodes = [typed.node() for _ in range(9)]
        while line.lstrip().startswith(b"<circle "):
            digest.update(line)
            _, x, y, radius, color, opacity = _circle(line)
            node = typed.node()
            call = node["source_call"] or {}
            _require(
                node["route"] == [1, 1, 1, count]
                and node["kind"] == "circle"
                and node["source_id"] is None
                and node["row_ordinal"] == count
                and node["properties"] == {"cx": x, "cy": y, "r": radius}
                and node["effective_clips"] == [[[1, 1], "url(#axes-clip-path)"]]
                and not node["in_defs"]
                and call.get("method") == "_emit_marker_batch"
                and call.get("symbol") == "circle"
                and call.get("anchor") == [x, y]
                and math.isclose(
                    call.get("size", math.inf), 2 * radius, abs_tol=1e-10, rel_tol=0
                ),
                "typed source marker/anchor mismatch",
            )
            attrs = {"fill": color}
            if opacity is not None:
                attrs["fill-opacity"] = float(opacity)
            _require(node["attrs"] == attrs, "typed source marker paint mismatch")
            if marker_observer is not None:
                marker_observer(node, count)
            count += 1
            line = file.readline()
        footer = line + file.read(1 << 20)
        _require(not file.read(1), "unbounded source SVG footer")
        digest.update(footer)
        static_nodes.extend([typed.node(), typed.node()])
        typed.finish()
        nodes, (width, height), axes_box = _descriptor(bytes(header), footer)
        for (route, el), node in zip(nodes, static_nodes, strict=True):
            _static_node(node, route, el)
        svg_hash = digest.hexdigest()
        _require(
            typed.header["svg_sha256"] == svg_hash == binding["source_svg_sha256"]
            and typed.header["width"] == width
            and typed.header["height"] == height
            and typed.header["ordinal"] == 0
            and typed.header["svg_path"] == svg.name,
            "source SVG hash/viewport mismatch",
        )
    _require(
        count > 0 and (expected_rows is None or count == expected_rows),
        "source catalog row count mismatch",
    )
    stat = snapshot.stat()
    return DenseCatalogSource(
        svg,
        snapshot,
        svg_hash,
        snapshot_hash,
        width,
        height,
        axes_box,
        count,
        bytes(header),
        footer,
        (stat.st_size, stat.st_mtime_ns),
        source_input,
        candidate_input,
        _hash(generation_path),
    )


def _validate_state(source, state):
    _require(
        isinstance(state, ReferenceState)
        and state.source_svg_sha256 == source.svg_sha256
        and state.source_snapshot_sha256 == source.snapshot_sha256,
        "source/state hash mismatch",
    )
    width, height = source.width, source.height
    x, y, w, h = state.figure_clip_css
    if state.paper_policy_id == "raw-initial-v1":
        _require(
            state.paper_scale == (1, 1) and (x, y, w, h) == (0, 0, width, height),
            "invalid raw figure policy",
        )
        if state.name in ("initial", "reset"):
            _require(
                all(
                    math.isclose(a, b, abs_tol=1e-10, rel_tol=0)
                    for a, b in zip(data_matrix(state, height), IDENTITY, strict=True)
                ),
                "initial source D must be identity",
            )
    elif state.paper_policy_id == "raw-figure-target-v1":
        _require(
            (x, y) == (0, 0)
            and (w, h) != (math.ceil(width), math.ceil(height))
            and state.paper_scale == (w / width, h / height),
            "invalid raw figure target policy",
        )
    else:
        _require(
            width.is_integer()
            and height.is_integer()
            and state.paper_scale == (w / width, h / height),
            "invalid integer fixture policy",
        )
    _require(
        state.canvas_css[0] >= math.ceil(max(width, x + w))
        and state.canvas_css[1] >= math.ceil(max(height, y + h)),
        "common canvas clips source",
    )


def build_dense_catalog_reference(source, state, out):
    """Write native SVG and HTML reference without loading a catalog DOM."""
    _validate_state(source, state)
    stat = source.snapshot_path.stat()
    _require(
        (stat.st_size, stat.st_mtime_ns) == source.snapshot_stat,
        "source snapshot changed since authentication",
    )
    nodes, _, (ax, ay, aw, ah) = _descriptor(source.header, source.footer)
    fig, rect, axes, _, _, polygon, group, bg, stars, border, line = [
        el for _, el in nodes
    ]
    data = data_matrix(state, source.height)
    paper = paper_matrix(state)
    t = (1, 0, 0, 1, ax, ay)
    local_data = multiply(multiply(inverse(t), data), t)
    local_paper = multiply(multiply(inverse(t), paper), t)
    noop = state.paper_policy_id == "raw-initial-v1" and state.name in (
        "initial",
        "reset",
    )
    x, y, w, h = state.figure_clip_css
    cw, ch = state.canvas_css
    prefix = _xml(
        "svg", {"xmlns": _NS, "width": cw, "height": ch, "viewBox": f"0 0 {cw} {ch}"}
    )
    prefix += b"<defs>\n"
    for name, attrs in (
        ("reference-source-clip-1", dict(polygon.attrib)),
        ("reference-viewport-clip", {"x": 0, "y": 0, "width": aw, "height": ah}),
    ):
        prefix += _xml(
            "clipPath",
            {
                "id": name,
                "clipPathUnits": "userSpaceOnUse",
                "transform": _matrix(local_data),
            },
        )
        prefix += (
            _xml("polygon" if "points" in attrs else "rect", attrs, empty=True)
            + b"</clipPath>\n"
        )
    prefix += b"</defs>\n"
    prefix += _xml(
        "svg",
        {
            **fig.attrib,
            "x": x,
            "y": y,
            "width": w,
            "height": h,
            "viewBox": f"{x} {y} {w} {h}",
        },
    )
    prefix += _xml(
        "rect",
        {**rect.attrib, **({} if noop else {"transform": _matrix(paper)})},
        empty=True,
    )
    prefix += _xml(
        "g",
        {
            "id": axes.get("id"),
            "transform": _matrix(t),
            "clip-path": "url(#reference-viewport-clip)",
        },
    )
    prefix += _xml("g", {**group.attrib, "clip-path": "url(#reference-source-clip-1)"})
    prefix += _xml(
        "polygon",
        {**bg.attrib, **({} if noop else {"transform": _matrix(local_data)})},
        empty=True,
    )
    prefix += _xml("g", stars.attrib)
    suffix = b"</g>\n</g>\n</g>\n" + _xml("g", border.attrib)
    suffix += _xml(
        "polyline",
        {**line.attrib, **({} if noop else {"transform": _matrix(local_paper)})},
        empty=True,
    )
    suffix += b"</g>\n</svg>\n</svg>\n"
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    svg_path, html_path, sidecar = (
        out / name for name in ("reference.svg", "reference.html", "reference.json")
    )
    digest, count = hashlib.sha256(), 0
    with (
        source.svg_path.open("rb") as original,
        svg_path.open("wb") as svg,
        html_path.open("wb") as html,
    ):

        def write(value):
            svg.write(value)
            html.write(value)

        html.write(
            b"<!doctype html><meta charset=utf-8><style>html,body{margin:0;padding:0;background:transparent}svg{display:block;font-synthesis:none}</style>"
        )
        write(prefix)
        header = original.read(len(source.header))
        _require(header == source.header, "source header changed")
        digest.update(header)
        for _ in range(source.rows):
            raw = original.readline()
            digest.update(raw)
            match, cx, cy, _, _, _ = _circle(raw)
            if noop:
                write(raw)
            else:
                # Glyph motion changes the native center, not its radius or
                # stroke. This is algebraically world_motion('glyph', ...).
                nx = local_data[0] * cx + local_data[4]
                ny = local_data[3] * cy + local_data[5]
                write(
                    raw[: match.start(1)]
                    + repr(nx).encode()
                    + raw[match.end(1) : match.start(2)]
                    + repr(ny).encode()
                    + raw[match.end(2) :]
                )
            count += 1
        footer = original.read(len(source.footer) + 1)
        _require(footer == source.footer, "source footer changed")
        digest.update(footer)
        _require(
            digest.hexdigest() == source.svg_sha256,
            "source SVG changed since authentication",
        )
        write(suffix)
    svg_hash, html_hash = _hash(svg_path), _hash(html_path)
    receipt = {
        "source_svg_sha256": source.svg_sha256,
        "source_snapshot_sha256": source.snapshot_sha256,
        "state": asdict(state),
        "rows": count,
        "svg_sha256": svg_hash,
        "html_sha256": html_hash,
        "policy": "dense-source-circle-stream-v1",
        "source_input_sha256": source.source_input_sha256,
        "candidate_input_sha256": source.candidate_input_sha256,
        "generation_sha256": source.generation_sha256,
        "data_matrix": data,
        "paper_matrix": paper,
        "glyph_center_matrix": local_data,
        "fonts": [],
        "transparent_padding_css": [cw - w, ch - h],
    }
    sidecar.write_text(json.dumps(receipt, indent=2))
    return DenseReferenceArtifact(
        str(svg_path),
        str(html_path),
        str(sidecar),
        svg_hash,
        html_hash,
        _hash(sidecar),
        count,
    )
