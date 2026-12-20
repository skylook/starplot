import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from tools.visual_parity.dense_catalog_reference import (
    authenticate_dense_catalog,
    build_dense_catalog_reference,
)
from tools.visual_parity.source_svg_reference import (
    ExampleCase,
    SourceCapture,
    SourceNode,
)
from tools.visual_parity.transformed_svg_reference import (
    ReferenceState,
    build_reference,
    parse_transform,
    point,
)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _capture(tmp_path):
    native = tmp_path / "native"
    native.mkdir()
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    raw = b"""<svg xmlns="http://www.w3.org/2000/svg" id="figure" width="100" height="60" viewBox="0 0 100 60">
  <rect x="0" y="0" width="100" height="60" fill="none" />
  <svg id="axes" xmlns="http://www.w3.org/2000/svg" x="2" y="3" width="96" height="54" viewBox="0 0 96 54">
    <defs>
      <clipPath id="axes-clip-path">
        <polygon id="axes-background" points="0,0 96,0 96,54 0,54 0,0" fill="#222" stroke-width="0" />
      </clipPath>
    </defs>
    <g id="axes" clip-path="url(#axes-clip-path)">
      <polygon id="axes-background" points="0,0 96,0 96,54 0,54 0,0" fill="#222" stroke-width="0" />
      <g id="stars" fill="#fff" stroke="#fff" stroke-width="0.36">
        <circle cx="10" cy="20" r="0.225" fill="#ebebeb" fill-opacity="0.6" />
        <circle cx="11" cy="21" r="2" fill="#fff" />
      </g>
    </g>
  </svg>
  <g transform="translate(2, 3)">
    <polyline points="0,0 96,0 96,54 0,54 0,0" fill="none" stroke="#fff" stroke-width="1" />
  </g>
</svg>"""
    (native / "source-0000.svg").write_bytes(raw)
    source_nodes = []

    def visit(element, route=(), in_defs=False):
        tag = element.tag.split("}")[-1]
        attrs = dict(element.attrib)
        source_id = attrs.pop("id", None)
        props = {}
        for name in ("x", "y", "width", "height", "cx", "cy", "r"):
            if name in attrs:
                props[name] = float(attrs.pop(name))
        if "points" in attrs:
            props["points"] = [
                list(map(float, p.split(","))) for p in attrs.pop("points").split()
            ]
        for name in ("stroke-width", "fill-opacity"):
            if name in attrs:
                attrs[name] = float(attrs[name])
        node = dict(
            route=route,
            preorder=len(source_nodes),
            kind=tag,
            source_id=source_id,
            properties=props,
            attrs=attrs,
            source_call=None,
            row_ordinal=None,
            effective_clips=[],
            in_defs=in_defs or tag == "defs",
            metadata=None,
            metadata_ordinal=None,
        )
        if tag == "circle":
            node.update(
                row_ordinal=route[-1],
                effective_clips=[[[1, 1], "url(#axes-clip-path)"]],
                source_call=dict(
                    method="_emit_marker_batch",
                    symbol="circle",
                    anchor=[props["cx"], props["cy"]],
                    size=props["r"] * 2,
                ),
            )
        source_nodes.append(node)
        for i, child in enumerate(element):
            visit(child, (*route, i), node["in_defs"])

    visit(ET.fromstring(raw))
    snapshot = json.dumps(
        [
            dict(
                ordinal=0,
                receiver_ordinal=0,
                receiver_names=["p"],
                runtime_filename="plot.png",
                placements={},
                svg_path="source-0000.svg",
                svg_sha256=_digest(raw),
                width=100,
                height=60,
                nodes=source_nodes,
                text_as_path=True,
            )
        ]
    ).encode()
    (native / "source-capture.json").write_bytes(snapshot)
    case = asdict(
        ExampleCase(
            "examples/plot.py", "examples/interactive/plot.py", "a", "b", "", ()
        )
    )
    (native / "source-provenance.json").write_text(
        json.dumps(dict(source=case, seed=0, snapshot_sha256=_digest(snapshot)))
    )
    (native / "source-input-data.json").write_bytes(b"{}")
    (candidate / "candidate-input-data.json").write_bytes(b"{}")
    generation = dict(
        source=case,
        generator_random_seed=0,
        bindings=[
            dict(
                source_svg_sha256=_digest(raw), source_snapshot_sha256=_digest(snapshot)
            )
        ],
        actual_read_provenance=dict(
            status="OBSERVED_READER_INPUTS_V1:PASS",
            comparison=dict(status="PASS"),
            source_manifest_sha256=_digest(b"{}"),
            candidate_manifest_sha256=_digest(b"{}"),
        ),
    )
    (tmp_path / "generation.json").write_text(json.dumps(generation))
    return native


def _general_capture(native):
    (row,) = json.loads((native / "source-capture.json").read_text())
    nodes = tuple(
        SourceNode(**{**node, "route": tuple(node["route"])})
        for node in row.pop("nodes")
    )
    path = native / row.pop("svg_path")
    case = ExampleCase(
        **json.loads((native / "source-provenance.json").read_text())["source"]
    )
    return SourceCapture(
        **row,
        seed=0,
        source=case,
        svg_path=str(path),
        svg_bytes=path.read_bytes(),
        nodes=nodes,
    )


def _state(source, *, initial=False):
    if initial:
        return ReferenceState(
            "initial",
            source.svg_sha256,
            source.snapshot_sha256,
            (2, 98),
            (3, 57),
            (2, 3, 96, 54),
            (0, 0, 100, 60),
            (100, 60),
            (1, 1),
            "raw-initial-v1",
            1,
        )
    return ReferenceState(
        "figure_resize_api",
        source.svg_sha256,
        source.snapshot_sha256,
        (0, 60),
        (0, 30),
        (4, 6, 120, 90),
        (0, 0, 120, 90),
        (120, 90),
        (1.2, 1.5),
        "raw-figure-target-v1",
        2,
    )


def _find(root, selector):
    return root.find(selector, {"s": "http://www.w3.org/2000/svg"})


def test_streamed_catalog_preserves_fixed_glyphs_and_distinct_data_paper_transforms(
    tmp_path,
):
    native = _capture(tmp_path)
    source = authenticate_dense_catalog(native, expected_rows=2)
    assert source.axes_box == (2, 3, 96, 54)
    art = build_dense_catalog_reference(source, _state(source), tmp_path / "out")
    root = ET.parse(art.svg_path).getroot()
    stars = _find(root, ".//s:g[@id='stars']")
    circles = list(stars)
    assert [c.attrib["r"] for c in circles] == ["0.225", "2"]
    assert [c.attrib.get("fill-opacity") for c in circles] == ["0.6", None]
    assert stars.get("stroke-width") == "0.36"
    # D=(2,0,0,3,4,-84). Transform original world center (12,23)
    # and remove the source axes translation (2,3) before writing cx/cy.
    assert (float(circles[0].get("cx")), float(circles[0].get("cy"))) == (26, -18)
    clip = _find(root, ".//s:clipPath[@id='reference-source-clip-1']")
    assert point(parse_transform(clip.get("transform")), (10, 20)) == (26, -18)
    border = _find(root, ".//s:polyline")
    actual = point(parse_transform(border.get("transform")), (10, 20))
    assert actual == pytest.approx((12.4, 31.5))
    assert border.get("stroke-width") == "1"
    receipt = json.loads(Path(art.sidecar_path).read_text())
    assert receipt["rows"] == 2 and receipt["svg_sha256"] == _digest(
        Path(art.svg_path).read_bytes()
    )
    initial = build_dense_catalog_reference(
        source, _state(source, initial=True), tmp_path / "initial"
    )
    assert b'<circle cx="10" cy="20" r="0.225"' in Path(initial.svg_path).read_bytes()


def test_dense_reference_matches_general_reference_geometry_and_paint(tmp_path):
    native = _capture(tmp_path)
    source = authenticate_dense_catalog(native)
    state = _state(source)
    dense = build_dense_catalog_reference(source, state, tmp_path / "dense")
    general = build_reference(_general_capture(native), state, (), tmp_path / "general")
    dense_root = ET.parse(dense.svg_path).getroot()
    general_root = ET.parse(general.svg_path).getroot()
    dense_stars = _find(dense_root, ".//s:g[@id='stars']")
    general_stars = _find(general_root, ".//s:g[@id='stars']")
    assert dense_stars.attrib == general_stars.attrib
    for actual, expected in zip(dense_stars, general_stars, strict=True):
        coords = (float(expected.get("cx")), float(expected.get("cy")))
        target = point(parse_transform(expected.get("transform")), coords)
        assert (float(actual.get("cx")), float(actual.get("cy"))) == pytest.approx(
            target
        )
        assert {k: v for k, v in actual.attrib.items() if k not in ("cx", "cy")} == {
            k: v
            for k, v in expected.attrib.items()
            if k not in ("cx", "cy", "transform")
        }
    dense_border = _find(dense_root, ".//s:polyline")
    general_border = _find(general_root, ".//s:polyline")
    assert dense_border.attrib == general_border.attrib
    dense_bg = dense_root.find(
        ".//{http://www.w3.org/2000/svg}g[@clip-path='url(#reference-source-clip-1)']/{http://www.w3.org/2000/svg}polygon"
    )
    general_bg = general_root.find(
        ".//{http://www.w3.org/2000/svg}g[@id='axes']/{http://www.w3.org/2000/svg}g/{http://www.w3.org/2000/svg}polygon"
    )
    assert dense_bg.attrib == general_bg.attrib


def test_tampered_source_snapshot_and_input_provenance_are_rejected(tmp_path):
    native = _capture(tmp_path)
    source = authenticate_dense_catalog(native)
    svg = native / "source-0000.svg"
    svg.write_bytes(svg.read_bytes().replace(b'cx="10"', b'cx="12"'))
    with pytest.raises(ValueError, match="source SVG changed"):
        build_dense_catalog_reference(source, _state(source), tmp_path / "tampered")
    with pytest.raises(ValueError, match="typed source marker"):
        authenticate_dense_catalog(native)
    (native / "source-input-data.json").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="input provenance"):
        authenticate_dense_catalog(native)
