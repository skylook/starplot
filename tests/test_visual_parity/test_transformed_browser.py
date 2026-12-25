"""H3 tests: catalog-free public API fixture eight-state physical browser verification.

Covers all contract §9 nodeids:
- 14 no-Chrome unit tests exercising driver rules R1-R4, receipt construction,
  shielded-origin rejection, resize-target validation, padding conversion,
  source-only identity expectation, and untrusted-event filtering.
- 5 real-Chrome end-to-end tests gated by ``STARPLOT_H3_BROWSER=1`` covering
  DPR 1 and DPR 2 across all 8 states, physical reset on drag layer, post-resize
  navigation/reset size preservation, overlap/clip/boundary metadata identity,
  and parameterized Chrome counterexamples (#1,2,3,5,9,10,12,16,19,22,23).
"""

from __future__ import annotations

import base64
import copy
import functools
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from tools.visual_parity import harness, judge
from tools.visual_parity import transformed_browser as tb
from tools.visual_parity.source_svg_reference import capture_native_exports

ROOT = Path(__file__).resolve().parents[2]
EPHEMERIS = ROOT / "de440s.bsp"


def test_checkpoint_strict_json_and_atomic_replacement(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    tb.write_checkpoint(path, {"key": ("example", 0, "inline", 1, "initial")})
    original = path.read_bytes()
    with pytest.raises(ValueError):
        tb.write_checkpoint(path, {"measurement": float("nan")})
    assert path.read_bytes() == original

    def interrupted(*args):
        raise OSError("interrupted publication")

    monkeypatch.setattr(tb.os, "replace", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        tb.write_checkpoint(path, {"stage": "replacement"})
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_checkpoint_write_failure_does_not_prevent_cleanup():
    cleaned = []

    def fail():
        raise OSError("receipt write failed")

    with pytest.raises(OSError, match="receipt write failed"):
        tb._cleanup_with_checkpoint(fail, lambda: cleaned.append(True))
    assert cleaned == [True]


def test_interrupted_checkpoint_keeps_full_required_inventory(tmp_path):
    captures = [SimpleNamespace(ordinal=0), SimpleNamespace(ordinal=1)]
    required = tb._required_matrix_cells(captures, "example.py", (1, 2))
    assert len(required) == 32 and len(set(required)) == 32
    assert required[0][-1] == "initial" and required[-1][-1] == "final_reset"
    inventory = "a" * 64
    tb.write_checkpoint(tmp_path / "header.json", {"required_cells": required})
    tb.write_checkpoint(tmp_path / "first.json", {"key": required[0]})
    # The actual judge still receives the complete required inventory, not a
    # prefix inferred from a partial or interrupted cell receipt.
    saved = json.loads((tmp_path / "header.json").read_text())
    keys = tuple(tuple(key) for key in saved["required_cells"])
    records = {"scope_kind": "local", "inventory_sha256": inventory, "cells": []}
    verdict = judge.transformed_evidence_status(records, keys, inventory_sha256=inventory)
    assert verdict == judge.transformed_evidence_status(records, required, inventory_sha256=inventory)
    assert len(verdict["missing"]) == len(required)
    assert verdict["status"] != "PASS"


def _png_bytes(width: int, height: int, color=(240, 240, 240, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def test_candidate_capture_tiles_oversized_height_and_preserves_reference(tmp_path, monkeypatch):
    monkeypatch.setattr(tb, "SCREENSHOT_DEVICE_EDGE", 8)
    monkeypatch.setattr(tb, "SCREENSHOT_TILE_DEVICE_EDGE", 4)
    reference = tmp_path / "reference.png"
    reference.write_bytes(_png_bytes(6, 10))
    source_bytes = reference.read_bytes()
    clips = []

    def screenshot(*, path, clip, omit_background, timeout):
        assert omit_background and timeout > 0
        clips.append(clip)
        Path(path).write_bytes(_png_bytes(
            clip["width"] * 2, clip["height"] * 2,
            (clip["x"], clip["y"], 0, 255),
        ))

    def evaluate(expression):
        if expression == "() => window.devicePixelRatio":
            return 2
        return {"viewport_css": [20, 20], "scroll_css": [0, 0], "now": len(clips)}

    page = SimpleNamespace(screenshot=screenshot, evaluate=evaluate)
    receipt = tb._capture_candidate(page, tmp_path, tmp_path, (3, 5), 2)
    assert receipt["mode"] == "tiled"
    assert receipt["stitched"] == tb.build_png_receipt(tmp_path, tmp_path / "candidate.png", (3, 5), 2)
    assert len(clips) == 7
    assert clips[0] == {"x": 0, "y": 0, "width": 3, "height": 5}
    assert all(max(clip["width"], clip["height"]) * 2 <= 4 for clip in clips[1:])
    assert reference.read_bytes() == source_bytes
    with Image.open(tmp_path / "candidate.png") as image:
        for y in range(10):
            for x in range(6):
                assert image.getpixel((x, y)) == (x // 4 * 2, y // 4 * 2, 0, 255)


def test_candidate_capture_small_frame_keeps_whole_screenshot(tmp_path, monkeypatch):
    monkeypatch.setattr(tb, "SCREENSHOT_DEVICE_EDGE", 8)
    clips = []

    def screenshot(*, path, clip, omit_background, timeout):
        clips.append(clip)
        Path(path).write_bytes(_png_bytes(clip["width"] * 2, clip["height"] * 2))

    receipt = tb._capture_candidate(
        SimpleNamespace(screenshot=screenshot), tmp_path, tmp_path, (4, 3), 2
    )
    assert receipt == {"mode": "whole"}
    assert clips == [{"x": 0, "y": 0, "width": 4, "height": 3}]
    assert tb.build_png_receipt(tmp_path, tmp_path / "candidate.png", (4, 3), 2)["pixel_size"] == [8, 6]
    assert not (tmp_path / "candidate-whole-diagnostic.png").exists()


H3_FIXTURE_BODY = '''"""Catalog-free public-API H3 fixture: multi-output, overlap, clip-edge, text, boundary metadata."""
from __future__ import annotations
from pathlib import Path
from PIL import Image
from starplot import MapPlot, Miller, ObjectStyle, MarkerStyle
from starplot.settings import settings
from skyfield import iokit

assert (settings.data_path / "de440s.bsp").is_file()
def _forbid_download(*args, **kwargs):
    raise AssertionError("H3 fixture must never download data")
iokit.download = _forbid_download

Path("nested").mkdir(exist_ok=True)

def _make():
    return MapPlot(
        projection=Miller(),
        ra_min=30,
        ra_max=60,
        dec_min=-10,
        dec_max=20,
        resolution=600,
    )

p = _make()
q = _make()

# Boundary metadata values: 0, "", None alongside overlap pair and clip-edge marker.
p.marker(
    ra=42.0,
    dec=5.0,
    style=ObjectStyle(marker=MarkerStyle(size=18, zorder=10, fill="#22aa66")),
    metadata={"object_id": "m-zero", "name": "", "ra": 0, "dec": None},
)
p.marker(
    ra=48.0,
    dec=8.0,
    style=ObjectStyle(marker=MarkerStyle(size=30, zorder=20, fill="#3366cc")),
    metadata={"object_id": "overlap-bottom", "name": "Bottom", "ra": 48.0, "dec": 8.0},
)
p.marker(
    ra=48.0,
    dec=8.0,
    style=ObjectStyle(marker=MarkerStyle(size=12, zorder=30, fill="#cc3366")),
    metadata={"object_id": "overlap-top", "name": "Top", "ra": 48.0, "dec": 8.0},
)
p.marker(
    ra=59.55,
    dec=19.55,
    style=ObjectStyle(marker=MarkerStyle(size=32, zorder=40, fill="#dd8822")),
    metadata={"object_id": "clip-edge", "name": "Edge", "ra": 59.55, "dec": 19.55},
)
p.text("Label-Primary", ra=36.0, dec=-2.0)
p.export(f"nested/first-{1}.svg")

p.marker(
    ra=36.0,
    dec=12.0,
    style=ObjectStyle(marker=MarkerStyle(size=16, zorder=50, fill="#8844cc")),
    metadata={"object_id": "p-second", "name": "Added", "ra": 36.0, "dec": 12.0},
)
p.export("nested/second.png")

q.marker(
    ra=45.0,
    dec=4.0,
    style=ObjectStyle(marker=MarkerStyle(size=18, zorder=10, fill="#cc5522")),
    metadata={"object_id": "q-only", "name": "", "ra": 0, "dec": None},
)
q.text("Label-Secondary", ra=40.0, dec=-3.0)
q.export("third.svg")
with Image.open("nested/second.png") as _im:
    _im.save("postprocessed.png")

p.ephemeris.close()
q.ephemeris.close()
'''


def make_h3_pair(root: Path) -> tuple[str, Path, Path]:
    name = "nested/h3_fixture"
    original = root / "examples" / f"{name}.py"
    paired = root / "examples/interactive" / f"{name}_interactive.py"
    original.parent.mkdir(parents=True, exist_ok=True)
    paired.parent.mkdir(parents=True, exist_ok=True)
    original.write_text(H3_FIXTURE_BODY)
    interactive = H3_FIXTURE_BODY.replace(
        "from starplot import MapPlot, Miller, ObjectStyle, MarkerStyle",
        "from starplot import Miller, ObjectStyle, MarkerStyle\n"
        "from starplot.interactive import InteractiveMapPlot",
    ).replace("return MapPlot(", "return InteractiveMapPlot(")
    for receiver, filename in (
        ("p", 'f"nested/first-{1}.svg"'),
        ("p", '"nested/second.png"'),
        ("q", '"third.svg"'),
    ):
        call = f"{receiver}.export({filename})"
        html = (
            filename.replace(".svg", ".html").replace(".png", ".html")
        )
        interactive = interactive.replace(
            call,
            call
            + f'\n{receiver}.export_html({html}, data_mode="inline", library_mode="inline")',
        )
    paired.write_text(interactive)
    return name, original, paired


# ---------------------------------------------------------------------------
# No-Chrome unit tests (contract §9)
# ---------------------------------------------------------------------------


def test_origin_search_rejects_shielded_points():
    """Shield-covered points must never be chosen as drag/wheel/dblclick origins."""
    dom_candidates = [
        {"x": 300.0, "y": 300.0, "tag": "path", "classes": [], "shielded": True, "in_drag": False},
        {"x": 260.0, "y": 260.0, "tag": "svg", "classes": ["starplot-native-shield"], "shielded": True, "in_drag": True},
        {"x": 340.0, "y": 310.0, "tag": "rect", "classes": ["nsewdrag", "drag"], "shielded": False, "in_drag": True},
    ]
    origin = tb.select_unshielded_drag_origin(dom_candidates)
    assert origin == (340.0, 310.0)
    all_shielded = [
        {"x": 300.0, "y": 300.0, "tag": "path", "classes": [], "shielded": True, "in_drag": True},
        {"x": 320.0, "y": 320.0, "tag": "rect", "classes": ["other"], "shielded": False, "in_drag": False},
    ]
    with pytest.raises(ValueError, match="no unshielded drag point"):
        tb.select_unshielded_drag_origin(all_shielded)


def test_operation_receipt_requires_trusted_events():
    """Untrusted events are stripped from physical_events so synthetic gestures fail judge."""
    raw = [
        {"type": "mousedown", "is_trusted": False, "timestamp": 1.0, "clientX": 100.0, "clientY": 100.0},
        {"type": "mousemove", "is_trusted": False, "timestamp": 2.0, "clientX": 140.0, "clientY": 130.0},
        {"type": "mouseup", "is_trusted": False, "timestamp": 3.0, "clientX": 140.0, "clientY": 130.0},
    ]
    trusted, diagnostic = tb.filter_physical_events(raw)
    assert trusted == []
    assert len(diagnostic) == 3


def test_untrusted_events_are_diagnostic_only():
    """Adapter-redispatched untrusted WheelEvent goes to diagnostic_untrusted_events only."""
    raw = [
        {"type": "wheel", "is_trusted": True, "timestamp": 10.0, "clientX": 250.0, "clientY": 250.0},
        {"type": "wheel", "is_trusted": False, "timestamp": 10.5, "clientX": 250.0, "clientY": 250.0},
    ]
    trusted, diagnostic = tb.filter_physical_events(raw)
    assert len(trusted) == 1 and trusted[0]["is_trusted"] is True
    assert len(diagnostic) == 1 and diagnostic[0]["is_trusted"] is False


def test_figure_resize_target_must_be_nonuniform_and_not_noop():
    """Target equal to initial ceil, uniform aspect scale, or 1D-only change is rejected."""
    raw = (598.103, 604.0)
    # Valid nonuniform resize target: both dimensions change and aspect ratio changes.
    assert tb.validate_resize_target(raw, (680, 520)) == (680, 520)
    # Public no-op (ceil(rawW), ceil(rawH)) -> rejected.
    with pytest.raises(ValueError, match="no-op|initial"):
        tb.validate_resize_target(raw, (599, 604))
    # Rounded initial size -> rejected.
    with pytest.raises(ValueError, match="no-op|initial|dimension"):
        tb.validate_resize_target(raw, (598, 604))
    # Only one dimension changed (height == 604) -> rejected per contract §9 #4.
    with pytest.raises(ValueError, match="nonuniform|both dimensions"):
        tb.validate_resize_target(raw, (680, 604))
    # Uniform aspect ratio scale -> rejected.
    with pytest.raises(ValueError, match="nonuniform"):
        tb.validate_resize_target((600.0, 400.0), (900, 600))


def test_viewport_only_resize_is_not_figure_resize():
    """A figure_resize_api cell whose layout_css equals initial is rejected by driver + judge."""
    initial_obs = {"layout_css": {"width": 598, "height": 604}, "x_range": [2.0, 596.103], "y_range": [2.0, 602.0]}
    fake_resize_obs = {"layout_css": {"width": 598, "height": 604}, "x_range": [2.0, 596.103], "y_range": [2.0, 602.0]}
    frame = {"figure_clip_css": [0.0, 0.0, 598.0, 604.0], "paper_policy_id": "raw-figure-target-v1"}
    errors = tb.enforce_driver_rules(
        cell_state="figure_resize_api",
        reference_state_name="figure_resize_api",
        observation=fake_resize_obs,
        frame=frame,
        initial_observation=initial_obs,
    )
    assert any("viewport-only" in e or "resize" in e for e in errors)


def test_png_receipt_reads_and_hashes_actual_bytes(tmp_path):
    """Receipt hashes real PNG bytes on disk and rejects wrong pixel dimensions or corrupt files."""
    png_path = tmp_path / "sub" / "cand.png"
    png_path.parent.mkdir(parents=True)
    raw = _png_bytes(120, 80)
    png_path.write_bytes(raw)
    receipt = tb.build_png_receipt(tmp_path, png_path, (60, 40), dpr=2)
    assert receipt["relative_path"] == "sub/cand.png"
    assert receipt["sha256"] == hashlib.sha256(raw).hexdigest()
    assert receipt["byte_length"] == len(raw)
    assert receipt["pixel_size"] == [120, 80]
    assert receipt["validated"] is True
    # Wrong expected canvas/DPR dimensions must fail validation.
    with pytest.raises(ValueError, match="pixel_size|dimension"):
        tb.build_png_receipt(tmp_path, png_path, (60, 40), dpr=1)
    # Corrupted bytes must fail validation.
    bad = tmp_path / "sub" / "corrupt.png"
    bad.write_bytes(b"not-a-png")
    with pytest.raises(ValueError, match="invalid PNG|corrupt"):
        tb.build_png_receipt(tmp_path, bad, (60, 40), dpr=1)


def test_resource_receipts_cover_both_sides(tmp_path):
    """Resource assembly requires both candidate and reference HTTP 200 receipts."""
    cand_res = tb.build_resource_receipt(
        tmp_path,
        side="candidate",
        url="http://127.0.0.1:9999/candidate/out.html",
        status=200,
        body=b"<html></html>",
    )
    ref_res = tb.build_resource_receipt(
        tmp_path,
        side="reference",
        url="http://127.0.0.1:9999/ref/source-font-0.ttf",
        status=200,
        body=b"font-bytes",
    )
    assert cand_res["side"] == "candidate" and cand_res["status"] == 200
    assert ref_res["side"] == "reference" and ref_res["status"] == 200
    assert (tmp_path / cand_res["body_path"]).read_bytes() == b"<html></html>"
    assert (tmp_path / ref_res["body_path"]).read_bytes() == b"font-bytes"
    with pytest.raises(ValueError, match="candidate.*reference|both sides"):
        tb.validate_resource_sides([cand_res])


def test_observed_response_queue_defers_rpc_and_drains_late_siblings(tmp_path):
    queue = tb._ObservedResponses()
    calls = []
    origin = "http://127.0.0.1:9"

    def response(name, payload, resource_type="font", *, late=None):
        def body():
            calls.append(name)
            if late is not None:
                # A sync body RPC can dispatch a sibling response before
                # returning. The callback must only retain the observation.
                queue.observe(late)
                assert calls == ["reference.html"]
            return payload
        return SimpleNamespace(
            url=f"{origin}/{name}", status=200,
            request=SimpleNamespace(resource_type=resource_type), body=body,
        )

    first = response("first.ttf", b"first")
    late = response("late.ttf", b"late")
    queue.observe(response("reference.html", b"<svg/>", "document", late=late))
    queue.observe(first)
    queue.observe(response("favicon.ico", b"unwanted", "image"))
    assert calls == []
    receipts = queue.drain(tmp_path, side="reference", port=9)
    assert calls == ["reference.html", "first.ttf", "late.ttf"]
    assert [r["body_source"] for r in receipts] == ["network", "network-font", "network-font"]
    assert [(tmp_path / r["body_path"]).read_bytes() for r in receipts] == [
        b"<svg/>", b"first", b"late",
    ]
    assert queue.drain(tmp_path, side="reference", port=9) == []


def test_response_body_error_never_upgrades_local_font_to_network_evidence(tmp_path):
    (tmp_path / "font.ttf").write_bytes(b"actual local font")
    url = "http://127.0.0.1:9/font.ttf"
    def failed_body():
        raise RuntimeError("body unavailable")
    queue = tb._ObservedResponses()
    queue.observe(SimpleNamespace(
        url=url, status=200, request=SimpleNamespace(resource_type="font"), body=failed_body,
    ))
    receipts = queue.drain(tmp_path, side="reference", port=9)
    assert len(receipts) == 1
    assert receipts[0]["body_source"].startswith("served-file after body() error:")
    face = {"family": "Inter", "weight": "700", "style": "normal", "status": "loaded"}
    snapshot = {"faces": [face], "declared": [{
        **face, "base": "http://127.0.0.1:9/reference.html",
        "src": 'url("font.ttf")',
    }]}
    fonts = [SimpleNamespace(requested_family="Inter", requested_weight=700, requested_style="normal")]
    assert tb.bind_font_resources(
        tmp_path, fonts=fonts, snapshot=snapshot, side="reference", resources=receipts,
    ) == {}
    # The presence of an unrequested local file is not a response receipt.
    assert tb.bind_font_resources(
        tmp_path, fonts=fonts, snapshot=snapshot, side="reference",
        resources=queue.drain(tmp_path, side="reference", port=9),
    ) == {}


def test_identity_expectation_comes_from_source_not_candidate():
    """Expected metadata and topmost overlap route come from SourceCapture, never candidate."""
    source_targets = [
        {
            "source_route": "(1, 1, 2)",
            "source_metadata_ordinal": 1,
            "source_row_ordinal": None,
            "expected_metadata": {"object_id": "overlap-bottom", "name": "Bottom", "ra": 48.0, "dec": 8.0},
            "reference_hit_route": "(1, 0, 1, 1, 3)",
            "clone_route": "(1, 0, 1, 1, 2)",
        },
        {
            "source_route": "(1, 1, 3)",
            "source_metadata_ordinal": 2,
            "source_row_ordinal": None,
            "expected_metadata": {"object_id": "overlap-top", "name": "Top", "ra": 48.0, "dec": 8.0},
            "reference_hit_route": "(1, 0, 1, 1, 3)",
            "clone_route": "(1, 0, 1, 1, 3)",
        },
    ]
    # At the shared center where reference hit-tests clone_route (1,0,1,1,3),
    # the source oracle selects overlap-top; if candidate emits overlap-bottom,
    # the probe records the mismatch and never launders candidate metadata into expected.
    probe = tb.bind_identity_probe_from_source(
        target=source_targets[1],
        expected_css=[241.6, 244.5],
        observed_metadata={"object_id": "overlap-bottom", "name": "Bottom", "ra": 48.0, "dec": 8.0},
        physical_events=[{"type": "mousemove", "is_trusted": True, "timestamp": 1.0, "clientX": 241.6, "clientY": 244.5}],
        kind="hover",
        trusted=True,
    )
    assert probe["expected_metadata"]["object_id"] == "overlap-top"
    assert probe["observed_metadata"]["object_id"] == "overlap-bottom"
    assert probe["match"] == "mismatch"


@pytest.mark.parametrize(("extras", "schema", "exact"), [
    ({"bayer": ""}, "hovertemplate", True),
    ({"bayer": ""}, "grid-names", False),
    ({"bayer": "α"}, "hovertemplate", False),
    ({"bayer": None}, "hovertemplate", False),
    ({"bayer": "", "unexpected": ""}, "hovertemplate", False),
    ({"bayer": "", "object_id": "hip:42"}, "hovertemplate", False),
])
def test_sparse_star_probe_preserves_raw_payload(extras, schema, exact):
    meta = {"type": "star", "object_id": "hip:17573", "name": "Maia"}
    raw = {**meta, **extras}
    probe = tb.bind_identity_probe_from_source(
        target={"source_route": "(1, 1)", "source_metadata_ordinal": 1,
                "source_row_ordinal": 1, "expected_metadata": meta,
                "source_optional_fields": ["bayer"]},
        expected_css=[10, 10], observed_metadata=raw, metadata_source=schema,
        physical_events=[], kind="hover", trusted=True,
    )
    assert probe["expected_metadata"] == meta
    assert probe["observed_metadata"] == raw
    assert judge.identity_metadata_matches(probe) is exact
    assert (probe["match"] == "exact") is exact
    if exact:
        del probe["observed_metadata"]["name"]
        assert not judge.identity_metadata_matches(probe)


def test_sparse_star_claim_requires_matching_snapshot_row_and_sibling():
    call = {"method": "_emit_marker_batch", "ordinal": 0}
    metadata = {"type": "star", "object_id": "hip:17573"}
    row = {"route": [1], "metadata": metadata, "metadata_ordinal": 1,
           "row_ordinal": 1, "source_call": call}
    sibling = {**row, "route": [2], "metadata": {**metadata, "bayer": "α"}}
    probe = {"source_route": "(1,)", "source_metadata_ordinal": 1,
             "source_row_ordinal": 1, "expected_metadata": metadata,
             "source_optional_fields": ["bayer"]}
    cell = {"key": ("examples/optic_m45.py", 0, "inline", 1, "initial"), "identity": [probe]}

    def snapshot(*nodes):
        blob = json.dumps([{"ordinal": 0, "nodes": nodes}]).encode()
        cell["source_snapshot_sha256"] = hashlib.sha256(blob).hexdigest()
        return blob

    assert judge.source_optional_fields_verified([cell], snapshot(row, sibling))
    assert not judge.source_optional_fields_verified([cell], None)
    assert not judge.source_optional_fields_verified([cell], snapshot(row, sibling) + b" ")
    assert not judge.source_optional_fields_verified([cell], snapshot(row))
    assert not judge.source_optional_fields_verified([cell], snapshot(row, {**sibling, "source_call": {**call, "ordinal": 2}}))
    probe["expected_metadata"] = {**metadata, "object_id": "hip:42"}
    assert not judge.source_optional_fields_verified([cell], snapshot(row, sibling))


@pytest.mark.skipif(not shutil.which("node"), reason="Node is required to exercise the listener")
def test_browser_trace_schema_rejects_stale_curve_and_malformed_template():
    result = subprocess.run(["node", "-e", '''
      global.Node = class {};
      global.window = {addEventListener(){}};
      const handlers = {}, stale = {}, live = {};
      const gd = {on(name, f){handlers[name] = f;}, _starplotGridPick: {entries: [
        {trace: stale, curveNumber: 4, names: ['object_id','type','bayer']},
        {trace: live, curveNumber: 4, names: ['type','object_id','bayer']}
      ]}};
      global.document = {getElementById(){return gd;}};
      (''' + tb._INSTALL_LISTENERS_JS + ''')();
      handlers.plotly_click({points:[{data:live, curveNumber:4, customdata:['star','hip:42','']}]});
      gd._starplotGridPick = null;
      handlers.plotly_click({points:[{fullData:{hovertemplate:'type: %{customdata[0]}<br>object_id: %{customdata[0]}'}, customdata:['star','hip:42']}]});
      console.log(JSON.stringify(window.__h3HoverClick));
    '''], check=True, capture_output=True, text=True)
    exact, invalid = json.loads(result.stdout)
    assert exact["metadata_source"] == "grid-trace"
    assert exact["metadata"] == {"object_id": "hip:42", "type": "star", "bayer": ""}
    assert invalid["metadata_source"] == "fallback"


def test_ground_occlusion_requires_topmost_ground_and_real_negative_gestures():
    x, y = 100, 120

    def physical(*kinds):
        return [
            {"type": kind, "is_trusted": True, "timestamp": i, "clientX": x, "clientY": y}
            for i, kind in enumerate(kinds)
        ]
    rec = {"target_id": "m:83", "source_route": [1, 1, 5, 0],
           "hit_stack": [[1, 1, 16], [1, 1, 5, 0]], "point": [x, y],
           "hover": {"emitted": [], "physical": physical("mousemove")},
           "click": {"emitted": [], "physical": physical("mousedown", "mouseup")}}
    assert judge.ground_occlusion_valid(rec)
    for bad in (dict(rec, hit_stack=list(reversed(rec["hit_stack"]))),
                dict(rec, click={**rec["click"], "emitted": [{"type": "hover", "metadata": {}}]}),
                dict(rec, click={**rec["click"], "physical": physical("mousedown")})):
        assert not judge.ground_occlusion_valid(bad)


def test_ground_occlusion_source_dom_probe_requires_opaque_ground_above_exact_marker():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node unavailable")
    result = subprocess.run([node, "-e", f"""
      const locate = ({tb._REF_GROUND_HIT_JS});
      const svg = {{children: []}};
      function place(route, e) {{
        let cur = svg;
        for (const i of route.slice(0, -1)) {{
          cur.children[i] ||= {{children: []}};
          cur = cur.children[i];
        }}
        cur.children[route.at(-1)] = e;
      }}
      const ground = {{tagName: 'polygon', getAttribute: () => 'url(#ground)'}};
      const m83 = {{tagName: 'ellipse', getBoundingClientRect: () => ({{left: 40, top: 60, width: 20, height: 10}})}};
      const star = {{tagName: 'circle', getBoundingClientRect: () => ({{left: 10, top: 20, width: 12, height: 12}})}};
      const stop = {{}};
      const gradient = {{tagName: 'linearGradient', querySelectorAll: () => [stop]}};
      place([1,0,1,1,16], ground); place([1,0,1,1,5,0], m83); place([1,0,1,1,10,658], star);
      let hit = [ground, m83], alpha = '1';
      global.document = {{querySelector: () => svg, getElementById: () => gradient,
        elementsFromPoint: () => hit}};
      global.getComputedStyle = el => el === ground ? {{fill: 'url(#ground)', opacity:'1', fillOpacity:'1'}}
        : {{stopColor:'rgb(26,16,11)', stopOpacity:alpha}};
      const m = {{route:[1,1,5,0], tag:'ellipse'}}, k = {{route:[1,1,10,658], tag:'circle'}};
      const out = [locate(m)];
      hit = [ground, star]; out.push(locate(k), locate(m));
      hit = [star, ground]; out.push(locate(k));
      hit = [ground, star]; alpha = '0.5'; out.push(locate(k));
      console.log(JSON.stringify(out));
    """], check=True, capture_output=True, text=True)
    assert json.loads(result.stdout) == [[50, 65], [16, 26], None, None, None]


@pytest.mark.parametrize("case", ["actual", "unattested", "other-weight", "other-bytes", "ambiguous", "partial-range"])
def test_font_fallback_requires_browser_selection_and_source_bytes(tmp_path, case):
    body = b"source face"
    font = SimpleNamespace(requested_family="GFS Didot", requested_weight=300,
                           requested_style="normal", resolved_family="GFS Didot",
                           resolved_weight=400, resolved_style="normal",
                           sha256=hashlib.sha256(body).hexdigest())
    face = {"family": "GFS Didot", "weight": "400", "style": "normal", "status": "loaded"}
    declared = {**face, "src": "url(data:font/ttf;base64," + base64.b64encode(
        b"different" if case == "other-bytes" else body).decode() + ")", "base": "file:///page.html"}
    if case == "partial-range":
        declared["unicodeRange"] = "U+41"
    choice = {"request": {**face, "weight": "300"}, "face": {
        **face, "weight": "500" if case == "other-weight" else "400"}}
    snapshot = {"declared": [declared], "faces": [face], "fallbacks": {
        "unattested": [], "ambiguous": [choice, choice],
    }.get(case, [choice])}
    result = tb.bind_font_resources(tmp_path, fonts=[font], snapshot=snapshot,
                                    side="candidate", resources=[])
    assert bool(result) is (case == "actual")


def test_padding_conversion_two_component_to_four_side():
    """Convert reference 2-component padding into judge 4-side [top, right, bottom, left]."""
    padding = tb.two_component_padding_to_four_side(
        (919, 504), (0.0, 0.0, 919.0, 378.0)
    )
    assert padding == [0.0, 0.0, 126.0, 0.0]
    padding_frac = tb.two_component_padding_to_four_side(
        (599, 604), (0.0, 0.0, 598.103, 604.0)
    )
    assert padding_frac == pytest.approx([0.0, 0.897, 0.0, 0.0])
    with pytest.raises(ValueError, match="exceeds common canvas"):
        tb.two_component_padding_to_four_side((500, 500), (0.0, 0.0, 520.0, 500.0))


@pytest.mark.parametrize("kind", [
    "inline", "http", "missing-response", "file-fallback", "later-file-fallback",
    "wrong-weight", "wrong-style", "ambiguous", "failed",
])
def test_bind_font_body_to_exact_loaded_face(tmp_path, kind):
    base = "http://127.0.0.1:9/page/index.html"
    font = SimpleNamespace(requested_family="Inter", requested_weight=700, requested_style="italic")
    face = {"family": '"Inter"', "weight": "bold", "style": "italic", "status": "loaded"}
    declaration = {**face, "base": base, "src": 'url("../fonts/Inter.ttf") format("truetype")'}
    key = ("inter", "700", "italic")
    url = "http://127.0.0.1:9/fonts/Inter.ttf"
    resources = []
    if kind == "inline":
        declaration["src"] = 'url("data:font/ttf;base64,Zm9udA==") format("truetype")'
    elif kind != "missing-response":
        resources.append(tb.build_resource_receipt(
            tmp_path, side="candidate", url=url, status=200, body=b"font",
            body_source="served-file after body() error" if kind == "file-fallback" else "network-font",
        ))
    if kind == "later-file-fallback":
        resources.append({**resources[0], "body_source": "served-file after body() error"})
    if kind == "wrong-weight":
        face["weight"] = "400"
    if kind == "wrong-style":
        face["style"] = "normal"
    if kind == "failed":
        face["status"] = "error"
    declarations = [declaration] * (2 if kind == "ambiguous" else 1)
    observed = tb.bind_font_resources(
        tmp_path, fonts=[font], snapshot={"faces": [face], "declared": declarations},
        side="candidate", resources=resources,
    )
    if kind in {"inline", "http"}:
        digest = hashlib.sha256(b"font").hexdigest()
        assert observed == {key: (resources[0]["url"], digest)}
        assert (tmp_path / resources[0]["body_path"]).read_bytes() == b"font"
    else:
        assert observed == {}


def test_independent_clicks_wait_out_plotly_double_click_window():
    assert tb.probe_click_wait_ms(300, 1000.0, 1260.0) == 41
    assert tb.probe_click_wait_ms(300, 1000.0, 1301.0) == 0
    assert tb.probe_click_wait_ms(500, 1000.0, 1260.8) == 241


def test_probe_guard_detects_reset_even_if_the_identity_matched():
    settled = {"x_range": [1, 11], "y_range": [2, 12], "layout_css": {"width": 300}}
    assert not tb.probe_navigation_errors(settled, settled, [])
    changed = {**settled, "x_range": [0, 10]}
    assert tb.probe_navigation_errors(settled, changed, [])
    assert tb.probe_navigation_errors(settled, settled, [{"type": "plotly_doubleclick"}])


def test_reference_state_name_must_equal_cell_state():
    """R1: ReferenceState.name spoofing (e.g. 'reset_alias' for 'reset') is rejected."""
    obs = {"layout_css": {"width": 598, "height": 604}, "x_range": [2.0, 596.103], "y_range": [2.0, 602.0]}
    frame = {"figure_clip_css": [0.0, 0.0, 598.103, 604.0], "paper_policy_id": "raw-initial-v1"}
    errors = tb.enforce_driver_rules(
        cell_state="reset",
        reference_state_name="reset_spoof",
        observation=obs,
        frame=frame,
        initial_observation=obs,
    )
    assert any("R1" in e or "ReferenceState.name" in e for e in errors)


def test_reset_range_must_equal_initial_range():
    """R2: reset and final_reset ranges must match initial range."""
    init_obs = {"layout_css": {"width": 598, "height": 604}, "x_range": [2.0, 596.103], "y_range": [2.0, 602.0]}
    bad_reset_obs = {"layout_css": {"width": 598, "height": 604}, "x_range": [-30.0, 564.103], "y_range": [2.0, 602.0]}
    frame = {"figure_clip_css": [0.0, 0.0, 598.103, 604.0], "paper_policy_id": "raw-initial-v1"}
    errors = tb.enforce_driver_rules(
        cell_state="reset",
        reference_state_name="reset",
        observation=bad_reset_obs,
        frame=frame,
        initial_observation=init_obs,
    )
    assert any("R2" in e or "reset range" in e for e in errors)


def test_resize_pan_and_final_reset_must_keep_resized_layout():
    """R3: resize_pan and final_reset cannot silently revert to raw/initial figure size."""
    init_obs = {"layout_css": {"width": 598, "height": 604}, "x_range": [2.0, 596.103], "y_range": [2.0, 602.0]}
    resized_obs = {"layout_css": {"width": 680, "height": 520}, "x_range": [2.0, 596.103], "y_range": [2.0, 602.0]}
    reverted_obs = {"layout_css": {"width": 598, "height": 604}, "x_range": [2.0, 596.103], "y_range": [2.0, 602.0]}
    reverted_frame = {"figure_clip_css": [0.0, 0.0, 598.103, 604.0], "paper_policy_id": "raw-figure-target-v1"}
    for state in ("resize_pan", "final_reset"):
        errors = tb.enforce_driver_rules(
            cell_state=state,
            reference_state_name=state,
            observation=reverted_obs,
            frame=reverted_frame,
            initial_observation=init_obs,
            resized_observation=resized_obs,
        )
        assert any("R3" in e or "resized layout" in e for e in errors)


def test_identity_probe_without_reachable_point_blocks():
    """Unreachable identity target blocks the cell rather than relocating silently."""
    with pytest.raises(ValueError, match="unreachable|no reachable"):
        tb.require_reachable_probe_point(None, source_route="(1, 1, 4)")


# ---------------------------------------------------------------------------
# Real-Chrome end-to-end tests (gated by STARPLOT_H3_BROWSER=1 per contract §9)
# ---------------------------------------------------------------------------

_CHROME_GATE = pytest.mark.skipif(
    not os.environ.get("STARPLOT_H3_BROWSER"),
    reason="set STARPLOT_H3_BROWSER=1 to run real-Chrome eight-state H3 verification",
)


@pytest.fixture(scope="module")
def h3_browser_matrix(tmp_path_factory):
    if not os.environ.get("STARPLOT_H3_BROWSER"):
        pytest.skip("STARPLOT_H3_BROWSER not set")
    assert EPHEMERIS.is_file(), "de440s.bsp required at repo root"
    base = Path(
        os.environ.get(
            "STARPLOT_H3_ARTIFACTS",
            str(tmp_path_factory.mktemp("h3-browser-evidence")),
        )
    ).resolve()
    shutil.rmtree(base, ignore_errors=True) if base.exists() else None
    base.mkdir(parents=True, exist_ok=True)
    locator = base / "configured-data"
    locator.mkdir()
    (locator / "de440s.bsp").symlink_to(EPHEMERIS)
    repo = base / "repo"
    _, original, paired = make_h3_pair(repo)
    prev_data = os.environ.get("STARPLOT_DATA_PATH")
    prev_seed = os.environ.get("PYTHONHASHSEED")
    os.environ["STARPLOT_DATA_PATH"] = str(locator)
    os.environ["PYTHONHASHSEED"] = "0"
    try:
        captures = capture_native_exports(
            original, base / "native", seed=0, record_inputs=True
        )
        candidate_dir = base / "candidate"
        candidate_dir.mkdir()
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            (str(ROOT), str(ROOT / "src"), env.get("PYTHONPATH", ""))
        )
        rc = harness.run_script(
            paired,
            candidate_dir,
            candidate_dir / "interactive.log",
            env=env,
            import_root=paired.parent,
            record_inputs_to=candidate_dir / "candidate-input-data.json",
        )
        assert rc == 0, (candidate_dir / "interactive.log").read_text()
        bindings = harness.bind_outputs(captures, candidate_dir)
        matrix = tb.run_matrix(
            captures,
            bindings,
            base / "browser",
            dprs=(1, 2),
            resize_target=(680, 520),
            opposite_resize_target=(520, 680),
        )
        return {
            "base": base,
            "captures": captures,
            "bindings": bindings,
            "matrix": matrix,
        }
    finally:
        if prev_data is None:
            os.environ.pop("STARPLOT_DATA_PATH", None)
        else:
            os.environ["STARPLOT_DATA_PATH"] = prev_data
        if prev_seed is None:
            os.environ.pop("PYTHONHASHSEED", None)
        else:
            os.environ["PYTHONHASHSEED"] = prev_seed


@_CHROME_GATE
def test_browser_deferred_response_receipts_cover_path_only_multifont_reference(tmp_path):
    """New reference navigations explicitly load all CSS faces, with no SVG text."""
    playwright = pytest.importorskip("playwright.sync_api")
    library = ROOT / "src/starplot/styles/fonts-library"
    faces = [
        ("Inter", 800, "inter/Inter-ExtraBold.ttf"),
        ("Inter", 700, "inter/Inter-Bold.ttf"),
        ("Inter", 400, "inter/Inter-Regular.ttf"),
        ("GFS Didot", 300, "gfs-didot/GFSDidot-Regular.ttf"),
    ]
    expected = []
    for i, (family, weight, font_path) in enumerate(faces):
        body = (library / font_path).read_bytes()
        expected.append(SimpleNamespace(
            requested_family=family, requested_weight=weight, requested_style="normal",
            sha256=hashlib.sha256(body).hexdigest(),
        ))
        for state in ("pan", "wheel_zoom"):
            folder = tmp_path / state
            folder.mkdir(exist_ok=True)
            (folder / f"source-font-{i}.ttf").write_bytes(body)
    css = "".join(
        f'@font-face{{font-family:"{family}";font-weight:{weight};font-style:normal;'
        f'src:url("source-font-{i}.ttf") format("truetype");}}'
        for i, (family, weight, _) in enumerate(faces)
    )
    for state in ("pan", "wheel_zoom"):
        (tmp_path / state / "reference.html").write_text(
            f'<style>{css}</style><svg><path d="M0 0L10 10"/></svg>'
        )
    handler = functools.partial(tb._QuietHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as pw:
            browser = tb._launch_browser(pw)
            try:
                page = browser.new_page()
                for state in ("pan", "wheel_zoom"):
                    queue = tb._ObservedResponses()
                    observe = queue.observe
                    page.on("response", observe)
                    try:
                        page.goto(f"http://127.0.0.1:{server.server_port}/{state}/reference.html",
                                  wait_until="networkidle")
                        assert page.locator("svg text").count() == 0
                        snapshot = page.evaluate(tb._FONT_SNAPSHOT_JS)
                        page.wait_for_load_state("networkidle")
                        receipts = queue.drain(tmp_path, side="reference", port=server.server_port)
                    finally:
                        page.remove_listener("response", observe)
                    observed = tb.bind_font_resources(
                        tmp_path, fonts=expected, snapshot=snapshot,
                        side="reference", resources=receipts,
                    )
                    assert len(observed) == len(expected), (state, snapshot, receipts)
                    assert set(observed.values()) == {
                        (f"http://127.0.0.1:{server.server_port}/{state}/source-font-{i}.ttf",
                         font.sha256) for i, font in enumerate(expected)
                    }
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@_CHROME_GATE
def test_browser_font_fallback_requires_the_right_unrestricted_font(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    fonts = ROOT / "src/starplot/styles/fonts-library"
    correct = (fonts / "gfs-didot/GFSDidot-Regular.ttf").read_bytes()
    different = (fonts / "inter/Inter-Regular.ttf").read_bytes()
    font = SimpleNamespace(requested_family="Fallback Test", requested_weight=300,
                           requested_style="normal", resolved_family="Fallback Test",
                           resolved_weight=400, resolved_style="normal",
                           sha256=hashlib.sha256(correct).hexdigest())
    request = {"family": font.requested_family, "weight": "300", "style": "normal"}
    with playwright.sync_playwright() as pw:
        browser = tb._launch_browser(pw)
        try:
            for body, extra, accept in ((correct, "", True), (different, "", False),
                                        (correct, ";unicode-range:U+0041", False)):
                page = browser.new_page()
                encoded = base64.b64encode(body).decode("ascii")
                page.set_content(f'''<style>@font-face{{font-family:"Fallback Test";font-weight:400;
                  src:url("data:font/ttf;base64,{encoded}"){extra}}}</style>
                  <svg><text x="10" y="20" style="font-family:'Fallback Test';font-weight:300">AB</text></svg>''')
                snapshot = page.evaluate(tb._FONT_SNAPSHOT_JS, [request])
                assert len(snapshot["fallbacks"]) == 1, snapshot["fallbacks"]
                witness = {}
                observed = tb.bind_font_resources(tmp_path, fonts=[font], snapshot=snapshot,
                                                  side="candidate", resources=[], fallback_evidence=witness)
                assert bool(observed) is accept
                assert bool(witness) is accept
                page.close()
        finally:
            browser.close()


@_CHROME_GATE
def test_browser_font_snapshot_rejects_disabled_rule_with_loaded_substitute(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    font_dir = ROOT / "src/starplot/styles/fonts-library/inter"
    expected = (font_dir / "Inter-ExtraLight.ttf").read_bytes()
    substitute = (font_dir / "Inter-Regular.ttf").read_bytes()

    def inline(data):
        return "data:font/ttf;base64," + base64.b64encode(data).decode("ascii")

    font = SimpleNamespace(requested_family="Inter", requested_weight=200, requested_style="normal")
    with playwright.sync_playwright() as pw:
        browser = tb._launch_browser(pw)
        try:
            page = browser.new_page()
            page.set_content(
                '<style>@font-face{font-family:Inter;font-weight:200;'
                f'src:url("{inline(expected)}")'
                '}span{font-family:Inter;font-weight:200}</style><span>Font sample</span>'
            )
            resources = []

            def observed():
                return tb.bind_font_resources(
                    tmp_path, fonts=[font], snapshot=page.evaluate(tb._FONT_SNAPSHOT_JS),
                    side="candidate", resources=resources,
                )

            assert observed()[("inter", "200", "normal")][1] == hashlib.sha256(expected).hexdigest()
            assert page.evaluate("""async url => {
                document.querySelector("style").sheet.disabled = true;
                const substitute = new FontFace("Inter", `url("${url}")`, {weight: "200"});
                document.fonts.add(await substitute.load());
                return substitute.status;
            }""", inline(substitute)) == "loaded"
            assert observed() == {}
        finally:
            browser.close()


@pytest.mark.parametrize("dense", [False, True])
def test_real_selection_listener_and_source_rows(tmp_path, dense):
    from tests.test_interactive.test_native_selection import _scene, _url
    from tests.test_interactive.test_paint_order_parity import _open_rendered

    playwright = pytest.importorskip("playwright.sync_api")
    target = {"source_route": "(1, 0)", "source_row_ordinal": 1,
              "source_metadata_ordinal": 0,
              "expected_metadata": {"object_id": "hip:1", "name": "Star 1", "ra": 1.25}}
    scene = _scene(dense, False, None)
    with playwright.sync_playwright() as pw:
        browser = tb._launch_browser(pw)
        try:
            with _url(scene, tmp_path / "chart.html", "inline"):
                page = browser.new_page(viewport={"width": 500, "height": 400})
                _open_rendered(page, tmp_path / "chart.html")
                page.evaluate(tb._INSTALL_LISTENERS_JS)
                for shape in ("box", "lasso"):
                    probe = tb._probe_selection(page, target, [75, 83], [75, 157], 4, shape)
                    assert probe["match"] == "exact", probe
                    assert probe["observed_event"]["trusted"] is True
                    assert judge._marker_selection_valid(probe), probe
                    assert page.locator(".starplot-selection").count() == 0
        finally:
            browser.close()


def test_selection_uses_full_source_inventory_and_independent_matrices():
    def node(i, x):
        return SimpleNamespace(
            route=(i,), metadata={"object_id": str(i)}, row_ordinal=i,
            source_call={"anchor": (x, 20), "method": "_emit_marker_batch"},
        )

    nodes = [node(0, 15), node(1, 16), node(2, 45)]
    cap = SimpleNamespace(nodes=nodes, height=100)
    ref = SimpleNamespace(routes=[SimpleNamespace(
        route=n.route, motion="glyph", source_ctm=(1, 0, 0, 1, 5, 8),
        reference_ctm=(1, 0, 0, 1, 12, 15),
    ) for n in nodes])
    targets = [{"route_tuple": (i,), "source_route": str((i,))} for i in (0, 2)]
    coords = {"(0,)": [27, 35], "(2,)": [57, 35]}
    # Unprobed source row 1 would also fall within a drag centered on row 0.
    result = tb._selection_target(cap, ref, targets, coords, (100, 100))
    assert result == (targets[1], [57, 35], [50, 72], 4)
    assert tb._selection_target(cap, ref, targets[:1], coords, (100, 100)) is None
    coords["(2,)"] = None
    assert tb._selection_target(cap, ref, targets, coords, (100, 100)) is None


@_CHROME_GATE
def test_fixture_eight_states_dpr1_and_dpr2_judge_complete(h3_browser_matrix):
    matrix = h3_browser_matrix["matrix"]
    records = matrix["records"]
    required = matrix["required_cells"]
    inventory_sha = matrix["inventory_sha256"]
    # 3 outputs * 2 DPRs * 8 states = 48 cells.
    assert len(required) == 3 * 2 * 8
    for cell in records["cells"]:
        selection = [p for p in cell["identity"] if p["observed_event"]["type"] == "selection"]
        assert [p["observed_event"]["shape"] for p in selection] == ["box", "lasso"]
        for probe in selection:
            assert probe["observed_event"]["trusted"] is True
            assert probe["selected_observed_rows"] == [probe["expected_metadata"]]
    status = judge.transformed_evidence_status(
        records, required, inventory_sha256=inventory_sha
    )
    assert status["scope_complete"] is True, status
    assert status["missing"] == []
    assert status["failed"] == []
    assert status["status"] == "pending_human_review"
    assert status["goal_b_complete"] is False
    # Verify H2 provenance confirms zero catalog parquet reads and zero downloads.
    base = h3_browser_matrix["base"]
    saved = json.loads((base / "browser" / "browser-evidence.json").read_text())
    assert saved["records"] == json.loads(json.dumps(records))
    for sidecar in (
        base / "native" / "source-input-data.json",
        base / "candidate" / "candidate-input-data.json",
    ):
        manifest = json.loads(sidecar.read_text())
        assert manifest["status"] == "complete"
        assert manifest["downloads"] == []
        assert not any(
            f["resolved"].endswith(".parquet") for f in manifest["files"]
        )
    # Controls recorded honestly without replacing the 8 states.
    controls = matrix["controls"]
    assert {c["name"] for c in controls} >= {
        "opposite_figure_resize",
        "post_resize_wheel_zoom",
        "rectangular_zoom_not_applicable",
    }


@_CHROME_GATE
def test_physical_reset_requires_plotly_doubleclick_on_drag_layer(h3_browser_matrix):
    records = h3_browser_matrix["matrix"]["records"]
    for cell in records["cells"]:
        state = cell["key"][4]
        if state in ("reset", "final_reset"):
            assert any(
                ev["type"] == "plotly_doubleclick"
                for ev in cell["operation"]["plotly_events"]
            )
            kinds = {ev["type"] for ev in cell["operation"]["physical_events"]}
            assert "dblclick" in kinds
            assert all(
                ev["is_trusted"] is True
                for ev in cell["operation"]["physical_events"]
            )
    # Also prove physical double-click resets axes on an unmodified page (zero DOM hooks).
    first_html = Path(h3_browser_matrix["bindings"][0].html_path)
    unmod = tb.verify_unmodified_doubleclick_reset(first_html)
    assert unmod["plotly_doubleclick"] is True
    assert unmod["dragged_x"] != pytest.approx(unmod["initial_x"])
    assert unmod["reset_x"] == pytest.approx(unmod["initial_x"])


@_CHROME_GATE
def test_resize_pan_and_final_reset_stay_at_new_figure_size(h3_browser_matrix):
    records = h3_browser_matrix["matrix"]["records"]
    by_key = {tuple(cell["key"]): cell for cell in records["cells"]}
    for ordinal in range(3):
        for dpr in (1, 2):
            prefix = (records["cells"][0]["key"][0], ordinal, "inline", dpr)
            init_cell = by_key[(*prefix, "initial")]
            vp_cell = by_key[(*prefix, "viewport_resize_fixed")]
            resize_cell = by_key[(*prefix, "figure_resize_api")]
            rpan_cell = by_key[(*prefix, "resize_pan")]
            freset_cell = by_key[(*prefix, "final_reset")]
            assert vp_cell["observation"]["layout_css"] == init_cell["observation"]["layout_css"]
            assert vp_cell["operation"]["pre_layout_css"] == vp_cell["operation"]["post_layout_css"]
            assert resize_cell["observation"]["layout_css"] == {"width": 680, "height": 520}
            assert rpan_cell["observation"]["layout_css"] == {"width": 680, "height": 520}
            assert freset_cell["observation"]["layout_css"] == {"width": 680, "height": 520}
            assert freset_cell["observation"]["x_range"] == pytest.approx(
                init_cell["observation"]["x_range"]
            )
            assert freset_cell["observation"]["y_range"] == pytest.approx(
                init_cell["observation"]["y_range"]
            )


@_CHROME_GATE
def test_identity_probes_cover_overlap_clip_and_boundary_metadata(h3_browser_matrix):
    records = h3_browser_matrix["matrix"]["records"]
    ordinal0_init = next(
        c
        for c in records["cells"]
        if c["key"][1] == 0 and c["key"][3] == 1 and c["key"][4] == "initial"
    )
    by_id = {
        p["expected_metadata"]["object_id"]: p
        for p in ordinal0_init["identity"]
        if p["observed_event"]["type"] == "hover"
    }
    assert set(by_id) >= {"m-zero", "overlap-bottom", "overlap-top", "clip-edge"}
    assert by_id["m-zero"]["observed_metadata"] == {
        "object_id": "m-zero",
        "name": "",
        "ra": 0,
        "dec": None,
    }
    assert by_id["overlap-top"]["observed_metadata"]["object_id"] == "overlap-top"
    assert by_id["overlap-bottom"]["observed_metadata"]["object_id"] == "overlap-bottom"
    assert by_id["clip-edge"]["observed_metadata"]["object_id"] == "clip-edge"


@_CHROME_GATE
@pytest.mark.parametrize(
    "counterexample_id",
    [1, 2, 3, 5, 9, 10, 12, 16, 19, 22, 23],
)
def test_counterexamples_never_pass(h3_browser_matrix, counterexample_id):
    matrix = h3_browser_matrix["matrix"]
    records = copy.deepcopy(matrix["records"])
    required = matrix["required_cells"]
    inventory_sha = matrix["inventory_sha256"]
    verdict = tb.evaluate_chrome_counterexample(
        counterexample_id,
        records=records,
        required_cells=required,
        inventory_sha256=inventory_sha,
    )
    assert verdict["passed"] is False, (counterexample_id, verdict)
    assert verdict["reasons"], (counterexample_id, verdict)
