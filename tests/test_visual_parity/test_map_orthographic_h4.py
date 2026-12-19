"""H4 tests: bounded stratified probes, derived crops, extractMeta/settle JS,
and the ``--browser-policy=h4-real-v1`` wiring for the real map_orthographic run.

No-Chrome unit tests use synthetic SourceCaptures; the real end-to-end run is
gated by ``STARPLOT_H4_BROWSER=1`` and executed through the harness entry point.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tools.visual_parity import harness
from tools.visual_parity import transformed_browser as tb
from tools.visual_parity.browser_policies import (
    bounded_stratified_selector,
    derived_crop_boxes,
)
from tools.visual_parity.source_svg_reference import (
    ExampleCase,
    SourceCapture,
    SourceNode,
)

ROOT = Path(__file__).resolve().parents[2]

_CASE = ExampleCase(
    original="examples/map_orthographic.py",
    interactive="examples/interactive/map_orthographic_interactive.py",
    original_sha256="0" * 64,
    interactive_sha256="1" * 64,
    source_diff="",
    outputs=("map_orthographic.png",),
)


def _node(
    idx,
    *,
    kind="circle",
    anchor=(500.0, 500.0),
    size=20.0,
    metadata=None,
    ordinal=None,
    row=None,
):
    return SourceNode(
        route=(1, idx),
        preorder=idx,
        kind=kind,
        source_id=None,
        properties={"x": anchor[0], "y": anchor[1]} if kind == "text" else {},
        attrs={},
        effective_clips=(),
        metadata=metadata,
        metadata_ordinal=ordinal,
        row_ordinal=row,
        in_defs=False,
        source_call=(
            {"anchor": anchor, "size": size, "method": "marker", "ordinal": 0}
            if anchor is not None
            else None
        ),
    )


def _capture(nodes, width=2000.0, height=2000.0):
    return SourceCapture(
        ordinal=0,
        receiver_ordinal=0,
        receiver_names=("p",),
        runtime_filename="map_orthographic.png",
        seed=0,
        source=_CASE,
        svg_bytes=b"<svg/>",
        svg_sha256="a" * 64,
        svg_path="source-0000.svg",
        width=width,
        height=height,
        placements={
            "axes": {"x": 2.0, "y": 2.0, "width": width - 4, "height": height - 4}
        },
        nodes=tuple(nodes),
        text_as_path=False,
    )


_STAR = {
    "type": "star",
    "name": "s",
    "bayer": "a",
    "object_id": "star:x",
    "magnitude": 1.0,
    "ra": 10.0,
    "dec": -1.0,
    "constellation": "uma",
}
_DSO = {
    "type": "dso",
    "name": "d",
    "dso_type": "OCl",
    "object_id": "dso:x",
    "magnitude": 7.0,
    "ra": 20.0,
    "dec": 3.0,
    "constellation": "cam",
}


def _targets(cap):
    return tb._extract_source_targets(cap)


def test_selector_picks_bounded_strata_and_boundaries():
    nodes = []
    # 30 well-separated star markers along the diagonal (inner area).
    for i in range(30):
        nodes.append(
            _node(
                i,
                anchor=(200.0 + i * 50.0, 200.0 + i * 50.0),
                metadata={**_STAR, "object_id": f"star:{i}"},
                ordinal=i,
            )
        )
    # 6 isolated dso markers on the anti-diagonal.
    for i in range(6):
        nodes.append(
            _node(
                30 + i,
                anchor=(1600.0 - i * 100.0, 300.0 + i * 200.0),
                metadata={**_DSO, "object_id": f"dso:{i}"},
                ordinal=30 + i,
            )
        )
    cap = _capture(nodes)
    sel = bounded_stratified_selector(cap, _targets(cap))
    assert 6 <= len(sel) <= 8
    kinds = {
        (n.metadata["type"], n.kind)
        for n in cap.nodes
        if n.metadata and str(tuple(n.route)) in {t["source_route"] for t in sel}
    }
    assert ("star", "circle") in kinds
    assert ("dso", "circle") in kinds
    ordinals = sorted(t["source_metadata_ordinal"] for t in sel)
    # Ordinal-0 star sits at x=200, inside the 300px inner margin -> excluded;
    # boundary probes are the first/last eligible nodes instead.
    assert min(ordinals) == 3 and max(ordinals) == 35


def test_selector_excludes_overlapped_and_edge_and_incomplete():
    nodes = [
        _node(0, anchor=(500.0, 500.0), metadata=dict(_STAR), ordinal=0),
        # Overlapping disc: 10px away, radii 10+10 -> excluded pair.
        _node(1, anchor=(510.0, 500.0), metadata=dict(_STAR), ordinal=1),
        # Inside inner margin edge (x < 302) -> excluded.
        _node(2, anchor=(50.0, 500.0), metadata=dict(_STAR), ordinal=2),
        # Incomplete key set (missing bayer) -> excluded from probing.
        _node(
            3,
            anchor=(900.0, 900.0),
            metadata={k: v for k, v in _STAR.items() if k != "bayer"},
            ordinal=3,
        ),
        _node(4, anchor=(1200.0, 1200.0), metadata=dict(_STAR), ordinal=4),
    ]
    cap = _capture(nodes)
    sel = bounded_stratified_selector(cap, _targets(cap))
    routes = {t["source_route"] for t in sel}
    # Nodes 2 (inside inner margin) and 3 (incomplete star key set) are
    # ineligible.  Node 0 loses the hit test to later-painted node 1, while
    # node 1 itself stays probeable as the topmost disc at its own center.
    assert routes == {str((1, 1)), str((1, 4))}


def test_selector_is_deterministic():
    nodes = [
        _node(i, anchor=(300.0 + i * 80.0, 600.0), metadata=dict(_STAR), ordinal=i)
        for i in range(10)
    ]
    cap = _capture(nodes)
    a = bounded_stratified_selector(cap, _targets(cap))
    b = bounded_stratified_selector(cap, _targets(cap))
    assert [t["source_route"] for t in a] == [t["source_route"] for t in b]


def test_derived_crops_track_state_and_cover_semantics():
    nodes = [
        _node(0, anchor=(400.0, 400.0), size=60.0, metadata=dict(_STAR), ordinal=0),
        _node(1, anchor=(430.0, 400.0), size=60.0, metadata=dict(_STAR), ordinal=1),
        _node(
            2,
            anchor=(1985.0, 1000.0),
            size=80.0,
            metadata=dict(_DSO),
            ordinal=2,
        ),
        _node(3, kind="text", anchor=(600.0, 1500.0), size=None),
        _node(4, kind="text", anchor=(1400.0, 1700.0), size=None),
    ]
    cap = _capture(nodes)
    ctx = {
        "state": "initial",
        "x_range": [2.0, 1998.0],
        "y_range": [2.0, 1998.0],
        "axes_box_source_css": [2.0, 2.0, 1996.0, 1996.0],
        "canvas_css": (2000, 2000),
        "figure_clip_css": (0, 0, 2000, 2000),
        "dpr": 1,
        "selected_routes": [str((1, 0))],
    }
    crops = derived_crop_boxes(cap, ctx)
    assert set(crops) == {"markers", "overlap", "clip", "text"}
    # Overlap pair (nodes 0,1): union of both 60px discs + 40px pad.
    assert crops["overlap"][0] == (330, 330, 500, 470)
    assert set(crops["overlap"][1]) == {str((1, 0)), str((1, 1))}
    # Deepest clipped node hugs the inscribed-circle rim near x=1985.
    assert crops["clip"][0] == (1905, 919, 2065, 1080)
    assert crops["clip"][1] == [str((1, 2))]
    # Text union box spans both labels with 220px x / 60px y padding.
    assert crops["text"][0] == (380, 1440, 1620, 1760)
    # Pan the view: same source features map to different screen boxes.
    panned = {**ctx, "x_range": [402.0, 2398.0], "y_range": [402.0, 2398.0]}
    panned_crops = derived_crop_boxes(cap, panned)
    assert panned_crops["overlap"][0] != crops["overlap"][0]


def test_extract_meta_js_disambiguates_before_length_guess():
    js = tb._INSTALL_LISTENERS_JS
    assert "entry.trace === pt.fullData || entry.trace === pt.data" in js
    # Cached curve numbers can be reused after a scene replacement. Only the
    # actual trace objects can establish the exact schema.
    assert "entry.curveNumber === pt.curveNumber" not in js
    assert "distinct.size === 1" in js
    assert "hovertemplate" in js
    assert "object_id: cd[0]" in js
    # Order: identity match first, unambiguous length second, template third.
    assert js.index("byIdentity") < js.index("distinct") < js.index("hovertemplate")


def test_settle_js_waits_for_event_quiescence():
    js = tb._SETTLED_JS
    assert "__h3Plotly" in js
    assert "150" in js
    assert "350" in js


def test_h4_browser_policy_registered():
    policy = harness._BROWSER_POLICIES["h4-real-v1"]
    assert policy["identity_selector"] == "bounded_stratified_selector"
    assert policy["crop_box_provider"] == "derived_crop_boxes"
    assert policy["resize_target"] == (3600, 3000)
    assert policy["opposite_resize_target"] == (3000, 3600)
    with pytest.raises(ValueError, match="unknown browser policy"):
        harness._run_transformed_example(
            "map_orthographic",
            Path("/nonexistent"),
            transport="inline",
            browser=True,
            browser_policy="bogus",
        )


def test_browser_policy_resolves_to_real_callables():
    # harness imports the flat module (sys.path bootstrap); tests import the
    # package path, so identity differs — compare resolved names and tags.
    import browser_policies as bp

    policy = harness._BROWSER_POLICIES["h4-real-v1"]
    selector = getattr(bp, policy["identity_selector"])
    provider = getattr(bp, policy["crop_box_provider"])
    assert selector.__name__ == bounded_stratified_selector.__name__
    assert provider.__name__ == derived_crop_boxes.__name__
    assert selector.policy_name == "bounded-stratified-v1"
    assert provider.policy_name == "derived-v1"


@pytest.mark.skipif(
    os.environ.get("STARPLOT_H4_BROWSER") != "1",
    reason="real Chrome H4 matrix is opt-in via STARPLOT_H4_BROWSER=1",
)
def test_h4_map_orthographic_end_to_end(tmp_path):
    result = harness.run_example(
        "map_orthographic",
        tmp_path,
        browser=True,
        contract="source-transformed-v1",
        browser_policy="h4-real-v1",
    )
    verdict = result["verdict"]
    assert verdict["verdict"] == "UNVERIFIED"
    assert verdict["missing_obligations"] == ["C", "D"]

    record = json.loads(
        (tmp_path / "map_orthographic-source-transformed-v1" / "generation.json").read_text()
    )
    browser = record["browser"]
    assert browser["status"] == "pending_human_review"
    assert browser["policy"] == "h4-real-v1"
    assert browser["unmodified_doubleclick_reset"]["plotly_doubleclick"] is True
    assert record["actual_read_provenance"]["status"] == "OBSERVED_READER_INPUTS_V1:PASS"
    assert record["source_files_unchanged"] is True

    evidence = json.loads(
        (tmp_path / "map_orthographic-source-transformed-v1" / "browser" / "browser-evidence.json").read_text()
    )
    cells = evidence["records"]["cells"]
    assert len(cells) == 1 * 2 * 8
    for cell in cells:
        assert cell["error"] is None
        assert len(cell["identity"]) >= 10
        for probe in cell["identity"]:
            assert probe["match"] == "exact"
            assert probe["observed_event"]["trusted"] is True
            meta = probe["observed_metadata"]
            if meta and "magnitude" in meta:
                assert meta["magnitude"] == pytest.approx(
                    probe["expected_metadata"]["magnitude"], abs=0
                )
    assert any(c["name"] == "rectangular_zoom_not_applicable" for c in evidence["controls"])
