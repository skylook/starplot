"""H5 all-examples sweep: h5-family-v1 policy, derived resize targets,
representatives, delivery-mode probe plumbing, and the gated integration run.
"""

from __future__ import annotations

import json
import os
import types
from itertools import product

import numpy as np
import pytest

import tools.visual_parity.browser_policies as bp
from tools.visual_parity import delivery_probe as delivery
from tools.visual_parity.delivery_probe import _RUNNER, verify_delivery_initial


def _capture(width=1000.0, height=1000.0, nodes=()):
    return types.SimpleNamespace(
        width=width, height=height, nodes=list(nodes), placements={}
    )


def test_h5_policy_registered():
    from tools.visual_parity import harness

    p = harness._BROWSER_POLICIES["h5-family-v1"]
    assert p["identity_selector"] == "bounded_stratified_selector"
    assert p["crop_box_provider"] == "derived_crop_boxes"
    assert p["resize_target_fn"] == "derived_resize_targets"
    assert p["dprs_fn"] == "h5_dprs"
    assert p["offline_gate"] is True
    assert p["delivery"] is True
    assert p["dpr2_representatives"] == "H5_DPR2_REPRESENTATIVES"


def test_h5_dprs_representatives():
    from pathlib import Path

    assert len(bp.H5_DPR2_REPRESENTATIVES) == 5
    for stem in bp.H5_DPR2_REPRESENTATIVES:
        assert (Path(__file__).parents[2] / "examples" / f"{stem}.py").is_file()
        assert bp.h5_dprs(stem) == (1, 2)
    assert bp.h5_dprs("map_orion") == (1,)
    assert bp.h5_dprs("anything") == (1,)


def test_derived_resize_targets_scales_and_validates():
    cap = _capture(4100.4002, 4100.4002)
    rt, ort = bp.derived_resize_targets(cap)
    assert rt == (3485, 2870)
    assert ort == (2870, 3485)


def test_derived_resize_targets_noop_guard():
    # A capture so small that the formula targets hit no-op -> must raise.
    cap = _capture(2.0, 2.0)
    with pytest.raises(ValueError, match="no valid resize target"):
        bp.derived_resize_targets(cap)


def test_derived_resize_targets_stepdown_on_square():
    # Square captures keep the aspect-ratio change because w==h means the
    # (0.85, 0.70) swap still changes the ratio; verify determinism.
    cap = _capture(2000.0, 2000.0)
    a = bp.derived_resize_targets(cap)
    b = bp.derived_resize_targets(cap)
    assert a == b
    rt, ort = a
    assert rt[0] != rt[1] and ort[0] != ort[1]


def test_delivery_runner_wraps_export_scene_html():
    assert "plots.export_scene_html = _wrapped" in _RUNNER
    assert 'data_mode="external"' in _RUNNER
    assert 'library_mode="directory"' in _RUNNER
    assert "runpy.run_path" in _RUNNER


def test_verify_delivery_initial_signature():
    import inspect

    params = list(inspect.signature(verify_delivery_initial).parameters)
    assert params[:4] == ["html_path", "capture", "targets", "out_dir"]
    assert inspect.signature(verify_delivery_initial).parameters[
        "viewport"
    ].default == (1280, 1280)


@pytest.mark.parametrize(("emitted", "physical", "accepted"), [
    ("click", ["mousedown", "mouseup"], True),
    ("hover", ["mousedown", "mouseup"], False),
    ("click", ["mousemove"], False),
    ("click", ["mousedown"], False),
    ("click", ["mouseup", "mousedown"], False),
])
def test_delivery_requires_the_actual_event_and_ordered_physical_gesture(emitted, physical, accepted):
    metadata = {"object_id": "hip:1"}
    target = {"expected_metadata": metadata, "source_route": "(1,)",
              "source_metadata_ordinal": 0, "source_row_ordinal": 0}
    events = [{"type": k, "is_trusted": True, "clientX": 10, "clientY": 20,
               "timestamp": n} for n, k in enumerate(physical)]
    probe = delivery._delivery_identity_probe(
        target, [10, 20], "click", [{"type": emitted, "timestamp": 2, "metadata": metadata}], events,
    )
    assert delivery._delivery_probe_passes(probe) is accepted


def test_delivery_probe_uses_observed_axes_and_absolute_source_anchor():
    layout = {"axes_box_css": [100, 80, 400, 300], "x_range": [20, 220], "y_range": [30, 180]}
    assert delivery._probe_screen_point(_capture(height=250), layout, (70, 120)) == pytest.approx([200, 180])
    cell = {"frame": {"axes_box_source_css": layout["axes_box_css"]}, "observation": layout}
    assert bp.source_point_from_reference(_capture(height=250), cell, (200, 180)) == pytest.approx([70, 120])


def test_celestial_selector_keeps_opaque_source_paths_without_marker_anchors():
    moon = types.SimpleNamespace(route=(1,), kind="polygon", metadata={"type": "moon", "object_id": "moon"},
                                 attrs={"fill": "white"}, source_call=None)
    hidden = types.SimpleNamespace(**{**vars(moon), "route": (2,), "attrs": {"opacity": 0}})
    sun = types.SimpleNamespace(**{**vars(moon), "route": (3,), "metadata": {"type": "sun", "object_id": "sun"}})
    nodes = [moon, hidden, sun]
    assert {v["source_route"] for v in bp.celestial_path_selector(_sel_capture(nodes), _sel_targets(nodes))} == {"(1,)", "(3,)"}
    assert bp.celestial_path_selector.last_stats["total_selected"] == 2


def test_delivery_rejects_untrusted_off_target_and_late_click_phases():
    target = {"expected_metadata": {"object_id": "hip:1"}, "source_route": "(1,)",
              "source_metadata_ordinal": 0, "source_row_ordinal": 0}
    down = {"type": "mousedown", "is_trusted": True, "clientX": 10, "clientY": 20, "timestamp": 1}
    up = {**down, "type": "mouseup", "timestamp": 2}
    event = {"type": "click", "timestamp": 3, "metadata": target["expected_metadata"]}
    for invalid_up in ({**up, "is_trusted": False}, {**up, "clientX": 12}, {**up, "timestamp": 4}):
        assert not delivery._delivery_probe_passes(
            delivery._delivery_identity_probe(target, [10, 20], "click", [event], [down, invalid_up])
        )


def test_run_matrix_accepts_offline_gate():
    import inspect

    from tools.visual_parity.transformed_browser import run_matrix

    params = inspect.signature(run_matrix).parameters
    assert "offline_gate" in params
    assert params["offline_gate"].default is False


def test_extractmeta_resolves_manifest_hover_fields():
    """Non-path-identity native scenes carry names via layer.hover_fields."""
    from tools.visual_parity.transformed_browser import _INSTALL_LISTENERS_JS

    assert "manifest-hover-fields" in _INSTALL_LISTENERS_JS
    assert "_starplotNativePlan" in _INSTALL_LISTENERS_JS
    assert "starplot_layer_id" in _INSTALL_LISTENERS_JS
    # Exact contract beats same-length guessing.
    assert _INSTALL_LISTENERS_JS.index("manifest-hover-fields") < (
        _INSTALL_LISTENERS_JS.index("hovertemplate")
    )


def _meta_node(route, anchor, metadata, *, size=20.0, kind="circle", preorder=0):
    return types.SimpleNamespace(
        route=route,
        preorder=preorder,
        kind=kind,
        metadata=metadata,
        metadata_ordinal=0,
        row_ordinal=0,
        source_call={"anchor": anchor, "size": size, "method": "marker"},
    )


_STAR_MD = {
    "type": "star",
    "name": "s",
    "bayer": "a",
    "object_id": "star:x",
    "magnitude": 1.0,
    "ra": 10.0,
    "dec": -1.0,
    "constellation": "uma",
}


def _sel_capture(nodes):
    return types.SimpleNamespace(
        nodes=nodes,
        placements={
            "axes": {"x": 0.0, "y": 0.0, "width": 4000.0, "height": 3000.0}
        },
    )


def _sel_targets(nodes):
    return [{"source_route": str(tuple(n.route))} for n in nodes]


def test_selector_uses_axes_clip_not_just_rectangular_bounds():
    nodes = [_meta_node((1,), (500, 500), _STAR_MD), _meta_node((2,), (2000, 1500), _STAR_MD)]
    for node in nodes:
        node.effective_clips = (((0,), "url(#axes-clip-path)"),)
    clip = types.SimpleNamespace(kind="clipPath", source_id="axes-clip-path", route=(0, 0),
                                 attrs={}, metadata=None, source_call=None)
    poly = types.SimpleNamespace(kind="polygon", route=(0, 0, 0), attrs={}, metadata=None,
                                 source_call=None, properties={"points": [(2000, 0), (4000, 1500), (2000, 3000), (0, 1500)]})
    selected = bp.bounded_stratified_selector_v3(_sel_capture([clip, poly, *nodes]), _sel_targets(nodes))
    assert selected == _sel_targets(nodes[1:])


def test_sparse_star_selector_only_attests_optional_fields_in_same_batch():
    sparse = {k: v for k, v in _STAR_MD.items() if k not in ("name", "bayer")}
    nodes = [
        _meta_node((1,), (1000.0, 1000.0), sparse),
        _meta_node((2,), (1500.0, 1000.0), {**sparse, "name": "Maia"}, preorder=1),
        _meta_node((3,), (2000.0, 1000.0), _STAR_MD, preorder=2),
    ]
    for node, ordinal in zip(nodes, (0, 0, 1), strict=True):
        node.source_call.update(method="_emit_marker_batch", ordinal=ordinal)
    selected = bp.bounded_stratified_selector_v3(_sel_capture(nodes), _sel_targets(nodes))
    assert {item["source_route"]: item.get("source_optional_fields") for item in selected} == {
        "(1,)": ["name"], "(2,)": None, "(3,)": None,
    }


def test_selector_ambiguity_excludes_near_coincident_rows():
    """Binary-star components ~0.4px apart resolve ambiguously under Plotly's
    nearest-datum hover; both must be excluded when ambiguity is enabled."""
    nodes = [
        _meta_node((1, 0), (1000.0, 1000.0), dict(_STAR_MD, ra=1.0), preorder=0),
        _meta_node(
            (1, 1), (1000.4, 1000.2), dict(_STAR_MD, ra=1.001), preorder=1
        ),
        _meta_node((1, 2), (2000.0, 2000.0), dict(_STAR_MD, ra=2.0), preorder=2),
    ]
    cap = _sel_capture(nodes)
    targets = _sel_targets(nodes)

    # Without the rule the earlier-painted node is occlusion-excluded but the
    # later one is selected — exactly the map_cas binary-star failure.
    base = bp.bounded_stratified_selector(cap, targets)
    assert {t["source_route"] for t in base} == {str((1, 1)), str((1, 2))}

    sel = bp.bounded_stratified_selector(cap, targets, ambiguity=3.0)
    routes = {t["source_route"] for t in sel}
    assert routes == {str((1, 2))}
    assert bp.bounded_stratified_selector.last_stats["excluded"][
        "ambiguous_hit"
    ] == 2


def test_selector_ambiguity_keeps_identical_metadata_rows():
    """Exact-duplicate rows resolve interchangeably — not ambiguous."""
    nodes = [
        _meta_node((1, 0), (1000.0, 1000.0), dict(_STAR_MD), preorder=0),
        _meta_node((1, 1), (1000.3, 1000.0), dict(_STAR_MD), preorder=1),
        _meta_node((1, 2), (2000.0, 2000.0), dict(_STAR_MD, ra=2.0), preorder=2),
    ]
    cap = _sel_capture(nodes)
    sel = bp.bounded_stratified_selector(cap, _sel_targets(nodes), ambiguity=3.0)
    # Node 0 is occlusion-excluded (node 1 paints over it), node 1 survives:
    # identical metadata means either resolution returns the same payload.
    assert {t["source_route"] for t in sel} == {str((1, 1)), str((1, 2))}


@pytest.mark.parametrize("seed,isolation", product(range(5), (0.0, 4.0, 24.0)))
def test_spatial_disc_and_metadata_index_matches_brute_force(seed, isolation):
    rng = np.random.default_rng(seed)
    anchors = rng.integers(-40, 40, size=(230, 2)).astype(float)
    # A vertical band, adjacent tiles, coincident discs, and a very large
    # earlier-painted disc all exercise different spatial-index paths.
    anchors[:50, 0] = 0.5
    anchors[50:55] = [(0, 0), (0, 0), (3, 0), (3, 0), (6, 0)]
    sizes = rng.choice([0.1, 1.0, 4.0, 40.0, 140.0], len(anchors))
    nodes = [
        _meta_node((i,), tuple(anchor), dict(_STAR_MD, ra=float(i % 7)),
                   size=float(size), preorder=preorder)
        for i, (anchor, size, preorder) in enumerate(zip(
            anchors, sizes, rng.permutation(len(anchors)), strict=True
        ))
    ]
    # Include non-metadata painted occluders and incomplete metadata targets.
    nodes[8].metadata = None
    nodes[9].metadata = {"object_id": "dso:missing"}
    candidates = nodes[10::2]
    candidate_anchors = [bp._anchor(n) for n in candidates]
    radii = [bp._radius(n) for n in candidates]
    pool = [(node, bp._anchor(node), bp._radius(node)) for node in nodes]
    anchored = [n for n in nodes if n.metadata]
    expected_occluded = {
        i for i, (node, anchor, radius) in enumerate(zip(
            candidates, candidate_anchors, radii, strict=True
        ))
        if any(other.preorder > node.preorder
               and np.hypot(other_anchor[0] - anchor[0], other_anchor[1] - anchor[1])
               < radius + other_radius + isolation
               for other, other_anchor, other_radius in pool)
    }
    expected_ambiguous = {
        i for i, (node, anchor) in enumerate(zip(
            candidates, candidate_anchors, strict=True
        ))
        if any(other.metadata != node.metadata
               and np.hypot(other_anchor[0] - anchor[0], other_anchor[1] - anchor[1]) < 3
               for other in anchored if (other_anchor := bp._anchor(other)))
    }
    assert bp._occluded_by_later(candidates, candidate_anchors, radii, pool, isolation) == expected_occluded
    assert bp._ambiguous_hit(candidates, candidate_anchors, [bp._anchor(n) for n in anchored],
                             [n.metadata for n in anchored], 3.0) == expected_ambiguous


def test_spatial_disc_and_metadata_index_strict_thresholds():
    nodes = [
        _meta_node((0,), (0.0, 0.0), dict(_STAR_MD, ra=0.0), size=2, preorder=0),
        _meta_node((1,), (3.0, 0.0), dict(_STAR_MD, ra=1.0), size=2, preorder=1),
    ]
    pool = [(node, bp._anchor(node), bp._radius(node)) for node in nodes]
    anchors = [bp._anchor(n) for n in nodes]
    assert bp._occluded_by_later(nodes, anchors, [1, 1], pool, 1.0) == set()
    assert bp._ambiguous_hit(nodes, anchors, anchors, [n.metadata for n in nodes], 3.0) == set()
    # Move just inside the radius. The hovered targets now differ, and only
    # the earlier-painted disc is occluded.
    nodes[1].source_call["anchor"] = (float(np.nextafter(3.0, 0)), 0.0)
    anchors = [bp._anchor(n) for n in nodes]
    pool[1] = nodes[1], anchors[1], 1.0
    assert bp._occluded_by_later(nodes, anchors, [1, 1], pool, 1.0) == {0}
    assert bp._ambiguous_hit(nodes, anchors, anchors, [n.metadata for n in nodes], 3.0) == {0, 1}


def test_spatial_index_checks_nonrepresentative_rows_near_cell_boundary():
    # The cell's latest painter is too far away, while another later row
    # touches the candidate. A representative-only approximation misses it.
    node = _meta_node((0,), (0.0, 0.0), dict(_STAR_MD), size=2, preorder=0)
    nearer = _meta_node((1,), (4.1, 0.0), None, size=0.2, preorder=1)
    farther = _meta_node((2,), (5.9, 0.0), None, size=0.2, preorder=2)
    pool = [(n, bp._anchor(n), bp._radius(n)) for n in [node, nearer, farther]]
    assert bp._occluded_by_later([node], [(0.0, 0.0)], [1.0], pool, 4.0) == {0}

    # Both cell representatives fail the distance test. The third row is an
    # actual differently identified neighbor inside the ambiguity radius.
    metadata = [dict(_STAR_MD, ra=value) for value in (0.0, 0.0, 1.0, 2.0)]
    anchors = [(0.0, 0.0), (2.9, 2.9), (2.95, 2.95), (1.51, 1.51)]
    assert bp._ambiguous_hit([node], anchors[:1], anchors, metadata, 3.0) == {0}


def test_spatial_index_crowded_homogeneous_cell_and_different_neighbor():
    count = 12_000
    nodes = [
        _meta_node((i,), (1200.0, 1200.0), dict(_STAR_MD), size=1, preorder=i)
        for i in range(count)
    ]
    anchors = [bp._anchor(n) for n in nodes]
    assert bp._occluded_by_later(nodes, anchors, [0.5] * count,
                                 [(n, a, 0.5) for n, a in zip(nodes, anchors, strict=True)],
                                 24.0) == set(range(count - 1))
    assert bp._ambiguous_hit(nodes, anchors, anchors, [n.metadata for n in nodes], 3.0) == set()
    neighbor = _meta_node((count,), (1202.8, 1200.0), dict(_STAR_MD, ra=1.0))
    nodes.append(neighbor)
    anchors.append(bp._anchor(neighbor))
    assert bp._ambiguous_hit(nodes, anchors, anchors, [n.metadata for n in nodes], 3.0) == set(range(count + 1))


def test_selector_zero_candidates_records_stats():
    """A-6: the funnel receipt is emitted even when nothing is eligible."""
    cap = _sel_capture([])
    assert bp.bounded_stratified_selector(cap, []) == []
    stats = bp.bounded_stratified_selector.last_stats
    assert stats["metadata_nodes"] == 0
    assert stats["eligible"] == 0
    assert stats["selected"] == 0
    assert stats["strata"] == {}


def test_v2_selector_registered_and_records_policy():
    """h5-family-v2 pins bounded-stratified-v2 with ambiguity=3.0."""
    from tools.visual_parity import harness

    assert bp.bounded_stratified_selector_v2.policy_name == (
        "bounded-stratified-v2"
    )
    p = harness._BROWSER_POLICIES["h5-family-v2"]
    assert p["identity_selector"] == "bounded_stratified_selector_v2"
    node = _meta_node((1, 0), (2000.0, 1500.0), dict(_STAR_MD))
    cap = _sel_capture([node])
    bp.bounded_stratified_selector_v2(cap, _sel_targets([node]))
    assert bp.bounded_stratified_selector_v2.last_stats is not None


def test_derived_crop_markers_empty_routes_when_unselected():
    """Zero-probe cells cite no routes; the downstream receipt becomes a
    source_absent declaration instead of inflating to every metadata node
    (975k routes on map_milky_way_stars)."""
    node = _meta_node((1, 0), (2000.0, 1500.0), dict(_STAR_MD))
    cap = _sel_capture([node])
    cap.svg_sha256 = "unit-test-empty-routes"
    ctx = {"canvas_css": (800, 600), "selected_routes": []}
    crops = bp.derived_crop_boxes(cap, ctx)
    assert crops["markers"][1] == []


def test_derived_geom_cache_bounded():
    bp._DERIVED_GEOM_CACHE.clear()
    for i in range(bp._DERIVED_GEOM_CACHE_MAX + 2):
        node = _meta_node((1, 0), (2000.0, 1500.0), dict(_STAR_MD))
        cap = _sel_capture([node])
        cap.svg_sha256 = f"cache-test-{i}"
        bp.derived_crop_boxes(
            cap, {"canvas_css": (800, 600), "selected_routes": []}
        )
    assert len(bp._DERIVED_GEOM_CACHE) == bp._DERIVED_GEOM_CACHE_MAX


def test_offline_gate_rejects_malformed_and_external_urls():
    from tools.visual_parity.transformed_browser import _local_or_nonnetwork

    assert _local_or_nonnetwork("http://127.0.0.1:9999/x", 9999)
    assert _local_or_nonnetwork("data:image/png;base64,AAAA", 9999)
    assert not _local_or_nonnetwork("http://127.0.0.1:abc/x", 9999)
    assert not _local_or_nonnetwork("http://example.com/x", 9999)
    assert not _local_or_nonnetwork("http://127.0.0.1:9998/x", 9999)


def test_judge_flags_cell_external_requests():
    from tools.visual_parity.judge import _transformed_cell_errors

    cell = {
        "key": ("stem", 0, "inline", 1, "initial"),
        "artifacts": {},
        "frame": {"canvas_css": [800, 600]},
        "observation": {},
        "operation": {},
        "external_requests": ["http://example.com/evil.js"],
    }
    assert "external requests detected" in _transformed_cell_errors(cell)


def test_delivery_runner_appends_html_literally():
    """Dotted stems (chart.v2.py) survive; with_suffix would strip them."""
    assert 'Path(str(delivery) + ".html")' in _RUNNER
    assert 'with_suffix(".html")' not in _RUNNER


def test_unmodified_reset_accepts_offline_gate():
    import inspect

    from tools.visual_parity.transformed_browser import (
        verify_unmodified_doubleclick_reset,
    )

    params = inspect.signature(verify_unmodified_doubleclick_reset).parameters
    assert "offline_gate" in params
    assert params["offline_gate"].default is False


@pytest.mark.skipif(
    not os.environ.get("STARPLOT_H5_BROWSER"),
    reason="real Chrome gated by STARPLOT_H5_BROWSER=1",
)
def test_h5_gradient_end_to_end(tmp_path):
    """Gated: run one small real example through the h5-family-v1 path."""
    from tools.visual_parity.harness import run_example

    run_example(
        "gradient",
        tmp_path,
        transport="inline",
        browser=True,
        svgref=False,
        contract="source-transformed-v1",
        browser_policy="h5-family-v1",
    )
    record = json.loads(
        (tmp_path / "gradient-source-transformed-v1" / "generation.json").read_text()
    )
    assert record["verdict"]["verdict"] == "UNVERIFIED"
    assert record["verdict"]["scope_complete"] is False
    assert record["missing_obligations"] == ["C", "D"]
    browser = record["browser"]
    assert browser["status"] == "pending_human_review"
    ev = json.loads(
        (tmp_path / "gradient-source-transformed-v1" / "browser" / "browser-evidence.json").read_text()
    )
    cells = ev["records"]["cells"]
    # 8 states at DPR1 only (gradient is not a DPR2 representative).
    assert len(cells) == 8
    assert {c["key"][3] for c in cells} == {1}
    for c in cells:
        assert c["error"] is None, c["key"]
        assert c["external_requests"] == []
        for probe in c["identity"]:
            assert probe["match"] == "exact"
    assert browser["unmodified_doubleclick_reset"]["plotly_doubleclick"] is True
