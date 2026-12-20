"""Streaming full-size dense-catalog browser evidence; no automatic visual verdict.

The source capture and its original inline candidate must already exist. Only
the three inline runtime scripts are refreshed; the exact old Arrow payload,
manifest, font and library bytes are retained and bound to prior provenance.
Reference markup is regenerated into bounded scratch space per state; only its
receipts and screenshots survive. Use the regular harness for other examples.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from tools.visual_parity import transformed_browser as tb
from tools.visual_parity.dense_catalog_reference import (
    authenticate_dense_catalog,
    build_dense_catalog_reference,
)
from tools.visual_parity.transformed_svg_reference import (
    ReferenceState,
    data_matrix,
    inverse,
    multiply,
    paper_matrix,
)

ROOT = Path(__file__).resolve().parents[2]
COUNT = 2_081_146
STRIDE = 97
SCREENSHOT_DEVICE_EDGE = 8192
SCREENSHOT_TILE_DEVICE_EDGE = 4096
RUNTIME = {
    "starplot-scene-loader.js": b"  const CURRENT_LOADER_VERSION",
    "starplot-selection.js": b"  // source indices in chunks",
    "plotly-scene-adapter.js": b"  const KIND_TYPES = Object.freeze({",
}


def _hash(path):
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _capture_candidate(page, out_dir, cell_dir, canvas_css, dpr):
    """Capture a fixed frame without Chromium's oversized screenshot tiling defect.

    Retain the original whole screenshot for diagnosis. Only the capture clip
    changes; the page, viewport, plot transforms and independent reference do
    not. A stitched screenshot is visual evidence of the same page at its
    original DPR, not proof that every large compositor/display surface works.
    """
    width, height = canvas_css
    if any(type(v) is not int or v <= 0 for v in (width, height, dpr)):
        raise ValueError("capture dimensions and DPR must be positive integers")
    clip = {"x": 0, "y": 0, "width": width, "height": height}
    candidate = cell_dir / "candidate.png"
    if max(width, height) * dpr <= SCREENSHOT_DEVICE_EDGE:
        page.screenshot(path=candidate, clip=clip, omit_background=True,
                        timeout=tb._PAGE_BUDGET_MS)
        return {"mode": "whole"}

    def observe():
        state = page.evaluate(tb._OBSERVE_STATE_JS)
        return {k: v for k, v in state.items() if k != "now"}

    before = observe()
    if page.evaluate("() => window.devicePixelRatio") != dpr:
        raise ValueError("candidate capture DPR mismatch")
    whole = cell_dir / "candidate-whole-diagnostic.png"
    page.screenshot(path=whole, clip=clip, omit_background=True,
                    timeout=tb._PAGE_BUDGET_MS)
    whole_receipt = tb.build_png_receipt(out_dir, whole, canvas_css, dpr)
    tile_edge = SCREENSHOT_TILE_DEVICE_EDGE // dpr
    if tile_edge <= 0:
        raise ValueError("candidate capture DPR exceeds tile bound")
    tiles = []
    stitched = Image.new("RGBA", (width * dpr, height * dpr))
    for y in range(0, height, tile_edge):
        for x in range(0, width, tile_edge):
            tw, th = min(tile_edge, width - x), min(tile_edge, height - y)
            rectangle = {"x": x, "y": y, "width": tw, "height": th}
            tile_path = cell_dir / f"candidate-tile-{x}-{y}.png"
            page.screenshot(path=tile_path, clip=rectangle, omit_background=True,
                            timeout=tb._PAGE_BUDGET_MS)
            receipt = tb.build_png_receipt(out_dir, tile_path, (tw, th), dpr)
            with Image.open(tile_path) as tile:
                stitched.paste(tile.convert("RGBA"), (x * dpr, y * dpr))
            tiles.append({"css_clip": rectangle, "png": receipt})
            if observe() != before:
                raise ValueError("candidate observation changed during tiled capture")
    if sum(t["css_clip"]["width"] * t["css_clip"]["height"] for t in tiles) != width * height:
        raise ValueError("candidate tile coverage mismatch")
    after = observe()
    if after != before or page.evaluate("() => window.devicePixelRatio") != dpr:
        raise ValueError("candidate observation or DPR changed during tiled capture")
    stitched.save(candidate)
    return {
        "mode": "tiled",
        "device_pixel_ratio": dpr,
        "device_tile_edge": SCREENSHOT_TILE_DEVICE_EDGE,
        "whole_diagnostic": whole_receipt,
        "tiles": tiles,
        "observation_before": before,
        "observation_after": after,
        "stitched": tb.build_png_receipt(out_dir, candidate, canvas_css, dpr),
    }


def refresh_runtime(original, destination, expected_sha256):
    from starplot.interactive.web_export import _escape_inline_script

    content = Path(original).read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError("original candidate hash mismatch")
    assets = {}
    for name, marker in RUNTIME.items():
        if content.count(marker) != 1:
            raise ValueError(f"cannot uniquely identify embedded {name}")
        start = content.rfind(b"(function (global) {", 0, content.index(marker))
        end = content.index(b"</script>", start)
        if start < 0 or b"<script" in content[start:end]:
            raise ValueError("runtime script boundary mismatch")
        path = ROOT / "src/starplot/interactive/assets" / name
        fresh = _escape_inline_script(path.read_text(encoding="utf-8")).encode()
        assets[name] = {
            "sha256": _hash(path),
            "embedded_sha256": hashlib.sha256(fresh).hexdigest(),
            "old_embedded_sha256": hashlib.sha256(content[start:end]).hexdigest(),
        }
        content = content[:start] + fresh + content[end:]
    Path(destination).write_bytes(content)
    return {
        "original_sha256": expected_sha256,
        "current_sha256": hashlib.sha256(content).hexdigest(),
        "runtime": assets,
        "policy": "exact saved candidate with only inline runtime script replacement",
    }


class SourceRows:
    def __init__(self, count):
        self.centers = np.empty((count, 2), dtype=np.float64)
        self.radii = np.empty(count, dtype=np.float32)
        self.samples = {}
        self.count = 0

    def observe(self, node, row):
        meta = node["metadata"]
        if (
            row != self.count
            or row >= len(self.centers)
            or not meta
            or meta.get("type") != "star"
        ):
            raise ValueError("dense marker source identity mismatch")
        if node["source_call"]["ordinal"] != 0:
            raise ValueError("only the one authenticated dense star batch is supported")
        self.centers[row] = node["source_call"]["anchor"]
        self.radii[row] = node["source_call"]["size"] / 2
        if row % STRIDE == 0:
            self.samples[row] = meta
        self.count += 1

    def source_screen(self, source, state):
        points = self.centers + np.asarray(source.axes_box[:2])
        a, b, c, d, e, f = data_matrix(state, source.height)
        assert b == c == 0
        return points * [a, d] + [e, f]

    def choose(self, source, state, fixed_row=None):
        screen = self.source_screen(source, state)
        tree = cKDTree(screen)
        ids = np.asarray(
            list(self.samples) if fixed_row is None else [fixed_row], dtype=np.int64
        )
        local = self.centers[ids]
        _, _, aw, ah = source.axes_box
        normalized = (local - [aw / 2, ah / 2]) / [aw / 2, ah / 2]
        coords = screen[ids]
        _, _, width, height = state.figure_clip_css
        interior = (
            ((normalized**2).sum(1) < 0.70)
            & (coords[:, 0] > 80)
            & (coords[:, 0] < width - 80)
            & (coords[:, 1] > 80)
            & (coords[:, 1] < height - 80)
        )
        ids = ids[interior]
        coords = np.rint(screen[ids]).astype(int)
        ds, nn = tree.query(coords, k=2)
        for i in np.argsort(-ds[:, 1]):
            row = int(ids[i])
            point = coords[i]
            if nn[i, 0] != row or ds[i, 0] > self.radii[row] + 1.18 or ds[i, 1] < 3.2:
                continue
            near = tree.query_ball_point(point, 2 * math.sqrt(2))
            chosen = [r for r in near if np.max(np.abs(screen[r] - point)) <= 2]
            if chosen == [row]:
                return {
                    "row": row,
                    "pointer": point.tolist(),
                    "center": screen[row].tolist(),
                    "nearest_distance": float(ds[i, 0]),
                    "next_distance": float(ds[i, 1]),
                    "source_metadata": self.samples[row],
                }
        raise ValueError("no isolated reachable source row for 2px gestures")


EVENTS = """() => {
 const gd=document.getElementById('starplot-chart');window.denseProbes=[];
 function point(pt){const leaf=gd._starplotNativePlan.leaves.find(l=>l.layer.id===pt.data.meta.starplot_layer_id), names=leaf.layer.hover_fields;
   return {row:pt.starplotSourceRow??pt.data.meta.starplot_source_rows[pt.pointIndex],xy:[pt.x,pt.y],meta:Object.fromEntries(names.map((n,i)=>[n,pt.customdata[i]])),fields:names};}
 for(const kind of ['hover','click','selected'])gd.on('plotly_'+kind,e=>{
   if(!e?.points)return; const count=e.points.length;
   try{window.denseProbes.push({kind,count,trusted:e.event?.isTrusted===true,ms:performance.now(),grid:!!e._starplotGrid,shape:e.range?'box':e.lassoPoints?'lasso':null,
    points:count<=100?Array.from(e.points,point):[]});}catch(error){window.denseProbes.push({kind,error:String(error)});}
 });
}"""


def _clear(page):
    page.evaluate("window.__h3Physical=[];window.__h3Plotly=[];window.denseProbes=[]")


def _event(page, kind):
    page.wait_for_function(
        "kind=>window.denseProbes.some(e=>e.kind===kind)", arg=kind, timeout=15000
    )
    return page.evaluate(
        "kind=>({...window.denseProbes.filter(e=>e.kind===kind).at(-1),physical:window.__h3Physical})",
        kind,
    )


def verify_event(event, target, source_xy, shape=None):
    if event.get("count") != 1 or len(event.get("points", [])) != 1:
        raise ValueError(f"expected one source identity: {event}")
    got = event["points"][0]
    expected = target["source_metadata"].copy()
    extras = set(got["meta"]) - set(expected)
    if extras - {"name", "bayer"} or any(got["meta"][k] != "" for k in extras):
        raise ValueError("unexpected metadata padding")
    expected.update({k: "" for k in extras})
    if (
        got["row"] != target["row"]
        or got["meta"] != expected
        or np.linalg.norm(np.asarray(got["xy"]) - source_xy) >= 0.001
    ):
        raise ValueError(f"source identity mismatch: {event}")
    if shape and (event.get("shape") != shape or not event.get("trusted")):
        raise ValueError("selection event is not the expected trusted gesture")
    expected_types = (
        {"pointermove"} if event["kind"] == "hover" else {"pointerdown", "pointerup"}
    )
    trusted = {
        p["type"]
        for p in event["physical"]
        if p["is_trusted"]
        and np.linalg.norm(np.asarray([p["clientX"], p["clientY"]]) - target["pointer"])
        <= (4 if shape else 1)
    }
    if not expected_types <= trusted:
        raise ValueError("missing trusted physical source gesture")


def _probe(page, target, source_xy):
    x, y = target["pointer"]
    events = []
    page.mouse.move(2, 2)
    page.wait_for_timeout(40)
    _clear(page)
    page.mouse.move(x, y)
    event = _event(page, "hover")
    events.append(event)
    verify_event(event, target, source_xy)
    _clear(page)
    page.mouse.click(x, y)
    event = _event(page, "click")
    events.append(event)
    verify_event(event, target, source_xy)
    for shape, key, path in [
        ("box", "Shift", [(x - 2, y - 2), (x + 2, y + 2)]),
        ("lasso", "Alt", [(x - 2, y), (x, y - 2), (x + 2, y), (x, y + 2), (x - 2, y)]),
    ]:
        _clear(page)
        page.mouse.move(*path[0])
        page.keyboard.down(key)
        try:
            page.mouse.down()
            for point in path[1:]:
                page.mouse.move(*point, steps=2)
            page.mouse.up()
        finally:
            page.keyboard.up(key)
        event = _event(page, "selected")
        events.append(event)
        verify_event(event, target, source_xy, shape)
        page.keyboard.press("Escape")
    page.mouse.move(2, 2)
    return events


def reference_state(source, name, obs, dpr):
    resized = name in ("figure_resize_api", "resize_pan", "final_reset")
    if resized:
        w, h = (obs["layout_css"][k] for k in ("width", "height"))
        axes = tuple(
            v * (w / round(source.width) if i % 2 == 0 else h / round(source.height))
            for i, v in enumerate(source.axes_box)
        )
        policy = "raw-figure-target-v1"
        scale = (w / source.width, h / source.height)
    else:
        w, h = source.width, source.height
        axes = source.axes_box
        policy = "raw-initial-v1"
        scale = (1, 1)
    return ReferenceState(
        name,
        source.svg_sha256,
        source.snapshot_sha256,
        tuple(obs["x_range"]),
        tuple(obs["y_range"]),
        axes,
        (0, 0, w, h),
        (math.ceil(max(w, source.width)), math.ceil(max(h, source.height))),
        scale,
        policy,
        dpr,
    )


def source_binding(source):
    return {
        "svg_sha256": source.svg_sha256,
        "snapshot_sha256": source.snapshot_sha256,
        "source_input_sha256": source.source_input_sha256,
        "candidate_input_sha256": source.candidate_input_sha256,
        "generation_sha256": source.generation_sha256,
        "rows": source.rows,
    }


def _json_value(value):
    return json.loads(json.dumps(value))


class ReferenceReuse:
    """Reuse only source reference evidence, never prior candidate or gestures."""

    def __init__(self, evidence, source, browser_version):
        path = Path(evidence).resolve(strict=True)
        if path.is_dir():
            path = path / "dense-browser-evidence.json"
        raw = path.read_bytes()
        prior = json.loads(raw)
        self.provenance = {
            "receipt": str(path),
            "receipt_sha256": hashlib.sha256(raw).hexdigest(),
        }
        self.root = path.parent
        self.source = source
        if prior.get("source") != source_binding(source):
            raise ValueError("prior reference source/input binding differs")
        if prior.get("browser_version") != browser_version:
            raise ValueError("prior reference browser version differs")
        self.cells = {}
        for cell in prior["cells"]:
            key = (cell["dpr"], cell["state"])
            if key in self.cells:
                raise ValueError("duplicate prior reference cell")
            self.cells[key] = cell

    def reuse(self, state, target, cell_dir):
        """Validate exact source, state, sidecar, pixel bytes and target first.

        If validation fails the caller may generate the native reference from
        scratch. A match copies only the source PNG plus sidecar; every
        candidate screenshot, diff and physical event is taken afresh.
        """
        cell = self.cells.get((state.dpr, state.name))
        if cell is None or cell.get("errors") != []:
            raise ValueError("prior reference cell absent or failed")
        state_value = _json_value(asdict(state))
        if cell.get("reference_state") != state_value:
            raise ValueError("prior reference state differs")
        key_path = Path(f"dpr{state.dpr}") / state.name
        prior_png = (self.root / key_path / "reference.png").resolve(strict=True)
        sidecar_path = (self.root / key_path / "reference.json").resolve(strict=True)
        if not prior_png.is_relative_to(self.root) or not sidecar_path.is_relative_to(
            self.root
        ):
            raise ValueError("prior reference file escaped its evidence root")
        old_receipt = cell["screenshots"]["reference"]
        got_receipt = tb.build_png_receipt(
            self.root, prior_png, state.canvas_css, state.dpr
        )
        if got_receipt != old_receipt:
            raise ValueError("prior reference PNG receipt/hash differs")
        sidecar_raw = sidecar_path.read_bytes()
        sidecar = json.loads(sidecar_raw)
        source = self.source
        data = data_matrix(state, source.height)
        paper = paper_matrix(state)
        t = (1, 0, 0, 1, *source.axes_box[:2])
        expected = {
            "source_svg_sha256": source.svg_sha256,
            "source_snapshot_sha256": source.snapshot_sha256,
            "source_input_sha256": source.source_input_sha256,
            "candidate_input_sha256": source.candidate_input_sha256,
            "generation_sha256": source.generation_sha256,
            "rows": source.rows,
            "state": state_value,
            "policy": "dense-source-circle-stream-v1",
            "data_matrix": list(data),
            "paper_matrix": list(paper),
            "glyph_center_matrix": list(multiply(multiply(inverse(t), data), t)),
            "fonts": [],
            "transparent_padding_css": [
                state.canvas_css[0] - state.figure_clip_css[2],
                state.canvas_css[1] - state.figure_clip_css[3],
            ],
        }
        if any(sidecar.get(k) != value for k, value in expected.items()):
            raise ValueError(
                "prior reference sidecar differs from independently computed state"
            )
        if any(
            not re.fullmatch(r"[a-f0-9]{64}", str(sidecar.get(key)))
            for key in ("svg_sha256", "html_sha256")
        ):
            raise ValueError("prior reference sidecar markup hashes missing")
        old_target = cell.get("target", {})
        if any(old_target.get(k) != v for k, v in target.items()):
            raise ValueError("prior reference source target differs")
        reference_center = old_target.get("reference_center")
        if (
            not isinstance(reference_center, list)
            or len(reference_center) != 2
            or not all(
                isinstance(v, (int, float)) and math.isfinite(v)
                for v in reference_center
            )
            or np.linalg.norm(np.asarray(reference_center) - target["center"]) > 1
        ):
            raise ValueError(
                "prior reference DOM center differs from independent target"
            )
        # The old driver did not retain a sidecar byte receipt; validate its
        # semantic fields above and bind its actual immutable bytes here. New
        # receipts additionally bind this field for subsequent reuse.
        sidecar_hash = hashlib.sha256(sidecar_raw).hexdigest()
        if cell.get("reference_sidecar_sha256", sidecar_hash) != sidecar_hash:
            raise ValueError("prior reference sidecar hash differs")
        shutil.copyfile(prior_png, cell_dir / "reference.png")
        if _hash(cell_dir / "reference.png") != got_receipt["sha256"]:
            raise ValueError("prior reference PNG changed during copy")
        (cell_dir / "reference.json").write_bytes(sidecar_raw)
        target["reference_center"] = reference_center
        return {
            **self.provenance,
            "prior_cell": [state.dpr, state.name],
            "prior_reference_png_sha256": got_receipt["sha256"],
            "prior_reference_sidecar_sha256": sidecar_hash,
        }


def _navigation(page, name, resize, viewport):
    if name in ("pan", "wheel_zoom", "reset", "resize_pan", "final_reset"):
        x, y = tb.select_unshielded_drag_origin(
            page.evaluate(tb._CANDIDATE_DRAG_POINTS_JS)
        )
        page.mouse.move(x, y)
        if name == "wheel_zoom":
            page.mouse.wheel(0, 120)
        elif name.endswith("reset"):
            page.mouse.dblclick(x, y)
        else:
            page.mouse.down()
            page.mouse.move(
                x + (42 if name == "pan" else 36),
                y + (32 if name == "pan" else 28),
                steps=8,
            )
            page.mouse.up()
    elif name == "viewport_resize_fixed":
        page.set_viewport_size({"width": viewport[0] - 60, "height": viewport[1] - 60})
    elif name == "figure_resize_api":
        page.evaluate(
            'size=>Plotly.relayout("starplot-chart",{width:size[0],height:size[1]})',
            resize,
        )
    else:
        page.mouse.move(1, 1)


def run(source_dir, out_dir, *, reuse_reference_evidence=None):
    from playwright.sync_api import sync_playwright

    from starplot.cli import create_server

    source_dir = Path(source_dir).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=False)
    receipt = out_dir / "dense-browser-evidence.json"
    result = {
        "status": "UNVERIFIED",
        "visual_review": "pending independent screenshot review",
        "cells": [],
        "errors": [],
    }
    try:
        rows = SourceRows(COUNT)
        source = authenticate_dense_catalog(
            source_dir, expected_rows=COUNT, root=ROOT, marker_observer=rows.observe
        )
        assert rows.count == COUNT and all(
            k in rows.samples[0] for k in ("name", "bayer")
        )
        gen = json.loads((source_dir.parent / "generation.json").read_text())
        binding = gen["bindings"][0]
        original = source_dir.parent / "candidate" / Path(binding["html_path"]).name
        result["candidate_binding"] = refresh_runtime(
            original, out_dir / "candidate.html", binding["html_sha256"]
        )
        result.update(
            source=source_binding(source),
            optional_padding_witness={"row": 0, "metadata": rows.samples[0]},
            git_sha=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip(),
            source_tree_dirty=bool(
                subprocess.check_output(
                    ["git", "status", "--porcelain", "--", "src"], cwd=ROOT, text=True
                ).strip()
            ),
        )
        viewport = (math.ceil(source.width) + 240, math.ceil(source.height) + 240)
        resize = (round(source.width * 0.85), round(source.height * 0.70))
        tb.validate_resize_target((source.width, source.height), resize)
        server = create_server(out_dir, port=0)
        url = f"http://127.0.0.1:{server.server_port}/"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as pw:
                browser = tb._launch_browser(pw)
                result["browser_version"] = browser.version
                reuse = None
                if reuse_reference_evidence is not None:
                    try:
                        reuse = ReferenceReuse(
                            reuse_reference_evidence, source, browser.version
                        )
                        result["reference_reuse"] = reuse.provenance
                    except (KeyError, OSError, TypeError, ValueError) as exc:
                        result["reference_reuse"] = {"disabled": str(exc)}
                for dpr in (1, 2):
                    context = browser.new_context(
                        viewport={"width": viewport[0], "height": viewport[1]},
                        device_scale_factor=dpr,
                    )
                    blocked = []
                    page_errors = []

                    def route_factory(bucket):
                        def route(request):
                            if tb._local_or_nonnetwork(
                                request.request.url, server.server_port
                            ):
                                request.continue_()
                            else:
                                bucket.append(request.request.url)
                                request.abort()

                        return route

                    context.route("**/*", route_factory(blocked))
                    page = context.new_page()
                    page.on(
                        "pageerror",
                        lambda exc, bucket=page_errors: bucket.append(str(exc)),
                    )
                    page.goto(
                        url + "candidate.html",
                        wait_until="networkidle",
                        timeout=tb._PAGE_BUDGET_MS,
                    )
                    page.wait_for_function(
                        "document.body.dataset.starplotRendered === 'true'",
                        timeout=tb._PAGE_BUDGET_MS,
                    )
                    page.evaluate(tb._INSTALL_LISTENERS_JS)
                    page.evaluate(EVENTS)
                    initial = resized = previous = None
                    fixed_row = None
                    for name in tb.STATES_ORDER:
                        cell_dir = out_dir / f"dpr{dpr}" / name
                        cell_dir.mkdir(parents=True)
                        cell = {"dpr": dpr, "state": name, "errors": []}
                        result["cells"].append(cell)
                        try:
                            _clear(page)
                            start = page.evaluate("performance.now()")
                            _navigation(page, name, resize, viewport)
                            page.wait_for_timeout(350)
                            page.wait_for_function(
                                tb._SETTLED_JS, arg=start, timeout=tb._PAGE_BUDGET_MS
                            )
                            page.evaluate(
                                "()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))"
                            )
                            page.wait_for_function(
                                tb._GRID_WARM_JS, timeout=tb._PAGE_BUDGET_MS
                            )
                            cell["navigation"] = page.evaluate(
                                "()=>({physical:window.__h3Physical,plotly:window.__h3Plotly})"
                            )
                            physical_types = {
                                event["type"]
                                for event in cell["navigation"]["physical"]
                                if event["is_trusted"]
                            }
                            required_physical = (
                                {"pointermove", "pointerdown", "pointerup"}
                                if name in ("pan", "resize_pan")
                                else {"wheel"}
                                if name == "wheel_zoom"
                                else {"dblclick", "pointerdown", "pointerup"}
                                if name in ("reset", "final_reset")
                                else set()
                            )
                            if not required_physical <= physical_types:
                                cell["errors"].append(
                                    "missing trusted navigation gesture"
                                )
                            page.mouse.move(1, 1)
                            page.wait_for_timeout(40)
                            obs = page.evaluate(tb._OBSERVE_STATE_JS)
                            cell["observation"] = obs
                            cell["dense_runtime"] = page.evaluate("""() => {
                              const gd=document.getElementById('starplot-chart');
                              const item=gd._starplotNativeState.leaves.find(i=>i.leaf.spec.kind==='markers-dense');
                              return {rows:item.leaf.spec.rows.length,atlas:!!item.atlasPaint};
                            }""")
                            if cell["dense_runtime"]["rows"] != COUNT:
                                cell["errors"].append(
                                    "candidate catalog row count mismatch"
                                )
                            if name == "initial":
                                initial = obs
                            if name == "figure_resize_api":
                                resized = obs
                            if (
                                name in ("pan", "resize_pan", "wheel_zoom")
                                and previous is not None
                                and all(
                                    np.allclose(
                                        obs[axis], previous[axis], atol=1e-8, rtol=0
                                    )
                                    for axis in ("x_range", "y_range")
                                )
                            ):
                                cell["errors"].append(
                                    "physical navigation did not change axis ranges"
                                )
                            previous = obs
                            state = reference_state(source, name, obs, dpr)
                            cell["reference_state"] = asdict(state)
                            cell["errors"].extend(
                                tb.enforce_driver_rules(
                                    cell_state=name,
                                    reference_state_name=state.name,
                                    observation=obs,
                                    frame={
                                        "figure_clip_css": list(state.figure_clip_css)
                                    },
                                    initial_observation=initial,
                                    resized_observation=resized,
                                )
                            )
                            if not np.allclose(
                                obs["axes_box_observed_css"],
                                state.axes_box_css,
                                atol=1e-4,
                                rtol=0,
                            ):
                                cell["errors"].append(
                                    "independent axes geometry mismatch"
                                )
                            if (
                                name == "viewport_resize_fixed"
                                and obs["layout_css"] != initial["layout_css"]
                            ):
                                cell["errors"].append(
                                    "viewport resize changed figure size"
                                )
                            if name in (
                                "pan",
                                "wheel_zoom",
                                "resize_pan",
                                "reset",
                                "final_reset",
                            ) and not any(
                                e["type"] == "plotly_relayout"
                                for e in cell["navigation"]["plotly"]
                            ):
                                cell["errors"].append(
                                    "missing relayout navigation evidence"
                                )
                            clip = {
                                "x": 0,
                                "y": 0,
                                "width": state.canvas_css[0],
                                "height": state.canvas_css[1],
                            }
                            cell["candidate_capture"] = _capture_candidate(
                                page, out_dir, cell_dir, state.canvas_css, dpr
                            )
                            target = rows.choose(source, state, fixed_row=fixed_row)
                            fixed_row = target["row"]
                            reused = False
                            if reuse is not None:
                                try:
                                    cell["reused_reference"] = reuse.reuse(
                                        state, target, cell_dir
                                    )
                                    reused = True
                                except (
                                    KeyError,
                                    OSError,
                                    TypeError,
                                    ValueError,
                                ) as exc:
                                    cell["reference_reuse_fallback"] = str(exc)
                            if not reused:
                                # Keep actual source markup scratch per state and hash-bound sidecar.
                                with tempfile.TemporaryDirectory(
                                    prefix="ref-", dir=cell_dir
                                ) as scratch:
                                    artifact = build_dense_catalog_reference(
                                        source, state, Path(scratch) / "source"
                                    )
                                    shutil.copyfile(
                                        Path(artifact.sidecar_path),
                                        cell_dir / "reference.json",
                                    )
                                    ref = context.new_page()
                                    try:
                                        ref.goto(
                                            url
                                            + Path(artifact.html_path)
                                            .relative_to(out_dir)
                                            .as_posix(),
                                            wait_until="load",
                                            timeout=tb._PAGE_BUDGET_MS,
                                        )
                                        ref.screenshot(
                                            path=cell_dir / "reference.png",
                                            clip=clip,
                                            omit_background=True,
                                            timeout=tb._PAGE_BUDGET_MS,
                                        )
                                        reference_center = ref.evaluate(
                                            'row=>{const e=document.querySelector("#stars").children[row],r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}',
                                            target["row"],
                                        )
                                        target["reference_center"] = reference_center
                                        if (
                                            np.linalg.norm(
                                                np.asarray(reference_center)
                                                - target["center"]
                                            )
                                            > 1
                                        ):
                                            raise ValueError(
                                                "streamed native reference marker center mismatch"
                                            )
                                    finally:
                                        ref.close()
                            cell["reference_sidecar_sha256"] = _hash(
                                cell_dir / "reference.json"
                            )
                            cell["metrics"] = tb._save_diff_and_crop(
                                cell_dir / "candidate.png",
                                cell_dir / "reference.png",
                                cell_dir / "diff.png",
                            )
                            cell["screenshots"] = {
                                k: tb.build_png_receipt(
                                    out_dir,
                                    cell_dir / (k + ".png"),
                                    state.canvas_css,
                                    dpr,
                                )
                                for k in ("candidate", "reference", "diff")
                            }
                            x, y = target["pointer"]
                            cell["crops"] = {
                                "isolated-marker": tb._write_crop_triple(
                                    out_dir,
                                    cell_dir,
                                    "isolated-marker",
                                    (x - 48, y - 48, x + 48, y + 48),
                                    state.canvas_css,
                                    dpr,
                                    [str((1, 1, 1, target["row"]))],
                                )
                            }
                            # Source map center and right boundary are stable,
                            # meaningful dense-field/clip regions independent
                            # of candidate pixels. Apply the same reference D.
                            a, _, _, d, e, f = data_matrix(state, source.height)
                            ax, ay, aw, ah = source.axes_box
                            for category, cx, cy in [
                                ("center-field", ax + aw / 2, ay + ah / 2),
                                ("clip-edge", ax + aw, ay + ah / 2),
                            ]:
                                xx, yy = a * cx + e, d * cy + f
                                if (
                                    0 <= xx < state.figure_clip_css[2]
                                    and 0 <= yy < state.figure_clip_css[3]
                                ):
                                    cell["crops"][category] = tb._write_crop_triple(
                                        out_dir,
                                        cell_dir,
                                        category,
                                        (
                                            int(xx) - 64,
                                            int(yy) - 64,
                                            int(xx) + 64,
                                            int(yy) + 64,
                                        ),
                                        state.canvas_css,
                                        dpr,
                                        [
                                            str(
                                                (1, 1, 1)
                                                if category == "center-field"
                                                else (1, 0, 0, 0)
                                            )
                                        ],
                                    )
                            cell["target"] = target
                            source_xy = rows.centers[target["row"]] + [
                                source.axes_box[0],
                                source.axes_box[1],
                            ]
                            source_xy[1] = source.height - source_xy[1]
                            cell["identity"] = _probe(page, target, source_xy)
                            page.wait_for_timeout(500)
                        except Exception as exc:  # noqa: BLE001 - retain per-state failures
                            cell["errors"].append(f"{type(exc).__name__}: {exc}")
                        print(dpr, name, cell["errors"] or "captured", flush=True)
                        receipt.write_text(json.dumps(result, indent=2))
                    result["errors"].extend(blocked + page_errors)
                    context.close()
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
        result["status"] = (
            "UNVERIFIED"
            if len(result["cells"]) == 16
            and not result["errors"]
            and all(not c["errors"] for c in result["cells"])
            else "FAIL"
        )
    except Exception as exc:
        result["status"] = "FAIL"
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        raise
    finally:
        receipt.write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--reuse-reference-evidence", type=Path)
    args = parser.parse_args()
    outcome = run(
        args.source_dir,
        args.out_dir,
        reuse_reference_evidence=args.reuse_reference_evidence,
    )
    raise SystemExit(outcome["status"] == "FAIL")
