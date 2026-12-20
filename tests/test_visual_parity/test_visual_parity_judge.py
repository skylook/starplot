"""Regression locks for the visual-parity judge's FAIL conditions.

Every contract the judge enforces is exercised here with forged results:
the point of T5 is that a wrong ID, an empty click payload, missing
post-navigation metadata, a failed initial render, a paint failure, or a
pickable scene with no pick surface can never again read as PASS.
"""

import copy
import hashlib
import json
import math
import struct
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "visual_parity"))
import judge as judge_module
from judge import evidence_status, judge, merge_verdict, scene_expectation


def _expectation(pickable=True, fields=("name", "object_id")):
    return {
        "expected_pickable": pickable,
        "identity_fields": list(fields),
        "interactive_layers": 1 if pickable else 0,
        "layers": 2,
    }


def _probe(match="exact", customdata=("Sirius", "hd-1"), distance=1.0, radius=6.0):
    return {
        "expected": {"index": 7, "expected": list(customdata), "screen": [100, 80]},
        "actual": {"customdata": list(customdata), "pointIndex": 7},
        "verification": {
            "match": match,
            "distance_px": distance,
            "radius_px": radius,
        },
    }


def _passing_results(pickable=True):
    results = {
        "figure": {"rendered": True, "err": None, "w": 400, "h": 300},
        "counts": {
            "leaves": 20,
            "pickTraces": 1 if pickable else 0,
            "gridEntries": 0,
        },
        "console_errors": [],
        "pan": {"before_x": [0, 10], "before_y": [-5, 5], "moved": True},
        "zoom": {
            "zoomed_moved": True,
            "reset_x": [0, 10],
            "reset_y": [-5, 5],
        },
        "resize": {"stable": True, "clip_preserved": True},
    }
    if pickable:
        results["hover"] = _probe()
        results["click"] = _probe()
        results["hover_post_pan"] = _probe()
        results["click_post_pan"] = _probe()
        results["click_post_zoom"] = _probe()
        results["hover_post_resize"] = _probe()
    return results


def test_clean_results_pass():
    verdict = judge(_passing_results(), _expectation())
    assert verdict["verdict"] == "PASS", verdict


def test_noninteractive_scene_passes_without_events():
    results = _passing_results(pickable=False)
    verdict = judge(results, _expectation(pickable=False))
    assert verdict["verdict"] == "PASS", verdict
    assert "legitimately" in verdict["notes"][0]


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        (lambda r: r["figure"].update(rendered=False), "starplotRendered"),
        (lambda r: r["figure"].update(err="boom"), "render error"),
        (lambda r: r.update(console_errors=["TypeError: x"]), "console errors"),
        (lambda r: r["counts"].update(leaves=0), "zero native leaves"),
        (
            lambda r: r["counts"].update(pickTraces=0, gridEntries=0),
            "no pick surface",
        ),
        (lambda r: r.update(hover=None), "hover: probe produced no event"),
        (
            lambda r: r["click"].update(actual={"customdata": [None, None]}),
            "click: empty or missing identity",
        ),
        (lambda r: r.update(hover_post_pan=None), "post-pan hover"),
        (lambda r: r.update(click_post_pan=None), "post-pan click"),
        (lambda r: r.update(click_post_zoom=None), "post-zoom click"),
        (lambda r: r.update(hover_post_resize=None), "post-resize hover"),
        (lambda r: r["pan"].update(moved=False), "pan drag"),
        (lambda r: r["zoom"].update(zoomed_moved=False), "wheel zoom"),
        (lambda r: r["zoom"].update(reset_x=[1, 9]), "x range"),
        (lambda r: r["zoom"].update(reset_y=[0, 4]), "y range"),
        (lambda r: r["resize"].update(stable=False), "declared size"),
        (lambda r: r["resize"].update(clip_preserved=False), "clip lost"),
    ],
    ids=[
        "not-rendered",
        "render-error",
        "console-errors",
        "zero-leaves",
        "missing-pick-surface",
        "no-hover-event",
        "empty-click-payload",
        "missing-post-pan-metadata",
        "missing-post-pan-click",
        "missing-post-zoom-click",
        "missing-post-resize-metadata",
        "pan-stuck",
        "zoom-stuck",
        "reset-x-wrong",
        "reset-y-wrong",
        "resize-drift",
        "resize-clip-lost",
    ],
)
def test_each_forged_failure_is_caught(mutate, fragment):
    results = _passing_results()
    mutate(results)
    verdict = judge(results, _expectation())
    assert verdict["verdict"] == "FAIL"
    assert any(fragment in f for f in verdict["failures"]), verdict["failures"]


def test_wrong_identity_fails():
    results = _passing_results()
    results["hover"] = _probe(match=None)
    verdict = judge(results, _expectation())
    assert verdict["verdict"] == "FAIL"
    assert any("source row" in f for f in verdict["failures"])


def test_optional_empty_business_field_still_counts_as_identity():
    """A legitimately-empty optional field (e.g. a star without a Bayer
    designation) must not disqualify an otherwise identity-carrying
    payload - the galaxy_custom_marker scene has exactly this shape."""
    fields = [
        "bayer",
        "constellation",
        "dec",
        "magnitude",
        "name",
        "object_id",
        "ra",
        "type",
    ]
    payload = ["", 4.53, "star", "hip:69483", 213.37, 51.79, "κ²", "boo"]
    results = _passing_results()
    results["hover"] = _probe(customdata=payload)
    results["click"] = _probe(customdata=payload)
    results["hover_post_pan"] = _probe(customdata=payload)
    results["click_post_pan"] = _probe(customdata=payload)
    results["click_post_zoom"] = _probe(customdata=payload)
    results["hover_post_resize"] = _probe(customdata=payload)
    verdict = judge(results, _expectation(fields=fields))
    assert verdict["verdict"] == "PASS", verdict


def test_single_value_payload_does_not_count_as_identity():
    """A payload reduced to one stray value among many fields is not
    identity metadata."""
    fields = ["name", "object_id", "ra", "dec"]
    payload = [None, "hd-1", None, None]
    results = _passing_results()
    results["hover"] = _probe(customdata=payload)
    verdict = judge(results, _expectation(fields=fields))
    assert verdict["verdict"] == "FAIL"
    assert any("identity payload" in f for f in verdict["failures"])


def test_neighbor_outside_visible_geometry_fails():
    results = _passing_results()
    results["hover"] = _probe(match="neighbor", distance=30.0, radius=6.0)
    verdict = judge(results, _expectation())
    assert verdict["verdict"] == "FAIL"
    assert any("visible geometry" in f for f in verdict["failures"])


def test_neighbor_inside_geometry_passes():
    results = _passing_results()
    results["hover"] = _probe(match="neighbor", distance=9.0, radius=6.0)
    assert judge(results, _expectation())["verdict"] == "PASS"


def test_no_pick_scene_requires_no_pickable_contract():
    """A scene the manifest says is interactive but that emits zero events
    and zero pick surfaces must FAIL - zero picks cannot self-certify."""
    results = _passing_results()
    results["counts"].update(pickTraces=0, gridEntries=0)
    results.pop("hover")
    results.pop("click")
    results.pop("hover_post_pan")
    results.pop("click_post_pan")
    results.pop("click_post_zoom")
    results.pop("hover_post_resize")
    verdict = judge(results, _expectation())
    assert verdict["verdict"] == "FAIL"


def test_scene_expectation_from_manifest():
    manifest = {
        "layers": [
            {"id": "a", "interaction": "hover", "hover_fields": ["name", "object_id"]},
            {"id": "b", "interaction": "none"},
            {"id": "c", "interaction": "click", "hover_fields": ["name"]},
        ]
    }
    exp = scene_expectation(manifest)
    assert exp["expected_pickable"]
    assert exp["identity_fields"] == ["name", "object_id"]
    assert exp["interactive_layers"] == 2
    assert exp["layers"] == 3


def test_scene_expectation_empty_manifest_is_not_pickable():
    exp = scene_expectation({"layers": []})
    assert not exp["expected_pickable"]
    assert exp["identity_fields"] == []


def _complete_diffs():
    return {
        "cairo": {"max_channel_diff": 12, "pct_pixels_gt30": 0.4},
        "chrome": {"max_channel_diff": 9, "pct_pixels_gt30": 0.2},
    }


def test_legacy_pass_is_not_goal_b_pass():
    render = judge(_passing_results(), _expectation())
    legacy = evidence_status(
        reference_present=True,
        reference_text={"match": True, "mismatched": 0},
        diffs=_complete_diffs(),
    )
    assert render["verdict"] == "PASS"
    result = merge_verdict(render, legacy)
    assert result["verdict"] == "UNVERIFIED"
    assert "source_transformed_states" in result["goal_b_evidence"]["missing"]


def test_merge_verdict_legacy_pass_remains_unverified():
    """Historical initial evidence is still a useful render diagnostic."""
    render = judge(_passing_results(), _expectation())
    evidence = evidence_status(
        reference_present=True,
        reference_text={"match": True, "mismatched": 0},
        diffs=_complete_diffs(),
    )
    verdict = merge_verdict(render, evidence)
    assert verdict["verdict"] == "UNVERIFIED"
    assert verdict["checks"]["render"] == "PASS"
    assert verdict["visual_acceptance"]["status"] == "not_evaluable"


@pytest.mark.parametrize(
    "reference_present,reference_text,diffs,missing_fragment",
    [
        (False, None, _complete_diffs(), "native_svg_reference"),
        (
            True,
            None,
            {"cairo": None, "chrome": _complete_diffs()["chrome"]},
            "cairo_diff",
        ),
        (
            True,
            None,
            {
                "cairo": {"error": "cairosvg blew up"},
                "chrome": _complete_diffs()["chrome"],
            },
            "cairo_diff",
        ),
        (
            True,
            None,
            {
                "cairo": {"size_mismatch": [(400, 300), (401, 300)]},
                "chrome": _complete_diffs()["chrome"],
            },
            "cairo_diff",
        ),
        (
            True,
            {"match": False, "mismatched": 3},
            _complete_diffs(),
            "reference_text_mismatch",
        ),
    ],
    ids=[
        "no-svg",
        "missing-cairo",
        "cairo-error",
        "size-mismatch",
        "garbled-reference-text",
    ],
)
def test_missing_or_failed_evidence_blocks_pass(
    reference_present, reference_text, diffs, missing_fragment
):
    render = judge(_passing_results(), _expectation())
    assert render["verdict"] == "PASS"
    evidence = evidence_status(
        reference_present=reference_present,
        reference_text=reference_text,
        diffs=diffs,
    )
    assert not evidence["complete"]
    verdict = merge_verdict(render, evidence)
    assert verdict["verdict"] == "UNVERIFIED"
    assert verdict["visual_acceptance"]["status"] == "not_evaluable"
    combined = evidence["missing"] + evidence["failed"]
    assert any(missing_fragment in item for item in combined)


def test_render_failures_stay_fail_regardless_of_evidence():
    render = judge(_passing_results(), _expectation())
    render = dict(render, verdict="FAIL", failures=["boom"])
    evidence = evidence_status(
        reference_present=True, reference_text=None, diffs=_complete_diffs()
    )
    verdict = merge_verdict(render, evidence)
    assert verdict["verdict"] == "FAIL"
    assert verdict["visual_acceptance"]["status"] == "blocked_by_failures"
    assert verdict["checks"]["failures"] == ["boom"]


def test_skipped_channel_is_explicitly_recorded_not_missing():
    evidence = evidence_status(
        reference_present=True,
        reference_text=None,
        diffs={"cairo": _complete_diffs()["cairo"], "chrome": "skipped"},
    )
    assert evidence["complete"]
    assert evidence["skipped"] == ["chrome_diff"]


def _receipt(tmp_path, name, body, pixel_size=None):
    """Mimic the later harness's file validation, using real local bytes."""
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    actual = path.read_bytes()
    if pixel_size is not None:
        assert actual.startswith(b"\x89PNG\r\n\x1a\n")
        assert tuple(pixel_size) == struct.unpack(">II", actual[16:24])
    return {
        "relative_path": name,
        "sha256": hashlib.sha256(actual).hexdigest(),
        "byte_length": len(actual),
        "pixel_size": pixel_size,
        "validated": True,
    }


def _png_bytes(width, height):
    def chunk(kind, body):
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\0" + b"\0\0\0" * width) * height))
        + chunk(b"IEND", b"")
    )


_STATES = (
    "initial",
    "pan",
    "wheel_zoom",
    "reset",
    "viewport_resize_fixed",
    "figure_resize_api",
    "resize_pan",
    "final_reset",
)


def _physical(kind, xy=(12, 14)):
    return {
        "type": kind,
        "is_trusted": True,
        "timestamp": 1.5,
        "clientX": xy[0],
        "clientY": xy[1],
    }


def _complete_transformed(tmp_path, *, dpr=1, transport="inline", ordinal=0):
    receipt = lambda name, body: _receipt(tmp_path, name, body)
    source_rows = [
        {
            "object_id": 0,
            "row": row,
            "nullable": None,
            "flag": False,
            "nested": {"labels": ["Sirius", row]},
        }
        for row in range(2)
    ]
    source_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="30">'
        b'<circle cx="12" cy="14" r="2"/><circle cx="20" cy="20" r="2"/>'
        b'<text x="1" y="8" font-family="Fixture">Sirius</text></svg>'
    )
    font = receipt("font.woff2", b"opaque local font response body fixture")
    bound = {
        "source_svg": receipt("source.svg", source_svg),
        "source_snapshot": receipt(
            "source.json",
            json.dumps(
                {
                    "rows": source_rows,
                    "fonts": [{"family": "Fixture", "sha256": font["sha256"]}],
                }
            ).encode(),
        ),
        "html": receipt("candidate.html", b"<!doctype html>"),
    }
    cells = []
    for state in _STATES:
        resized = state in ("figure_resize_api", "resize_pan", "final_reset")
        size = [50, 40] if resized else [40, 30]
        artifacts = copy.deepcopy(bound)
        artifacts.update(
            {
                "reference_svg": receipt(f"{state}/reference.svg", source_svg),
                "reference_sidecar": receipt(f"{state}/reference.json", b"{}"),
            }
        )
        pixels = [dimension * dpr for dimension in size]
        for role in ("source", "reference", "candidate", "diff"):
            artifacts[role] = _receipt(
                tmp_path, f"{state}/{role}.png", _png_bytes(*pixels), pixels
            )
        gestures = {
            "pan": ("pointermove", "pointerdown", "pointerup"),
            "resize_pan": ("mousemove", "mousedown", "mouseup"),
            "wheel_zoom": ("wheel",),
            "reset": ("dblclick", "mousedown", "mouseup"),
            "final_reset": ("dblclick", "pointerdown", "pointerup"),
        }.get(state, ())
        identities = []
        for row, xy in enumerate(((12, 14), (20, 20))):
            for kind in ("hover", "click"):
                metadata = copy.deepcopy(source_rows[row])
                identities.append(
                    {
                        "source_route": f"root/rows/{row}",
                        "source_metadata_ordinal": 0,
                        "source_row_ordinal": row,
                        "expected_metadata": metadata,
                        "observed_metadata": copy.deepcopy(metadata),
                        "expected_css": list(xy),
                        "match": "exact",
                        "physical_events": [
                            _physical(event, xy)
                            for event in (
                                ("pointermove",)
                                if kind == "hover"
                                else ("pointerdown", "pointerup")
                            )
                        ],
                        "observed_event": {"type": kind, "trusted": True},
                    }
                )
        evidence = [bound["source_snapshot"]]
        capability = {"surface": "html"}
        for name in (
            "navigation",
            "hover",
            "click",
            "selection",
            "figure_resize_api",
            "viewport_resize_fixed",
        ):
            capability[name] = {
                "status": "unsupported" if name == "selection" else "supported",
                "reason": "no source selection API" if name == "selection" else "",
                "evidence": copy.deepcopy(evidence),
            }
        cells.append(
            {
                "key": ("fixture.py", ordinal, transport, dpr, state),
                "source_svg_sha256": bound["source_svg"]["sha256"],
                "source_snapshot_sha256": bound["source_snapshot"]["sha256"],
                "html_sha256": bound["html"]["sha256"],
                "reference_artifact_sha256": artifacts["reference_svg"]["sha256"],
                "observation": {
                    "x_range": (
                        [1, 9]
                        if state in ("pan", "resize_pan")
                        else [2, 8]
                        if state == "wheel_zoom"
                        else [0, 10]
                    ),
                    "y_range": [-5, 5],
                    "layout_css": dict(zip(("width", "height"), size)),
                    "figure_box": {"x": 0, "y": 0, "width": size[0], "height": size[1]},
                    "interaction_box": {
                        "x": 2,
                        "y": 2,
                        "width": size[0] - 4,
                        "height": size[1] - 4,
                    },
                    "viewport_css": [800, 600],
                    "scroll_css": [0, 0],
                    "operation_start": 1,
                    "afterplot": 2,
                    "stable_at": 3,
                },
                "operation": {
                    "name": state,
                    "start": 1,
                    "end": 2,
                    "physical_events": [_physical(kind) for kind in gestures],
                    "plotly_events": [{"type": "plotly_doubleclick", "timestamp": 1.7}]
                    if state in ("reset", "final_reset")
                    else [],
                    "requested_css": size if state == "figure_resize_api" else None,
                },
                "frame": {
                    "canvas_css": size,
                    "figure_clip_css": [0, 0, *size],
                    "dpr": dpr,
                    "paper_policy_id": "integer-fixture-v1",
                    "axes_box_source_css": [2, 2, size[0] - 4, size[1] - 4],
                    "axes_box_observed_css": [2, 2, size[0] - 4, size[1] - 4],
                    "padding_css": [0, 0, 0, 0],
                },
                "artifacts": artifacts,
                "crops": {
                    "markers": {
                        "status": "present",
                        "source_routes": ["root/rows/0", "root/rows/1"],
                        **{
                            role: artifacts[role]
                            for role in ("candidate", "reference", "diff")
                        },
                    }
                },
                "identity": identities,
                "resources": [
                    {
                        "side": side,
                        "url": "https://fixture.invalid/font.woff2",
                        "body_source": "network-font",
                        "status": 200,
                        "sha256": font["sha256"],
                        "byte_length": font["byte_length"],
                        "body_path": font["relative_path"],
                        "integrity_declared": None,
                        "integrity_match": True,
                        "request_failure": None,
                    }
                    for side in ("candidate", "reference")
                ],
                "fonts": [
                    {
                        "family": "Fixture",
                        "weight": 400,
                        "style": "normal",
                        "source_sha256": font["sha256"],
                        "resource_sha256": font["sha256"],
                        "loaded": True,
                        "reference_url": "https://fixture.invalid/font.woff2",
                        "candidate_url": "https://fixture.invalid/font.woff2",
                        "candidate_sha256": font["sha256"],
                        "candidate_loaded": True,
                    }
                ],
                "capability": capability,
                "error": None,
            }
        )
    inventory = hashlib.sha256(b"local dynamic inventory").hexdigest()
    records = {"inventory_sha256": inventory, "scope_kind": "local", "cells": cells}
    return records, tuple(cell["key"] for cell in cells), inventory


def _transformed(records, required, inventory):
    return judge_module.transformed_evidence_status(
        records, required, inventory_sha256=inventory
    )


def test_complete_local_matrix_only_marks_human_review_pending(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    status = _transformed(records, required, inventory)
    assert status["scope_complete"] is True, status
    assert status["goal_b_complete"] is False
    render = judge(_passing_results(), _expectation())
    legacy = evidence_status(
        reference_present=True, reference_text=None, diffs=_complete_diffs()
    )
    merged = merge_verdict(render, legacy, transformed_evidence=status)
    assert merged["verdict"] == "UNVERIFIED"
    assert merged["checks"]["render"] == "PASS"
    assert merged["visual_acceptance"]["status"] == "pending_human_review"


@pytest.mark.parametrize("fault", [
    "legacy", "substitute", "unloaded", "wrong-resource", "duplicate",
    "file-fallback", "later-file-fallback", "conflicting-body", "changed-variant",
])
def test_transformed_font_requires_both_sides_and_exact_variant(tmp_path, fault):
    records, required, inventory = _complete_transformed(tmp_path)
    cell = records["cells"][0]
    font = cell["fonts"][0]
    if fault == "legacy":
        font.pop("candidate_sha256")
    elif fault == "substitute":
        cell["resources"][0]["sha256"] = font["candidate_sha256"] = "0" * 64
    elif fault == "unloaded":
        font["candidate_loaded"] = False
    elif fault == "wrong-resource":
        font["candidate_url"] += "?unobserved"
    elif fault == "file-fallback":
        cell["resources"][0]["body_source"] = "served-file after body() error"
    elif fault == "later-file-fallback":
        cell["resources"].append({
            **cell["resources"][0], "body_source": "served-file after body() error",
        })
    elif fault == "conflicting-body":
        cell["resources"].append({**cell["resources"][0], "sha256": "0" * 64})
    elif fault == "changed-variant":
        font["weight"] = 600
    else:
        cell["fonts"].append(dict(font))
    result = _transformed(records, required, inventory)
    assert not result["scope_complete"], result
    assert "font" in str(result["failed"]).lower()


def test_initial_only_is_unverified_for_source_transformed_contract(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    records["cells"] = records["cells"][:1]
    status = _transformed(records, required, inventory)
    assert not status["scope_complete"]
    assert not status["failed"], status
    for state in _STATES[1:]:
        assert any(state in item for item in status["missing"])
    assert not any("initial" in item for item in status["missing"])
    merged = merge_verdict(
        judge(_passing_results(), _expectation()),
        {"complete": True},
        transformed_evidence=status,
    )
    assert merged["verdict"] == "UNVERIFIED"


@pytest.mark.parametrize("state", _STATES)
def test_every_required_state_is_needed(tmp_path, state):
    records, required, inventory = _complete_transformed(tmp_path)
    records["cells"] = [cell for cell in records["cells"] if cell["key"][-1] != state]
    status = _transformed(records, required, inventory)
    assert not status["scope_complete"]
    assert any(state in item for item in status["missing"])


@pytest.mark.parametrize(
    "role",
    (
        "source_svg",
        "source_snapshot",
        "html",
        "reference_svg",
        "reference_sidecar",
        "source",
        "reference",
        "candidate",
        "diff",
    ),
)
def test_each_artifact_role_is_required(tmp_path, role):
    records, required, inventory = _complete_transformed(tmp_path)
    del records["cells"][0]["artifacts"][role]
    assert not _transformed(records, required, inventory)["scope_complete"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c["artifacts"]["candidate"].update(validated=1),
        lambda c: c["artifacts"]["candidate"].update(byte_length=True),
        lambda c: c["artifacts"]["candidate"].update(sha256="F" * 64),
        lambda c: c["artifacts"]["candidate"].update(relative_path="../outside.png"),
        lambda c: c["artifacts"]["candidate"].update(relative_path="https://invalid/a"),
        lambda c: c["artifacts"]["candidate"].update(pixel_size=[41, 30]),
        lambda c: c["artifacts"]["candidate"].clear(),
        lambda c: c.update(source_svg_sha256="0" * 64),
        lambda c: c.update(html_sha256="0" * 64),
        lambda c: c.update(reference_artifact_sha256="0" * 64),
        lambda c: c["observation"].update(x_range=[0, float("nan")]),
        lambda c: c["observation"].update(y_range=[5, -5]),
        lambda c: c["observation"]["layout_css"].update(width=41),
        lambda c: c["observation"].update(stable_at=0),
        lambda c: c["frame"].update(dpr=2),
        lambda c: c["frame"].update(paper_policy_id="guessed"),
        lambda c: c["frame"].update(padding_css=[-1, 0, 0, 0]),
        lambda c: c["frame"].update(axes_box_observed_css=[3, 2, 36, 26]),
        lambda c: c.update(crops={}),
        lambda c: c["crops"]["markers"].pop("diff"),
        lambda c: c["crops"]["markers"].update(status="source_blocked"),
        lambda c: c.update(fonts=[]),
        lambda c: c["fonts"][0].update(source_sha256="0" * 64),
        lambda c: c["fonts"][0].update(loaded=1),
        lambda c: c["resources"][1].update(sha256="0" * 64),
        lambda c: c["resources"][1].update(request_failure="timeout"),
        lambda c: c["resources"][1].update(
            integrity_declared="sha256-test", integrity_match=False
        ),
        lambda c: c["resources"].pop(),
        lambda c: c["capability"]["hover"].update(status="unknown"),
        lambda c: c["capability"]["navigation"].update(
            status="unsupported", reason="no nav"
        ),
        lambda c: c["capability"]["selection"].update(reason=""),
        lambda c: c["capability"]["selection"].update(status="supported"),
        lambda c: c["identity"][0]["observed_metadata"].update(object_id=False),
        lambda c: c["identity"][0]["observed_metadata"].update(nullable=0),
        lambda c: c["identity"][0]["observed_metadata"].pop("row"),
        lambda c: c["identity"][0]["observed_metadata"].update(extra="unexpected"),
        lambda c: c["identity"][0].update(match="neighbor"),
        lambda c: c["identity"][0].update(source_row_ordinal=True),
        lambda c: c["identity"][0]["physical_events"][0].update(is_trusted=False),
        lambda c: c["identity"][0]["physical_events"][0].update(clientX=15),
        lambda c: c["identity"][0]["observed_event"].update(trusted=1),
        lambda c: c["identity"].pop(),
        lambda c: c["identity"].__delitem__(slice(2, 4)),
        lambda c: c.update(
            error={
                "kind": "reference_blocked",
                "source_hash": c["source_svg_sha256"],
                "route": "root",
                "reason": "source geometry unsupported",
            }
        ),
    ],
    ids=lambda mutate: str(mutate.__code__.co_firstlineno),
)
def test_malformed_cell_cannot_complete_valid_matrix(tmp_path, mutate):
    records, required, inventory = _complete_transformed(tmp_path)
    assert _transformed(records, required, inventory)["scope_complete"]
    mutate(records["cells"][0])
    status = _transformed(records, required, inventory)
    assert not status["scope_complete"], status
    assert status["failed"], status


@pytest.mark.parametrize("state", _STATES[1:])
def test_state_operation_cannot_be_a_relabelled_initial_frame(tmp_path, state):
    records, required, inventory = _complete_transformed(tmp_path)
    cell = next(cell for cell in records["cells"] if cell["key"][-1] == state)
    if state == "viewport_resize_fixed":
        cell["frame"]["canvas_css"][0] += 1
    elif state == "figure_resize_api":
        cell["operation"]["requested_css"] = None
    else:
        cell["operation"]["physical_events"] = []
    assert not _transformed(records, required, inventory)["scope_complete"]


@pytest.mark.parametrize(
    "mutation", ("duplicate", "unmatched", "inventory", "scope", "hash-consistency")
)
def test_scope_and_bindings_fail_closed(tmp_path, mutation):
    records, required, inventory = _complete_transformed(tmp_path)
    if mutation == "duplicate":
        records["cells"].append(copy.deepcopy(records["cells"][0]))
    elif mutation == "unmatched":
        records["cells"][0]["key"] = ("fixture.py", 99, "inline", 1, "initial")
    elif mutation == "inventory":
        records["inventory_sha256"] = "0" * 64
    elif mutation == "scope":
        records["scope_kind"] = "global"
    else:
        cell = records["cells"][1]
        cell["source_svg_sha256"] = "0" * 64
        cell["artifacts"]["source_svg"]["sha256"] = "0" * 64
    assert not _transformed(records, required, inventory)["scope_complete"]


def test_required_scope_is_dynamic_and_order_independent(tmp_path):
    first, required, inventory = _complete_transformed(tmp_path / "one", dpr=2)
    second, more, _ = _complete_transformed(
        tmp_path / "two", ordinal=5, transport="sidecar"
    )
    first["cells"].extend(second["cells"])
    first["cells"].reverse()
    status = _transformed(first, required + more, inventory)
    assert status["scope_complete"], status


def test_complete_proof_cannot_override_renderer_failure(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    status = _transformed(records, required, inventory)
    result = merge_verdict(
        {"verdict": "FAIL", "failures": ["paint failed"]},
        {"complete": True},
        transformed_evidence=status,
    )
    assert result["verdict"] == "FAIL"
    assert result["visual_acceptance"]["status"] == "blocked_by_failures"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c["artifacts"].update(source_svg=["wrong type"]),
        lambda c: c["identity"][0].update(observed_event=["wrong type"]),
        lambda c: c["capability"].update(selection=["wrong type"]),
        lambda c: c["frame"].update(canvas_css=[10**1000, 30]),
        lambda c: c["observation"].update(x_range=[0, 10**1000]),
        lambda c: c["identity"][0].update(
            expected_metadata={"object_id": float("inf")}
        ),
        lambda c: c["identity"][0].update(physical_events=[None]),
        lambda c: c["crops"].update(markers=[]),
        lambda c: c["resources"].append(None),
    ],
    ids=lambda mutate: str(mutate.__code__.co_firstlineno),
)
def test_malformed_nested_types_return_unverified_not_exceptions(tmp_path, mutate):
    records, required, inventory = _complete_transformed(tmp_path)
    mutate(records["cells"][0])
    assert not _transformed(records, required, inventory)["scope_complete"]


@pytest.mark.parametrize(
    "records,required,inventory",
    [
        (None, (), "0" * 64),
        ({}, [], "0" * 64),
        (
            {"inventory_sha256": "0" * 64, "scope_kind": "local", "cells": [None]},
            (("fixture", True, "inline", 1, "initial"),),
            "0" * 64,
        ),
    ],
)
def test_malformed_scope_is_unverified(records, required, inventory):
    assert not _transformed(records, required, inventory)["scope_complete"]


def test_horizon_v3_requires_both_pinned_ground_negatives_without_dropping_positives(tmp_path):
    records, _, inventory = _complete_transformed(tmp_path)

    def negative(target_id, route):
        point = [12, 14]
        return {"target_id": target_id, "source_route": route,
                "hit_stack": [[1, 1, 16], route], "point": point,
                "hover": {"emitted": [], "physical": [_physical("pointermove", point)]},
                "click": {"emitted": [], "physical": [_physical("pointerdown", point), _physical("pointerup", point)]}}

    for cell in records["cells"]:
        cell["key"] = ("examples/horizon_gradient.py", *cell["key"][1:])
        cell["ground_occlusion"] = negative("m:83", [1, 1, 5, 0])
    required = tuple(cell["key"] for cell in records["cells"])
    # Historical v2 receipts had no selector declaration and only M83.
    assert _transformed(records, required, inventory)["scope_complete"]
    records["identity_selector"] = "bounded-stratified-v2"
    assert _transformed(records, required, inventory)["scope_complete"]
    records["identity_selector"] = "bounded-stratified-v3"
    assert not _transformed(records, required, inventory)["scope_complete"]
    for cell in records["cells"]:
        cell["ground_star_occlusion"] = negative("hip:93015", [1, 1, 10, 658])
    assert _transformed(records, required, inventory)["scope_complete"]
    for mutate in (
        lambda p: p.update(target_id="hip:other"),
        lambda p: p.update(source_route=[1, 1, 10, 659]),
        lambda p: p.update(hit_stack=list(reversed(p["hit_stack"]))),
        lambda p: p["hover"]["physical"][0].update(is_trusted=False),
        lambda p: p["click"]["physical"].pop(),
        lambda p: p["click"]["emitted"].append({"type": "hover", "metadata": {"object_id": "hip:93015"}}),
    ):
        altered = copy.deepcopy(records)
        mutate(altered["cells"][0]["ground_star_occlusion"])
        assert not _transformed(altered, required, inventory)["scope_complete"]
    altered = copy.deepcopy(records)
    altered["cells"][0]["identity"].clear()
    assert not _transformed(altered, required, inventory)["scope_complete"]


def test_marker_gestures_require_complete_trusted_source_bound_pair(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    records["selection_contract"] = "source-marker-gestures-v1"
    for cell in records["cells"]:
        cell["capability"]["selection"].update(status="supported", source_markers=2)
        for shape, path in [
            ("box", [(9, 11), (12, 14), (15, 17)]),
            ("lasso", [(9, 14), (12, 11), (15, 14), (12, 17)]),
        ]:
            p = copy.deepcopy(cell["identity"][0])
            p["metadata_source"] = "manifest-hover-fields"
            p["observed_event"].update(type="selection", shape=shape, count=1, xy=[12, 16], source_row=0)
            p["source_xy"] = [12, 16]
            p["selected_expected_rows"] = [copy.deepcopy(p["expected_metadata"])]
            p["selected_observed_rows"] = copy.deepcopy(p["selected_expected_rows"])
            p["physical_events"] = [
                dict(_physical(kind, pt), shiftKey=shape == "box", altKey=shape == "lasso")
                for kind, pt in zip(["pointerdown", *["pointermove"]*(len(path)-2), "pointerup"], path)
            ]
            cell["identity"].append(p)
    assert _transformed(records, required, inventory)["scope_complete"]
    for mutate in [
        lambda p: p["observed_event"].update(source_row=1),
        lambda p: p["observed_event"].update(shape="box"),
        lambda p: p["observed_event"].update(xy=[11, 16]),
        lambda p: p["observed_event"].update(trusted=False),
        lambda p: p["selected_observed_rows"][0].update(object_id=False),
        lambda p: p["physical_events"][1].update(altKey=False),
        lambda p: p.update(expected_css=[6, 7]),
    ]:
        altered = copy.deepcopy(records)
        mutate(altered["cells"][0]["identity"][-1])
        assert not _transformed(altered, required, inventory)["scope_complete"]
    altered = copy.deepcopy(records)
    altered.pop("selection_contract")
    assert not _transformed(altered, required, inventory)["scope_complete"]
    altered = copy.deepcopy(records)
    altered["cells"][0]["capability"]["selection"].update(
        status="not_applicable", source_markers=0, reason="no markers"
    )
    del altered["cells"][0]["identity"][-2:]
    assert not _transformed(altered, required, inventory)["scope_complete"]
    records["cells"][0]["identity"].pop()
    assert not _transformed(records, required, inventory)["scope_complete"]


def test_supported_selection_requires_exact_typed_rows_and_trusted_drag(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    for cell in records["cells"]:
        cell["capability"]["selection"]["status"] = "supported"
        probe = copy.deepcopy(cell["identity"][0])
        probe["observed_event"]["type"] = "selection"
        probe["physical_events"] = [
            _physical("pointerdown", (10, 10)),
            _physical("pointermove", (20, 20)),
            _physical("pointerup", (30, 30)),
        ]
        probe["selected_expected_rows"] = [copy.deepcopy(probe["expected_metadata"])]
        probe["selected_observed_rows"] = copy.deepcopy(probe["selected_expected_rows"])
        cell["identity"].append(probe)
    assert _transformed(records, required, inventory)["scope_complete"]
    records["cells"][0]["identity"][-1]["selected_observed_rows"][0]["object_id"] = (
        False
    )
    assert not _transformed(records, required, inventory)["scope_complete"]


def test_source_absence_needs_snapshot_backed_font_and_identity_categories(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    empty_snapshot = _receipt(tmp_path, "empty-source.json", b'{"rows":[],"fonts":[]}')
    empty_svg = _receipt(
        tmp_path, "empty-source.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>'
    )
    for cell in records["cells"]:
        cell["artifacts"]["source_snapshot"] = copy.deepcopy(empty_snapshot)
        cell["source_snapshot_sha256"] = empty_snapshot["sha256"]
        cell["artifacts"]["source_svg"] = copy.deepcopy(empty_svg)
        cell["source_svg_sha256"] = empty_svg["sha256"]
        cell["crops"] = {}
        for category in ("fonts", "identity", "markers"):
            cell["crops"][category] = {
                "status": "source_absent",
                "reason": f"source has no {category}",
                "evidence": copy.deepcopy(cell["artifacts"]["source_snapshot"]),
            }
        cell["fonts"] = []
        cell["identity"] = []
        for kind in ("hover", "click"):
            cell["capability"][kind].update(
                status="not_applicable", reason="no source targets"
            )
        for name, claim in cell["capability"].items():
            if name != "surface":
                claim["evidence"] = [copy.deepcopy(empty_snapshot)]
    assert _transformed(records, required, inventory)["scope_complete"]
    records["cells"][0]["crops"]["identity"]["evidence"]["sha256"] = "0" * 64
    assert not _transformed(records, required, inventory)["scope_complete"]


def test_hover_click_cannot_disagree_about_the_same_source_row(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    click = records["cells"][0]["identity"][1]
    click["expected_metadata"]["object_id"] = "wrong isolated identity"
    click["observed_metadata"] = copy.deepcopy(click["expected_metadata"])
    assert not _transformed(records, required, inventory)["scope_complete"]


@pytest.mark.parametrize(
    "status",
    [
        None,
        [],
        True,
        {"scope_complete": "yes"},
        {"scope_complete": True, "failed": ["bad"]},
    ],
)
def test_merge_does_not_promote_malformed_status_to_human_review(status):
    result = merge_verdict(
        {"verdict": "PASS"}, {"complete": True}, transformed_evidence=status
    )
    assert result["verdict"] == "UNVERIFIED"
    assert result["visual_acceptance"]["status"] == "not_evaluable"


@pytest.mark.parametrize("mutation", ("untrusted", "no-event", "stationary", "no-move"))
def test_selection_needs_a_real_trusted_drag_and_selection_event(tmp_path, mutation):
    records, required, inventory = _complete_transformed(tmp_path)
    cell = records["cells"][0]
    cell["capability"]["selection"]["status"] = "supported"
    probe = copy.deepcopy(cell["identity"][0])
    probe["observed_event"]["type"] = "selection"
    probe["physical_events"] = [
        _physical("pointerdown", (10, 10)),
        _physical("pointermove", (20, 20)),
        _physical("pointerup", (30, 30)),
    ]
    probe["selected_expected_rows"] = [copy.deepcopy(probe["expected_metadata"])]
    probe["selected_observed_rows"] = copy.deepcopy(probe["selected_expected_rows"])
    cell["identity"].append(probe)
    assert _transformed(records, required, inventory)["scope_complete"]
    if mutation == "untrusted":
        probe["physical_events"][0]["is_trusted"] = False
    elif mutation == "no-event":
        probe["observed_event"] = None
    elif mutation == "stationary":
        for event in probe["physical_events"]:
            event.update(clientX=10, clientY=10)
    else:
        del probe["physical_events"][1]
    assert not _transformed(records, required, inventory)["scope_complete"]


def test_explicit_partial_scope_is_reported_without_global_completion(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    records["cells"] = records["cells"][:1]
    partial = required[:1]
    status = _transformed(records, partial, inventory)
    assert status["scope_complete"] is True
    assert status["required_cells"] == partial
    assert status["scope_kind"] == "local"
    assert status["goal_b_complete"] is False
    assert (
        merge_verdict(
            {"verdict": "PASS"}, {"complete": True}, transformed_evidence=status
        )["verdict"]
        == "UNVERIFIED"
    )


def _fractional_transformed(tmp_path, target):
    records, required, inventory = _complete_transformed(tmp_path)
    raw = [734.543225, 503.536562]
    initial = [math.ceil(value) for value in raw]
    source_svg = _receipt(
        tmp_path,
        "fractional-source.svg",
        b'<svg xmlns="http://www.w3.org/2000/svg" width="734.543225" height="503.536562">'
        b'<circle cx="12" cy="14" r="2"/><circle cx="20" cy="20" r="2"/>'
        b'<text x="1" y="8" font-family="Fixture">Sirius</text></svg>',
    )
    snapshot_body = json.loads((tmp_path / "source.json").read_text())
    snapshot_body["intrinsic_css"] = raw
    snapshot = _receipt(
        tmp_path, "fractional-source.json", json.dumps(snapshot_body).encode()
    )
    for cell in records["cells"]:
        state = cell["key"][-1]
        resized = state in ("figure_resize_api", "resize_pan", "final_reset")
        actual = list(target) if resized else initial
        clip = list(target) if resized else raw
        canvas = [max(initial[index], actual[index]) for index in range(2)]
        cell["artifacts"].update(
            source_svg=copy.deepcopy(source_svg),
            source_snapshot=copy.deepcopy(snapshot),
        )
        cell.update(
            source_svg_sha256=source_svg["sha256"],
            source_snapshot_sha256=snapshot["sha256"],
        )
        for role in ("source", "reference", "candidate", "diff"):
            cell["artifacts"][role] = _receipt(
                tmp_path, f"fractional/{state}/{role}.png", _png_bytes(*canvas), canvas
            )
        cell["frame"].update(
            canvas_css=canvas,
            figure_clip_css=[0, 0, *clip],
            padding_css=[0, canvas[0] - clip[0], canvas[1] - clip[1], 0],
            paper_policy_id="raw-figure-target-v1" if resized else "raw-initial-v1",
            axes_box_source_css=[2, 2, clip[0] - 4, clip[1] - 4],
            axes_box_observed_css=[2, 2, clip[0] - 4, clip[1] - 4],
        )
        cell["observation"]["layout_css"] = dict(zip(("width", "height"), actual))
        cell["observation"]["figure_box"].update(width=actual[0], height=actual[1])
        cell["observation"]["interaction_box"].update(
            width=clip[0] - 4, height=clip[1] - 4
        )
        cell["operation"]["requested_css"] = (
            actual if state == "figure_resize_api" else None
        )
        for name, claim in cell["capability"].items():
            if name != "surface":
                claim["evidence"] = [copy.deepcopy(snapshot)]
    return records, required, inventory


@pytest.mark.parametrize("target", ([919, 378], [600, 700], [600, 400]))
def test_common_padded_canvas_is_distinct_from_actual_figure_size(tmp_path, target):
    records, required, inventory = _fractional_transformed(tmp_path, target)
    status = _transformed(records, required, inventory)
    assert status["scope_complete"], status
    initial = records["cells"][0]
    assert initial["frame"]["figure_clip_css"][2:] != list(
        initial["observation"]["layout_css"].values()
    )
    resized = next(
        cell for cell in records["cells"] if cell["key"][-1] == "figure_resize_api"
    )
    assert resized["frame"]["canvas_css"] != target


@pytest.mark.parametrize("mutation", ("figure", "layout", "request", "clip", "padding"))
def test_padded_canvas_does_not_hide_stale_actual_geometry(tmp_path, mutation):
    records, required, inventory = _fractional_transformed(tmp_path, [919, 378])
    assert _transformed(records, required, inventory)["scope_complete"]
    cell = next(
        cell for cell in records["cells"] if cell["key"][-1] == "figure_resize_api"
    )
    if mutation == "figure":
        cell["observation"]["figure_box"]["height"] = 504
    elif mutation == "layout":
        cell["observation"]["layout_css"]["height"] = 504
    elif mutation == "request":
        cell["operation"]["requested_css"] = [919, 504]
    elif mutation == "clip":
        cell["frame"]["figure_clip_css"][2] = 920
    else:
        cell["frame"]["padding_css"] = [0, 0, 0, 0]
    assert not _transformed(records, required, inventory)["scope_complete"]


def test_api_promise_may_finish_after_afterplot_observation(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    cell = next(
        cell for cell in records["cells"] if cell["key"][-1] == "figure_resize_api"
    )
    cell["operation"]["end"] = 2.5
    assert cell["observation"]["afterplot"] < 2.5 < cell["observation"]["stable_at"]
    assert _transformed(records, required, inventory)["scope_complete"]


def test_selection_only_probes_cannot_replace_present_target_hover_and_click(tmp_path):
    records, required, inventory = _complete_transformed(tmp_path)
    for cell in records["cells"]:
        cell["capability"]["selection"]["status"] = "supported"
        probe = copy.deepcopy(cell["identity"][0])
        probe["observed_event"]["type"] = "selection"
        probe["physical_events"] = [
            _physical("pointerdown", (10, 10)),
            _physical("pointermove", (20, 20)),
            _physical("pointerup", (30, 30)),
        ]
        probe["selected_expected_rows"] = [copy.deepcopy(probe["expected_metadata"])]
        probe["selected_observed_rows"] = copy.deepcopy(probe["selected_expected_rows"])
        cell["identity"] = [probe]
    assert not _transformed(records, required, inventory)["scope_complete"]


@pytest.mark.parametrize("field", ("padding_css", "layout_css"))
def test_oversized_geometry_returns_incomplete_evidence_without_raising(
    tmp_path, field
):
    records, required, inventory = _complete_transformed(tmp_path)
    assert _transformed(records, required, inventory)["scope_complete"]
    cell = records["cells"][0]
    if field == "padding_css":
        cell["frame"]["padding_css"] = [10**1000, 0, 0, 0]
    else:
        cell["observation"]["layout_css"]["width"] = 10**1000
    status = _transformed(records, required, inventory)
    assert status["scope_complete"] is False
    assert status["failed"]
    result = merge_verdict(
        {"verdict": "PASS"}, {"complete": True}, transformed_evidence=status
    )
    assert result["verdict"] == "UNVERIFIED"
