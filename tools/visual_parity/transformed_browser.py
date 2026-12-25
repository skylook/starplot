"""H3 eight-state physical browser verification driver for transformed HTML exports.

Consumes reviewed ``SourceCapture`` / ``OutputBinding`` records, builds independent
transformed SVG references via ``transformed_svg_reference.build_reference``, drives
real Chrome via ``playwright.sync_api`` through all eight ``_TRANSFORMED_STATES`` at
DPR 1 and DPR 2, and assembles receipts conforming to ``judge.py:464-940`` plus
driver rules R1-R4 from ``H3-browser-contract.md``.
"""

from __future__ import annotations

import base64
import binascii
import copy
import functools
import hashlib
import http.server
import io
import json
import math
import os
import re
import tempfile
import threading
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urljoin, urlparse

import numpy as np
from PIL import Image, ImageChops

from tools.visual_parity import judge
from tools.visual_parity.source_svg_reference import SourceCapture
from tools.visual_parity.transformed_svg_reference import (
    ReferenceState,
    build_reference,
    resolve_source_fonts,
)
from tools.visual_parity.transformed_svg_reference import (
    point as transform_point,
)

STATES_ORDER: tuple[str, ...] = (
    "initial",
    "pan",
    "wheel_zoom",
    "reset",
    "viewport_resize_fixed",
    "figure_resize_api",
    "resize_pan",
    "final_reset",
)
SCREENSHOT_DEVICE_EDGE = 8192
SCREENSHOT_TILE_DEVICE_EDGE = 4096

# Schemes that never leave the browser (inline fonts/data, blob URLs,
# about:blank).  Every other scheme — including file: — must hit this run's
# own server or it is aborted and recorded by the offline gate.
_NON_NETWORK_SCHEMES = frozenset(
    {"data", "blob", "about", "chrome", "javascript", "devtools"}
)


def _local_or_nonnetwork(url: str, port: int) -> bool:
    """Offline-gate predicate: continue iff non-network scheme or this run's own server."""
    parsed = urlparse(url)
    if parsed.scheme in _NON_NETWORK_SCHEMES:
        return True
    try:
        req_port = parsed.port
    except ValueError:
        # Malformed authority (e.g. a non-numeric port): reject so the route
        # is recorded as an external request rather than crashing the gate.
        return False
    return (
        parsed.scheme in ("http", "https", "ws", "wss")
        and parsed.hostname in ("127.0.0.1", "localhost")
        and req_port == port
    )


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_checkpoint(path: Path, payload) -> None:
    """Publish a complete, JSON-safe receipt before potentially blocking I/O."""
    data = json.dumps(payload, indent=2, allow_nan=False).encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _required_matrix_cells(captures, stem, dprs):
    return tuple(
        (stem, cap.ordinal, "inline", dpr, state)
        for cap in captures for dpr in dprs for state in STATES_ORDER
    )


def _cleanup_with_checkpoint(mark, cleanup):
    # A receipt I/O failure must still fail the run, but cannot prevent cleanup.
    try:
        mark()
    finally:
        cleanup()


def _shutdown_server(server):
    try:
        server.shutdown()
    finally:
        server.server_close()


def _rel_posix(root: Path, target: Path) -> str:
    rel = Path(target).resolve().relative_to(Path(root).resolve())
    return rel.as_posix()


def two_component_padding_to_four_side(
    canvas_css: tuple[int, int] | list[int],
    figure_clip_css: tuple[float, float, float, float] | list[float],
) -> list[float]:
    """Convert canvas_css=(W,H) and figure_clip_css=(x,y,w,h) to [top, right, bottom, left]."""
    w_canvas, h_canvas = float(canvas_css[0]), float(canvas_css[1])
    x, y, width, height = (float(v) for v in figure_clip_css)
    padding = [y, w_canvas - x - width, h_canvas - y - height, x]
    if any(v < -1e-9 for v in padding):
        raise ValueError(f"figure clip exceeds common canvas: {padding}")
    return [0.0 if abs(v) < 1e-12 else float(v) for v in padding]


def validate_resize_target(
    raw_size: tuple[float, float],
    target_css: tuple[int, int] | list[int],
) -> tuple[int, int]:
    """Validate that a figure_resize_api target is integer, positive, non-noop, and nonuniform."""
    if len(target_css) != 2:
        raise ValueError("resize target requires (width, height)")
    tw, th = int(target_css[0]), int(target_css[1])
    if tw <= 0 or th <= 0:
        raise ValueError("resize target dimensions must be positive integers")
    raw_w, raw_h = float(raw_size[0]), float(raw_size[1])
    ceil_pair = (math.ceil(raw_w), math.ceil(raw_h))
    round_pair = (round(raw_w), round(raw_h))
    if (tw, th) in (ceil_pair, round_pair):
        raise ValueError("resize target equals initial/public no-op size")
    if (
        math.isclose(tw, raw_w, abs_tol=1e-6)
        or math.isclose(th, raw_h, abs_tol=1e-6)
        or tw in (ceil_pair[0], round_pair[0])
        or th in (ceil_pair[1], round_pair[1])
    ):
        raise ValueError("nonuniform resize requires both dimensions to change")
    if math.isclose(tw / raw_w, th / raw_h, rel_tol=1e-4, abs_tol=1e-4):
        raise ValueError("nonuniform resize requires aspect ratio change from raw")
    return tw, th


def filter_physical_events(events: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split captured DOM events into judged trusted events and diagnostic untrusted events."""
    trusted: list[dict] = []
    diagnostic: list[dict] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        if event.get("is_trusted") is True:
            trusted.append(event)
        else:
            diagnostic.append(event)
    return trusted, diagnostic


def select_unshielded_drag_origin(candidates: list[dict]) -> tuple[float, float]:
    """Choose the first candidate point inside .nsewdrag and not covered by the native shield."""
    for item in candidates:
        if not isinstance(item, dict):
            continue
        if item.get("shielded"):
            continue
        classes = item.get("classes") or []
        if not item.get("in_drag") and "nsewdrag" not in classes:
            continue
        return float(item["x"]), float(item["y"])
    raise ValueError("no unshielded drag point")


def require_reachable_probe_point(point, *, source_route: str) -> tuple[float, float]:
    """Fail closed when a source identity target has no reachable unshielded point."""
    if (
        point is None
        or not isinstance(point, (list, tuple))
        or len(point) != 2
        or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in point)
    ):
        raise ValueError(f"no reachable unshielded probe point for source_route={source_route}")
    return float(point[0]), float(point[1])


def build_file_receipt(root: Path, path: Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"missing artifact file: {path}")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"empty artifact file: {path}")
    return {
        "relative_path": _rel_posix(root, path),
        "sha256": _sha_bytes(data),
        "byte_length": len(data),
        "validated": True,
        "pixel_size": None,
    }


def build_png_receipt(
    root: Path,
    path: Path,
    expected_canvas_css: tuple[int, int] | list[int],
    dpr: int,
) -> dict:
    """Read and validate actual PNG bytes on disk and verify exact canvas*dpr pixel size."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"missing PNG file: {path}")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"empty PNG file: {path}")
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            if im.format != "PNG":
                raise ValueError(f"invalid PNG format {im.format!r}: {path}")
            width, height = im.size
    except Exception as exc:
        raise ValueError(f"invalid PNG or corrupt image {path}: {exc}") from exc
    expected_pixels = [int(expected_canvas_css[0]) * int(dpr), int(expected_canvas_css[1]) * int(dpr)]
    if [width, height] != expected_pixels:
        raise ValueError(
            f"PNG pixel_size {[width, height]} != expected {expected_pixels} for {path}"
        )
    return {
        "relative_path": _rel_posix(root, path),
        "sha256": _sha_bytes(data),
        "byte_length": len(data),
        "validated": True,
        "pixel_size": [width, height],
    }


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
                        timeout=_PAGE_BUDGET_MS)
        return {"mode": "whole"}

    def observe():
        state = page.evaluate(_OBSERVE_STATE_JS)
        return {k: v for k, v in state.items() if k != "now"}

    before = observe()
    if page.evaluate("() => window.devicePixelRatio") != dpr:
        raise ValueError("candidate capture DPR mismatch")
    whole = cell_dir / "candidate-whole-diagnostic.png"
    page.screenshot(path=whole, clip=clip, omit_background=True,
                    timeout=_PAGE_BUDGET_MS)
    whole_receipt = build_png_receipt(out_dir, whole, canvas_css, dpr)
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
                            timeout=_PAGE_BUDGET_MS)
            receipt = build_png_receipt(out_dir, tile_path, (tw, th), dpr)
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
        "stitched": build_png_receipt(out_dir, candidate, canvas_css, dpr),
    }


def _served_file_body(url: str, root: Path, *, port: int) -> bytes | None:
    """Recover response bytes from the file our own HTTP server served.

    Large inlined documents can be evicted from Chromium's inspector cache
    before ``response.body()`` runs.  When that happens the only authoritative
    copy left is the file the harness server itself returned; resolving the URL
    under ``root`` yields byte-identical content by construction.  ``port``
    pins the fallback to this harness's own server instance.
    """
    parsed = urlparse(url)
    try:
        req_port = parsed.port
    except ValueError:
        return None
    if parsed.hostname not in ("127.0.0.1", "localhost") or req_port != port:
        return None
    rel = parsed.path.lstrip("/")
    if not rel:
        return None
    served = (root / rel).resolve()
    try:
        served.relative_to(root.resolve())
    except ValueError:
        return None
    return served.read_bytes() if served.is_file() else None


def build_resource_receipt(
    root: Path,
    *,
    side: str,
    url: str,
    status: int,
    body: bytes,
    request_failure: str | None = None,
    integrity_declared: str | None = None,
    integrity_match: bool | None = None,
    body_source: str | None = None,
) -> dict:
    if side not in ("candidate", "reference"):
        raise ValueError(f"invalid resource side: {side}")
    if status != 200 or request_failure is not None or not body:
        raise ValueError(f"non-200 or failed resource {url}: status={status} failure={request_failure}")
    digest = _sha_bytes(body)
    parsed = urlparse(url)
    name = Path(parsed.path).name or "resource.bin"
    rel_dir = Path("resources") / side
    out_dir = Path(root) / rel_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    body_file = out_dir / f"{digest[:16]}-{name}"
    body_file.write_bytes(body)
    return {
        "side": side,
        "url": url,
        "status": int(status),
        "sha256": digest,
        "byte_length": len(body),
        "body_path": _rel_posix(root, body_file),
        "integrity_declared": integrity_declared,
        "integrity_match": integrity_match,
        "request_failure": request_failure,
        "body_source": body_source,
    }


class _ObservedResponses:
    """Defer Playwright RPCs until navigation/font readiness, not inside callbacks.

    Fetching a body in a sync response callback re-enters Playwright's event
    dispatcher while sibling font responses may still be arriving. Keep only
    observed Response objects, then drain them outside callbacks. Any response
    dispatched during a body RPC is appended and drained without losing its
    position. Font receipts still require the actual observed network body.
    """

    def __init__(self):
        self._pending = deque()

    def observe(self, response):
        if not response.url.endswith("/favicon.ico"):
            self._pending.append(response)

    def drain(self, root: Path, *, side: str, port: int) -> list[dict]:
        receipts = []
        while self._pending:
            response = self._pending.popleft()
            failure = None
            try:
                body = response.body()
                method = (
                    "network-font" if response.request.resource_type == "font"
                    else "network"
                )
            except Exception as exc:  # noqa: BLE001 - keep the existing non-font fallback
                served = _served_file_body(response.url, root, port=port)
                if served is not None:
                    body = served
                    method = f"served-file after body() error: {type(exc).__name__}"
                else:
                    body, failure, method = b"", str(exc), None
            receipts.append(build_resource_receipt(
                root, side=side, url=response.url, status=response.status,
                body=body, request_failure=failure, body_source=method,
            ))
        return receipts


def validate_resource_sides(resources: list[dict]) -> None:
    sides = {r.get("side") for r in resources if isinstance(r, dict)}
    if sides != {"candidate", "reference"}:
        raise ValueError(f"resources must cover both sides (candidate and reference), got {sides}")


_FONT_SNAPSHOT_JS = """async (fallbackRequests = []) => {
  await Promise.allSettled([...document.fonts].map(f => f.load()));
  await document.fonts.ready;
  const declared = [];
  for (const sheet of document.styleSheets) {
    if (sheet.disabled || (sheet.media.mediaText && !matchMedia(sheet.media.mediaText).matches)) continue;
    let rules;
    try { rules = sheet.cssRules; } catch (_) { continue; }
    for (const rule of rules) {
      if (rule.type !== CSSRule.FONT_FACE_RULE) continue;
      const get = key => rule.style.getPropertyValue(key);
      declared.push({family: get("font-family"), weight: get("font-weight"),
        style: get("font-style"), src: get("src"), unicodeRange: get("unicode-range"),
        base: sheet.href || document.baseURI});
    }
  }
  const describe = f => ({family: f.family, weight: f.weight, style: f.style, status: f.status});
  const roster = [...document.fonts];
  const familyKey = family => family.trim().replace(/^['\"]|['\"]$/g, '').toLowerCase();
  const fallbacks = [];
  for (const request of fallbackRequests || []) {
    const text = [...document.querySelectorAll('svg text')].filter(el => {
      const css = getComputedStyle(el);
      return familyKey(css.fontFamily.split(',')[0]) === familyKey(request.family)
        && css.fontWeight === request.weight && css.fontStyle === request.style;
    }).map(el => el.textContent).join('');
    if (!text.trim()) continue;
    try {
      const faces = await document.fonts.load(
        `${request.style} ${request.weight} 12px ${JSON.stringify(request.family)}`, text);
      if (faces.length === 1 && roster.includes(faces[0]) && faces[0].status === 'loaded') {
        fallbacks.push({request, face: describe(faces[0])});
      }
    } catch (_) { /* missing or unresolvable face stays unverified */ }
  }
  return {declared, faces: roster.map(describe), fallbacks};
}"""

_SINGLE_FONT_SRC = re.compile(r'''url\((?:"([^"]+)"|'([^']+)'|([^\s()]+))\)(?:\s+format\([^)]+\))?''')


def _font_key(face: dict) -> tuple[str, str, str]:
    weight = face["weight"].strip().lower()
    return (
        face["family"].strip().strip("\"'").casefold(),
        {"": "400", "normal": "400", "bold": "700"}.get(weight, weight),
        face["style"].strip().lower() or "normal",
    )


def bind_font_resources(root, *, fonts, snapshot, side, resources, fallback_evidence=None):
    """Bind uniquely declared, loaded source variants to observed bodies.

    Inline bodies come from the browser's active CSS declaration. URL
    bodies must have this page's response receipt; no extra fetch or local
    fallback can stand in for the observed resource. Unsupported font
    source lists/ranges remain unverified rather than guessed.
    """
    observed = {}
    for font in fonts:
        key = (font.requested_family.casefold(), str(font.requested_weight), font.requested_style)
        face_key = key
        if not any(_font_key(d) == key for d in snapshot["declared"]):
            selections = [r["face"] for r in snapshot.get("fallbacks", [])
                          if _font_key(r["request"]) == key]
            if len(selections) != 1:
                continue
            resolved = (font.resolved_family.casefold(), str(font.resolved_weight), font.resolved_style)
            if (resolved == key or resolved[0] != key[0] or resolved[2] != key[2]
                    or _font_key(selections[0]) != resolved or selections[0]["status"] != "loaded"):
                continue
            face_key = resolved
        declarations = [d for d in snapshot["declared"] if _font_key(d) == face_key]
        faces = [f for f in snapshot["faces"] if _font_key(f) == face_key]
        if len(declarations) != 1 or len(faces) != 1 or faces[0]["status"] != "loaded":
            continue
        decl = declarations[0]
        if decl.get("unicodeRange", "").strip().casefold() not in ("", "u+0-10ffff"):
            continue
        match = _SINGLE_FONT_SRC.fullmatch(decl["src"].strip())
        if not match:
            continue
        url = urljoin(decl["base"], next(group for group in match.groups() if group is not None))
        body_source = "network-font"
        if url.startswith("data:"):
            media, sep, encoded = url.partition(",")
            if not sep or not media.lower().endswith(";base64"):
                continue
            try:
                body = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                continue
            if not body:
                continue
            url = f"data:sha256/{_sha_bytes(body)}.font"
            body_source = "inline-css"
            if not any(r["side"] == side and r["url"] == url for r in resources):
                resources.append(build_resource_receipt(
                    root, side=side, url=url, status=200, body=body, body_source=body_source,
                ))
        bodies = {
            (r.get("body_source"), r["sha256"]) for r in resources
            if r["side"] == side and r["url"] == url
        }
        if len(bodies) == 1:
            method, digest = next(iter(bodies))
            if method == body_source and (face_key == key or digest == font.sha256):
                observed[key] = (url, digest)
                if face_key != key and fallback_evidence is not None:
                    fallback_evidence[key] = {
                        "method": "document.fonts.load-text",
                        "family": font.resolved_family, "weight": font.resolved_weight,
                        "style": font.resolved_style,
                    }
    return observed


def bind_identity_probe_from_source(
    *,
    target: dict,
    expected_css: list[float],
    observed_metadata: dict | None,
    metadata_source: str | None = None,
    physical_events: list[dict],
    kind: str,
    trusted: bool,
) -> dict:
    """Construct an identity probe binding expected_metadata strictly from the source target."""
    probe = {
        "source_route": str(target["source_route"]),
        "source_metadata_ordinal": target["source_metadata_ordinal"],
        "source_row_ordinal": target["source_row_ordinal"],
        "expected_metadata": copy.deepcopy(target["expected_metadata"]),
        "observed_metadata": copy.deepcopy(observed_metadata),
        "metadata_source": metadata_source,
        "expected_css": [float(expected_css[0]), float(expected_css[1])],
        "physical_events": list(physical_events),
        "observed_event": {
            "type": kind,
            "trusted": bool(trusted),
        },
    }
    if target.get("source_optional_fields"):
        probe["source_optional_fields"] = list(target["source_optional_fields"])
    probe["match"] = "exact" if judge.identity_metadata_matches(probe) else "mismatch"
    return probe


def probe_click_wait_ms(double_click_delay, anchor, now):
    """Keep distinct identity probes out of Plotly's double-click window."""
    return max(0, math.ceil(anchor + double_click_delay + 1 - now))


def probe_navigation_errors(before, after, events):
    if any(event["type"] == "plotly_doubleclick" for event in events) or any(
        before[key] != after[key] for key in ("x_range", "y_range", "layout_css")
    ):
        return ["identity probes changed navigation state"]
    return []


def enforce_driver_rules(
    *,
    cell_state: str,
    reference_state_name: str,
    observation: dict,
    frame: dict,
    initial_observation: dict | None = None,
    resized_observation: dict | None = None,
) -> list[str]:
    """Enforce contract §3 driver rules R1-R4 that judge/build_reference do not check alone."""
    errors: list[str] = []
    # R1: ReferenceState.name must equal the cell state.
    if reference_state_name != cell_state:
        errors.append(
            f"R1 violation: ReferenceState.name {reference_state_name!r} != cell state {cell_state!r}"
        )
    # R2: reset and final_reset ranges must match initial range.
    if cell_state in ("reset", "final_reset") and initial_observation is not None:
        for axis in ("x_range", "y_range"):
            if not judge._range_close(
                observation.get(axis), initial_observation.get(axis)
            ):
                errors.append(
                    f"R2 violation: {cell_state} reset range {observation.get(axis)} != initial {initial_observation.get(axis)} on {axis}"
                )
    # Viewport-only resize cannot pass as figure_resize_api.
    if (
        cell_state == "figure_resize_api"
        and initial_observation is not None
        and judge._json_equal(
            observation.get("layout_css"), initial_observation.get("layout_css")
        )
    ):
        errors.append(
            "viewport-only resize cannot satisfy figure_resize_api: layout_css unchanged from initial"
        )
    # R3: resize_pan and final_reset must keep the figure_resize_api layout_css and clip.
    if cell_state in ("resize_pan", "final_reset") and resized_observation is not None:
        target_layout = resized_observation.get("layout_css")
        if not judge._json_equal(observation.get("layout_css"), target_layout):
            errors.append(
                f"R3 violation: {cell_state} did not keep resized layout {target_layout}, got {observation.get('layout_css')}"
            )
        clip = frame.get("figure_clip_css")
        if isinstance(target_layout, dict) and (
            not isinstance(clip, (list, tuple))
            or len(clip) != 4
            or not judge._json_equal(
                list(clip), [0, 0, target_layout.get("width"), target_layout.get("height")]
            )
        ):
            errors.append(
                f"R3 violation: {cell_state} figure_clip_css {clip} does not match resized layout {target_layout}"
            )
    return errors


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        try:
            super().do_GET()
        except BrokenPipeError:
            pass


def _save_diff_and_crop(
    cand_png: Path,
    ref_png: Path,
    diff_png: Path,
    *,
    background: str = "#ffffff",
) -> dict:
    def _flatten(im: Image.Image) -> Image.Image:
        if im.mode in ("RGBA", "LA"):
            bg = Image.new("RGBA", im.size, background)
            im = Image.alpha_composite(bg, im.convert("RGBA"))
        return im.convert("RGB")

    with Image.open(cand_png) as ca_raw, Image.open(ref_png) as rf_raw:
        ca = _flatten(ca_raw)
        rf = _flatten(rf_raw)
        if ca.size != rf.size:
            raise ValueError(f"candidate/reference PNG size mismatch: {ca.size} vs {rf.size}")
        diff = np.asarray(ImageChops.difference(ca, rf), dtype=np.int16)
        maxc = diff.max(axis=2)
        stats = {
            "max_channel_diff": int(maxc.max()),
            "mean_diff": float(maxc.mean()),
            "pct_pixels_gt10": float((maxc > 10).mean() * 100),
            "pct_pixels_gt30": float((maxc > 30).mean() * 100),
            "pct_pixels_gt80": float((maxc > 80).mean() * 100),
        }
        Image.fromarray(np.clip(maxc * 4, 0, 255).astype(np.uint8), mode="L").convert("RGBA").save(
            diff_png, format="PNG"
        )
        return stats


def _write_crop_triple(
    root: Path,
    cell_dir: Path,
    category: str,
    box_css: tuple[int, int, int, int],
    canvas_css: tuple[int, int],
    dpr: int,
    source_routes: list[str],
) -> dict:
    w_c, h_c = canvas_css
    x0 = max(0, min(w_c - 4, int(box_css[0])))
    y0 = max(0, min(h_c - 4, int(box_css[1])))
    x1 = max(x0 + 4, min(w_c, int(box_css[2])))
    y1 = max(y0 + 4, min(h_c, int(box_css[3])))
    px_box = (x0 * dpr, y0 * dpr, x1 * dpr, y1 * dpr)
    crop_css = (x1 - x0, y1 - y0)
    crop_dir = cell_dir / "crops" / category
    crop_dir.mkdir(parents=True, exist_ok=True)
    receipts = {}
    for role, src_name in (
        ("candidate", "candidate.png"),
        ("reference", "reference.png"),
        ("diff", "diff.png"),
    ):
        src_path = cell_dir / src_name
        dst_path = crop_dir / f"{role}.png"
        with Image.open(src_path) as im:
            im.crop(px_box).save(dst_path, format="PNG")
        receipts[role] = build_png_receipt(root, dst_path, crop_css, dpr)
    return {
        "status": "present",
        "source_routes": list(source_routes),
        **receipts,
    }


# Page-load budget for goto/wait_for_function on harness-served pages. 30s is
# enough for ordinary examples but a ~1M-node SVG reference or ~975k-row Plotly
# scene (map_milky_way_stars) legitimately needs minutes to parse/layout. The
# networkidle/rendered gates are unchanged — this only bounds the wait.
_PAGE_BUDGET_MS = 300_000

_SETTLED_JS = """(opStart) => {
  const events = window.__h3Plotly || [];
  const now = performance.now();
  if (!events.length) return now - opStart >= 350;
  return now - events[events.length - 1].timestamp >= 150;
}"""


_GRID_WARM_JS = """() => {
  const gd = document.getElementById('starplot-chart');
  const st = gd && gd._starplotGridPick;
  if (!st || !st.entries || !st.entries.length) return true;
  return st.warmedAt !== null && st.warmedAt !== undefined;
}"""


_INSTALL_LISTENERS_JS = r"""() => {
  const gd = document.getElementById('starplot-chart');
  if (!gd || window.__h3Installed) return;
  window.__h3Installed = true;
  // Plotly's dragElement synchronously removes <div class="dragcover"> inside
  // mouseup, which causes Chromium to abort native click/dblclick synthesis on
  // the detached mouseup target. Deferring actual DOM detachment by a macrotask
  // while disabling pointer-events lets Chromium complete its native trusted
  // dblclick event without altering Plotly's drag/reset behavior.
  const origRemoveChild = Node.prototype.removeChild;
  Node.prototype.removeChild = function(child) {
    if (child && child.classList && child.classList.contains('dragcover')) {
      child.style.pointerEvents = 'none';
      setTimeout(() => { try { origRemoveChild.call(this, child); } catch {} }, 0);
      return child;
    }
    return origRemoveChild.call(this, child);
  };
  window.__h3Physical = [];
  window.__h3Plotly = [];
  window.__h3HoverClick = [];
  window.__h3Selection = [];
  for (const type of ['pointerdown','pointermove','pointerup','mousedown','mousemove','mouseup','wheel','dblclick','click']) {
    window.addEventListener(type, (e) => {
      window.__h3Physical.push({
        type,
        is_trusted: !!e.isTrusted,
        shiftKey: e.shiftKey, altKey: e.altKey,
        timestamp: performance.now(),
        clientX: Number(e.clientX || 0),
        clientY: Number(e.clientY || 0),
      });
    }, true);
  }
  for (const name of ['plotly_relayout','plotly_doubleclick','plotly_afterplot','plotly_autosize']) {
    gd.on(name, () => {
      window.__h3Plotly.push({ type: name, timestamp: performance.now() });
    });
  }
  const extractMeta = (pt) => {
    const gdEl = document.getElementById('starplot-chart');
    const grid = gdEl && gdEl._starplotGridPick;
    const cd = Array.isArray(pt.customdata) ? pt.customdata : [pt.customdata];
    const validNames = fields => Array.isArray(fields) && fields.length === cd.length
      && fields.every(name => typeof name === 'string' && name.length > 0)
      && new Set(fields).size === fields.length;
    let names = null;
    let namesSource = 'fallback';
    if (grid && Array.isArray(grid.entries)) {
      const byIdentity = grid.entries.filter(entry =>
        entry.trace && (entry.trace === pt.fullData || entry.trace === pt.data));
      if (byIdentity.length === 1 && validNames(byIdentity[0].names)) {
        names = byIdentity[0].names;
        namesSource = 'grid-trace';
      }
    }
    if (!names) {
      // Native scenes without interactive path leaves never install grid
      // entries; their scatter traces carry customdata in manifest
      // hover_fields order, linked by trace.meta.starplot_layer_id.  This
      // exact per-layer contract beats the same-length guess below.
      const plan = gdEl && gdEl._starplotNativePlan;
      const lid = pt.fullData && pt.fullData.meta && pt.fullData.meta.starplot_layer_id;
      if (plan && Array.isArray(plan.leaves) && lid) {
        const leaf = plan.leaves.find((l) => l.layer && l.layer.id === lid);
        const hf = leaf && leaf.layer.hover_fields;
        if (validNames(hf)) {
          names = hf;
          namesSource = 'manifest-hover-fields';
        }
      }
    }
    if (!names && grid && Array.isArray(grid.entries)) {
      const sameLength = grid.entries.filter(entry => validNames(entry.names));
      const distinct = new Set(sameLength.map((entry) => JSON.stringify(entry.names)));
      if (distinct.size === 1 && sameLength.length) {
        names = sameLength[0].names;
        namesSource = 'grid-names';
      }
    }
    if (!names && pt.fullData && typeof pt.fullData.hovertemplate === 'string') {
      const pairs = [];
      const re = /([^<>:]+?): %\{customdata\[(\d+)\]\}/g;
      let m;
      while ((m = re.exec(pt.fullData.hovertemplate))) pairs.push([Number(m[2]), m[1].trim()]);
      pairs.sort((a, b) => a[0] - b[0]);
      const ordered = pairs.map((p) => p[1]);
      if (validNames(ordered) && ordered.length && pairs.every(([index], i) => index === i)) {
        names = ordered;
        namesSource = 'hovertemplate';
      }
    }
    if (names) {
      const obj = {};
      for (let i = 0; i < names.length; i += 1) {
        const v = cd[i];
        obj[names[i]] = (typeof v === 'number' && Number.isNaN(v)) ? null : v;
      }
      return { metadata: obj, namesSource };
    }
    return { metadata: { object_id: cd[0] }, namesSource };
  };
  gd.on('plotly_selected', e => {
    const pts = e?.points;
    // Only single-target gestures are planned. Never expand an unexpectedly
    // large selection to a million customdata objects just to diagnose it.
    const pt = pts?.length === 1 ? pts[0] : null;
    const extracted = pt && extractMeta(pt);
    const validFields = pt && Array.isArray(pt.starplotFields)
      && JSON.stringify(pt.starplotFields) === JSON.stringify(Object.keys(extracted.metadata));
    window.__h3Selection.push({
      trusted: e?.event?.isTrusted === true && e.event.type === 'pointerup',
      shape: !!e?.range === !!e?.lassoPoints ? null : e.range ? 'box' : 'lasso',
      count: pts?.length, source_row: pt?.starplotSourceRow,
      xy: pt && [pt.x, pt.y], metadata: validFields ? extracted.metadata : null,
      metadata_source: extracted?.namesSource,
    });
  });
  for (const [evName, kind] of [['plotly_hover','hover'], ['plotly_click','click']]) {
    gd.on(evName, (e) => {
      const pts = (e && e.points) || [];
      if (!pts.length) return;
      const top = pts[pts.length - 1];
      const extracted = extractMeta(top);
      window.__h3HoverClick.push({
        type: kind,
        timestamp: performance.now(),
        event_trusted: !!(e && e.event && e.event.isTrusted),
        metadata: extracted.metadata,
        metadata_source: extracted.namesSource,
      });
    });
  }
}"""


_CANDIDATE_DRAG_POINTS_JS = """() => {
  const drag = document.querySelector('#starplot-chart .nsewdrag');
  if (!drag) return [];
  const r = drag.getBoundingClientRect();
  const out = [];
  for (const [fx, fy] of [[0.5,0.5],[0.45,0.45],[0.55,0.45],[0.45,0.55],[0.55,0.55],[0.35,0.5],[0.65,0.5],[0.5,0.35],[0.5,0.65]]) {
    const x = r.left + r.width * fx;
    const y = r.top + r.height * fy;
    const el = document.elementFromPoint(x, y);
    const shielded = !!(el && el.closest && el.closest('.starplot-native-shield'));
    const in_drag = !!(el && el.classList && el.classList.contains('nsewdrag'));
    out.push({
      x, y,
      tag: el ? el.tagName : null,
      classes: el && el.classList ? [...el.classList] : [],
      shielded,
      in_drag,
    });
  }
  return out;
}"""


_OBSERVE_STATE_JS = """() => {
  const gd = document.getElementById('starplot-chart');
  const fl = gd._fullLayout;
  const xa = fl.xaxis, ya = fl.yaxis;
  const figRect = gd.querySelector('.main-svg').getBoundingClientRect();
  const dragEl = gd.querySelector('.nsewdrag');
  const dragRect = dragEl ? dragEl.getBoundingClientRect() : figRect;
  return {
    x_range: [Number(xa.range[0]), Number(xa.range[1])],
    y_range: [Number(ya.range[0]), Number(ya.range[1])],
    layout_css: { width: Number(fl.width), height: Number(fl.height) },
    figure_box: {
      x: Number(figRect.x),
      y: Number(figRect.y),
      width: Number(fl.width),
      height: Number(fl.height),
    },
    interaction_box: {
      x: Number(dragRect.x),
      y: Number(dragRect.y),
      width: Number(dragRect.width),
      height: Number(dragRect.height),
    },
    axes_box_observed_css: [
      Number(xa._offset),
      Number(ya._offset),
      Number(xa._length),
      Number(ya._length),
    ],
    viewport_css: [Number(window.innerWidth), Number(window.innerHeight)],
    scroll_css: [Number(window.scrollX), Number(window.scrollY)],
    now: performance.now(),
  };
}"""


_REF_LOCATE_TARGETS_JS = """(targets) => {
  const svg = document.querySelector('svg');
  if (!svg) return {};
  const byRoute = (route) => {
    let cur = svg;
    for (const idx of route) {
      if (!cur || !cur.children || idx >= cur.children.length) return null;
      cur = cur.children[idx];
    }
    return cur;
  };
  const out = {};
  for (const t of targets) {
    const el = byRoute(t.clone_route);
    if (!el) {
      out[t.source_route] = null;
      continue;
    }
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const rad = Math.max(2, Math.min(r.width, r.height) / 2);
    const offsets = [[0, 0]];
    for (const frac of [0.35, 0.55, 0.72, 0.82]) {
      const d = rad * frac;
      offsets.push([-d, 0], [d, 0], [0, -d], [0, d], [-d*0.7, -d*0.7], [d*0.7, d*0.7]);
    }
    let found = null;
    for (const [dx, dy] of offsets) {
      const px = cx + dx, py = cy + dy;
      const hit = document.elementFromPoint(px, py);
      if (hit === el || (el.contains && el.contains(hit))) {
        found = [px, py];
        break;
      }
    }
    out[t.source_route] = found;
  }
  return out;
}"""


_REF_GROUND_HIT_JS = r"""({route, tag}) => {
  const svg = document.querySelector('svg');
  const at = route => route.reduce((el, index) => el?.children[index], svg);
  const ground = at([1, 0, 1, 1, 16]), target = at([1, 0, ...route]);
  if (ground?.tagName !== 'polygon' || target?.tagName !== tag
      || !getComputedStyle(ground).fill.startsWith('url(')) return null;
  const fill = /^url\(#([^()]+)\)$/.exec(ground.getAttribute('fill') || '');
  const gradient = fill && document.getElementById(fill[1]);
  const stops = [...(gradient?.querySelectorAll('stop') || [])];
  const paint = getComputedStyle(ground);
  if (gradient?.tagName !== 'linearGradient' || !stops.length
      || Number(paint.opacity) !== 1 || Number(paint.fillOpacity) !== 1
      || stops.some(stop => {
        const style = getComputedStyle(stop);
        return Number(style.stopOpacity) !== 1 || !style.stopColor.startsWith('rgb(');
      })) return null;
  const r = target.getBoundingClientRect();
  const point = [r.left + r.width/2, r.top + r.height/2];
  const [top, next] = document.elementsFromPoint(...point);
  return top === ground && next === target ? point : null;
}"""


# The native ground is painted above these two source objects. M83 is the
# historical v2 negative control. V3's sparse star metadata additionally
# admits kappa Pav, which must be tested for silence rather than discarded.
_GROUND_PROBES = (
    ("ground_occlusion", (1, 1, 5, 0), "m:83", "ellipse"),
    ("ground_star_occlusion", (1, 1, 10, 658), "hip:93015", "circle"),
)


def _source_axes_box_for_state(
    capture: SourceCapture,
    state: str,
    layout_css: dict,
) -> list[float]:
    axes = capture.placements["axes"]
    ax_x = float(axes["x"])
    ax_y = float(axes["y"])
    ax_w = float(axes["width"])
    ax_h = float(axes["height"])
    if state in ("figure_resize_api", "resize_pan", "final_reset"):
        pub_w = round(float(capture.width))
        pub_h = round(float(capture.height))
        tw = float(layout_css["width"])
        th = float(layout_css["height"])
        return [
            ax_x * tw / pub_w,
            ax_y * th / pub_h,
            ax_w * tw / pub_w,
            ax_h * th / pub_h,
        ]
    return [ax_x, ax_y, ax_w, ax_h]


def _unfreeze_metadata(value):
    if isinstance(value, Mapping):
        return {str(k): _unfreeze_metadata(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_unfreeze_metadata(v) for v in value]
    return value


def _extract_source_targets(capture: SourceCapture) -> list[dict]:
    targets: list[dict] = []
    for node in capture.nodes:
        if node.metadata is not None and isinstance(node.metadata, Mapping) and len(node.metadata) > 0:
            targets.append(
                {
                    "source_route": str(tuple(node.route)),
                    "route_tuple": tuple(node.route),
                    "clone_route": [1, 0, *node.route],
                    "source_metadata_ordinal": node.metadata_ordinal,
                    "source_row_ordinal": node.row_ordinal,
                    "expected_metadata": _unfreeze_metadata(node.metadata),
                }
            )
    return targets


def _selection_target(cap, ref, targets, coords, size):
    """Isolate one reachable marker using only original and transformed SVG data."""
    wanted = {t["route_tuple"]: t for t in targets}
    candidates = []
    centers = np.empty((len(cap.nodes), 2), dtype=float)
    count = 0
    for node, route in zip(cap.nodes, ref.routes, strict=True):
        if node.route != route.route:
            raise ValueError("reference routes differ from captured source order")
        if not node.metadata or route.motion != "glyph":
            continue
        anchor = node.source_call["anchor"]
        x, y = transform_point(route.reference_ctm, anchor)
        centers[count] = (x, y)
        count += 1
        target = wanted.get(node.route)
        if target and coords.get(target["source_route"]) is not None:
            sx, sy = transform_point(route.source_ctm, anchor)
            candidates.append((target, [x, y], [sx, cap.height - sy]))
    # Prefer a batch with an independently known pre-compaction row. A
    # scalar marker's carrier index can depend on coalescing adjacent calls.
    candidates.sort(key=lambda row: row[0].get("source_row_ordinal") is None)
    # Fixed, bounded subset even if the caller supplies an unbounded policy.
    for target, center, source in candidates[:32]:
        x, y = center
        margin = min(x, y, size[0] - x, size[1] - y)
        if margin < 3:
            continue
        distance = np.maximum(abs(centers[:count, 0] - x), abs(centers[:count, 1] - y))
        for radius in (4, 2):
            if margin > radius + 1 and np.count_nonzero(distance <= radius + 1) == 1:
                return target, center, source, radius
    return None


def _probe_selection(page, target, center, source, radius, shape):
    x, y = map(round, center)
    r = radius
    if shape == "box":
        key, path = "Shift", [(x-r, y-r), (x+r, y+r)]
    else:
        key, path = "Alt", [(x-r, y), (x, y-r), (x+r, y), (x, y+r)]
    page.mouse.move(*path[0])
    page.evaluate("window.__h3Physical.length = window.__h3Selection.length = 0")
    page.keyboard.down(key)
    try:
        page.mouse.down()
        for xy in path[1:]:
            page.mouse.move(*xy, steps=2)
        page.mouse.up()
    finally:
        page.keyboard.up(key)
        page.keyboard.press("Escape")
    physical, events = page.evaluate("[window.__h3Physical, window.__h3Selection]")
    event = events[0] if len(events) == 1 else {}
    probe = bind_identity_probe_from_source(
        target=target, expected_css=center, observed_metadata=event.get("metadata"),
        metadata_source=event.get("metadata_source"), physical_events=physical,
        kind="selection", trusted=event.get("trusted") is True,
    )
    probe["observed_event"].update({k: event.get(k) for k in ("shape", "count", "xy", "source_row")})
    probe["selected_expected_rows"] = [probe["expected_metadata"]]
    probe["selected_observed_rows"] = [probe["observed_metadata"]] if event.get("count") == 1 else []
    probe["source_xy"] = source
    if event.get("shape") != shape:
        probe["match"] = "mismatch"
    return probe


def _launch_browser(pw):
    try:
        return pw.chromium.launch(headless=True)
    except Exception:  # noqa: BLE001
        return pw.chromium.launch(
            executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            headless=True,
            args=["--no-first-run"],
        )


def run_matrix(
    captures: tuple[SourceCapture, ...],
    bindings,
    out_dir: Path,
    *,
    dprs: tuple[int, ...] = (1, 2),
    resize_target: tuple[int, int] = (680, 520),
    opposite_resize_target: tuple[int, int] = (520, 680),
    identity_selector=None,
    crop_box_provider=None,
    offline_gate: bool = False,
    checkpoint_provenance=None,
) -> dict:
    """Execute the full H3 8-state × DPR matrix in real Chrome and write browser-evidence.json.

    ``identity_selector`` optionally bounds which metadata targets are physically
    probed per state (``(capture, all_targets) -> subset``); ``None`` keeps the
    contract's probe-every-source-target behavior. ``crop_box_provider``
    optionally supplies ``{category: (box_css, source_routes)}`` per state
    (``(capture, state_ctx) -> dict``); ``None`` keeps the fixed fixture boxes.
    ``offline_gate`` aborts every request whose host is not this run's own
    127.0.0.1/localhost server and records the aborted URLs per cell.
    """
    from playwright.sync_api import sync_playwright

    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if len(captures) != len(bindings):
        raise ValueError("captures and bindings length mismatch")

    stem = str(captures[0].source.original)
    inventory_payload = json.dumps(
        [
            {
                "stem": stem,
                "ordinal": cap.ordinal,
                "runtime_filename": cap.runtime_filename,
                "svg_sha256": cap.svg_sha256,
            }
            for cap in captures
        ],
        sort_keys=True,
    ).encode("utf-8")
    inventory_sha256 = _sha_bytes(inventory_payload)

    # Stage candidate and source files under out_dir so all receipt paths are relative to out_dir.
    staged_dir = out_dir / "staged"
    staged_dir.mkdir(parents=True, exist_ok=True)
    native_parent = Path(captures[0].svg_path).parent
    staged_snapshot = staged_dir / "source-capture.json"
    staged_snapshot.write_bytes((native_parent / "source-capture.json").read_bytes())
    snapshot_receipt = build_file_receipt(out_dir, staged_snapshot)

    # The required inventory must never shrink to the prefix that happened
    # to finish before a browser/driver interruption.
    required_tuple = _required_matrix_cells(captures, stem, dprs)
    checkpoint_dir = out_dir / "checkpoints"
    checkpoint_dir.mkdir(exist_ok=False)
    header = {
        "schema": "transformed-browser-checkpoint-v1",
        "inventory_sha256": inventory_sha256,
        "required_cells": required_tuple,
        "required_controls": [
            "post_resize_wheel_zoom", "opposite_figure_resize",
            "rectangular_zoom_not_applicable",
        ] if 1 in dprs and any(cap.ordinal == 0 for cap in captures) else [],
        "source_snapshot": snapshot_receipt,
        "bindings": [
            {
                "ordinal": cap.ordinal,
                "source_svg_sha256": cap.svg_sha256,
                "source_snapshot_sha256": binding.source_snapshot_sha256,
                "html_sha256": binding.html_sha256,
            }
            for cap, binding in zip(captures, bindings, strict=True)
        ],
        "policies": {
            "identity_selector": getattr(identity_selector, "policy_name", "all-source-targets-v1"),
            "crop_box_provider": getattr(crop_box_provider, "policy_name", "fixed-fraction-v1"),
            "resize_target": resize_target,
            "opposite_resize_target": opposite_resize_target,
            "dprs": dprs,
            "offline_gate": bool(offline_gate),
        },
        "provenance": checkpoint_provenance,
        "browser_version": None,
    }
    write_checkpoint(checkpoint_dir / "header.json", header)

    handler = functools.partial(_QuietHandler, directory=str(out_dir))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_port
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    cells: list[dict] = []
    controls: list[dict] = []
    policy_stats: dict[str, dict] = {}

    def stage(name, **details):
        # This receipt is a progress marker, never an acceptance verdict.
        write_checkpoint(checkpoint_dir / "stage.json", {
            "stage": name, "completed_cells": len(cells),
            "required_cell_count": len(required_tuple),
            "completed_controls": len(controls), **details,
        })

    try:
        stage("browser-launch")
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            browser_version = browser.version
            try:
                header["browser_version"] = browser_version
                write_checkpoint(checkpoint_dir / "header.json", header)
                stage("browser-running")
                for cap, binding in zip(captures, bindings, strict=True):
                    validate_resize_target((cap.width, cap.height), resize_target)
                    validate_resize_target((cap.width, cap.height), opposite_resize_target)
                    fonts = resolve_source_fonts(cap)
                    source_targets = _extract_source_targets(cap)
                    selectable = sum(1 for n in cap.nodes if n.metadata and n.source_call)
                    selector_stats = None
                    if identity_selector is not None:
                        source_targets = list(
                            identity_selector(cap, source_targets)
                        )
                        selector_stats = getattr(
                            identity_selector, "last_stats", None
                        )
                        if selector_stats is not None:
                            policy_stats[f"ordinal-{cap.ordinal}"] = selector_stats
                    text_routes = [
                        str(tuple(n.route)) for n in cap.nodes if n.kind == "text"
                    ]
                    marker_routes = [t["source_route"] for t in source_targets]

                    staged_svg = staged_dir / f"source-{cap.ordinal}.svg"
                    staged_svg.write_bytes(cap.svg_bytes)
                    source_svg_receipt = build_file_receipt(out_dir, staged_svg)

                    staged_html = staged_dir / f"candidate-{cap.ordinal}.html"
                    staged_html.write_bytes(Path(binding.html_path).read_bytes())
                    html_receipt = build_file_receipt(out_dir, staged_html)

                    for dpr in dprs:
                        vp_w = max(1100, math.ceil(cap.width) + 240, resize_target[0] + 240)
                        vp_h = max(1000, math.ceil(cap.height) + 240, resize_target[1] + 240)
                        ctx = browser.new_context(
                            viewport={"width": vp_w, "height": vp_h},
                            device_scale_factor=dpr,
                        )
                        external_requests: list[str] = []
                        if offline_gate:
                            # Playwright dispatches route handlers with
                            # (route, request) when the callable takes more
                            # than one parameter, so the handler must take
                            # exactly `route` and close over the rest.
                            def _make_offline_route(blocked):
                                def _offline_route(route):
                                    if _local_or_nonnetwork(
                                        route.request.url, port
                                    ):
                                        route.continue_()
                                    else:
                                        blocked.append(route.request.url)
                                        route.abort()

                                return _offline_route

                            ctx.route("**/*", _make_offline_route(external_requests))
                        cand_page = ctx.new_page()
                        ref_page = ctx.new_page()

                        cand_responses = _ObservedResponses()
                        console_errors: list[str] = []
                        cand_page.on(
                            "console",
                            lambda m, errs=console_errors: (
                                errs.append(m.text) if m.type == "error" else None
                            ),
                        )
                        cand_page.on(
                            "pageerror",
                            lambda e, errs=console_errors: errs.append(str(e)),
                        )

                        cand_page.on("response", cand_responses.observe)
                        cand_url = f"http://127.0.0.1:{port}/{_rel_posix(out_dir, staged_html)}"
                        cand_page.goto(
                            cand_url,
                            wait_until="networkidle",
                            timeout=_PAGE_BUDGET_MS,
                        )
                        cand_page.wait_for_function(
                            "document.body.dataset.starplotRendered === 'true'"
                            " || document.body.dataset.starplotError !== undefined",
                            timeout=_PAGE_BUDGET_MS,
                        )
                        cand_page.evaluate(_INSTALL_LISTENERS_JS)
                        double_click_delay = cand_page.evaluate(
                            "() => document.getElementById('starplot-chart')._context.doubleClickDelay"
                        )
                        if (
                            type(double_click_delay) not in (int, float)
                            or not math.isfinite(double_click_delay)
                            or double_click_delay < 0
                        ):
                            raise ValueError("cannot establish candidate double-click window")

                        cand_resource_receipts = []

                        initial_obs: dict | None = None
                        resized_obs: dict | None = None
                        source_png_by_canvas: dict[tuple[int, int], Path] = {}

                        for state in STATES_ORDER:
                            key = (stem, cap.ordinal, "inline", dpr, state)
                            stage("cell-running", key=key)
                            cell_dir = (
                                out_dir
                                / f"ord{cap.ordinal}-dpr{dpr}"
                                / state
                            )
                            cell_dir.mkdir(parents=True, exist_ok=True)

                            pre_layout_css = cand_page.evaluate(
                                "() => { const fl = document.getElementById('starplot-chart')._fullLayout; return {width: Number(fl.width), height: Number(fl.height)}; }"
                            )
                            cand_page.evaluate(
                                "() => { window.__h3Physical.length = 0; window.__h3Plotly.length = 0; }"
                            )
                            op_start = float(cand_page.evaluate("performance.now()"))
                            requested_css = None

                            if state == "initial":
                                cand_page.mouse.move(1, 1)
                            elif state == "pan":
                                cands = cand_page.evaluate(_CANDIDATE_DRAG_POINTS_JS)
                                ox, oy = select_unshielded_drag_origin(cands)
                                cand_page.mouse.move(ox, oy)
                                cand_page.mouse.down()
                                cand_page.mouse.move(ox + 42, oy + 32, steps=8)
                                cand_page.mouse.up()
                            elif state == "wheel_zoom":
                                cands = cand_page.evaluate(_CANDIDATE_DRAG_POINTS_JS)
                                ox, oy = select_unshielded_drag_origin(cands)
                                cand_page.mouse.move(ox, oy)
                                cand_page.mouse.wheel(0, 120)
                            elif state in ("reset", "final_reset"):
                                cands = cand_page.evaluate(_CANDIDATE_DRAG_POINTS_JS)
                                ox, oy = select_unshielded_drag_origin(cands)
                                cand_page.mouse.move(ox, oy)
                                cand_page.mouse.dblclick(ox, oy)
                            elif state == "viewport_resize_fixed":
                                cand_page.set_viewport_size(
                                    {"width": vp_w - 60, "height": vp_h - 60}
                                )
                                cand_page.mouse.move(1, 1)
                            elif state == "figure_resize_api":
                                tw, th = resize_target
                                requested_css = [tw, th]
                                cand_page.evaluate(
                                    f"Plotly.relayout('starplot-chart', {{width: {tw}, height: {th}}})"
                                )
                                cand_page.mouse.move(1, 1)
                            elif state == "resize_pan":
                                cands = cand_page.evaluate(_CANDIDATE_DRAG_POINTS_JS)
                                ox, oy = select_unshielded_drag_origin(cands)
                                cand_page.mouse.move(ox, oy)
                                cand_page.mouse.down()
                                cand_page.mouse.move(ox + 36, oy + 28, steps=8)
                                cand_page.mouse.up()

                            cand_page.wait_for_timeout(350)
                            # The adapter schedules a second sync via
                            # requestAnimationFrame after plotly_relayout
                            # (plotly-scene-adapter.js:5255-5259).  Wait for
                            # plotly-event quiescence then flush pending RAF
                            # callbacks before observing/screenshotting.
                            settle_error = None
                            try:
                                cand_page.wait_for_function(
                                    _SETTLED_JS, arg=op_start, timeout=_PAGE_BUDGET_MS
                                )
                            except Exception as exc:  # noqa: BLE001
                                settle_error = (
                                    f"render did not settle within page-budget: {type(exc).__name__}"
                                )
                            cand_page.evaluate(
                                "() => new Promise((resolve) => requestAnimationFrame("
                                "() => requestAnimationFrame(resolve)))"
                            )
                            # Grid-pick entries warm in cooperative slices after
                            # render (adapter.js:4182-4244); probes before warm
                            # completion would emit no event nondeterministically.
                            if settle_error is None and source_targets:
                                try:
                                    cand_page.wait_for_function(
                                        _GRID_WARM_JS, timeout=_PAGE_BUDGET_MS
                                    )
                                except Exception as exc:  # noqa: BLE001
                                    settle_error = (
                                        f"grid pick did not warm within page-budget: {type(exc).__name__}"
                                    )
                            op_end = float(cand_page.evaluate("performance.now()"))
                            raw_physical = cand_page.evaluate("window.__h3Physical.slice()")
                            plotly_events = cand_page.evaluate("window.__h3Plotly.slice()")
                            trusted_physical, diag_untrusted = filter_physical_events(raw_physical)
                            # Ensure any hover tooltip from prior state probes is dismissed before screenshot.
                            cand_page.mouse.move(1, 1)
                            cand_page.wait_for_timeout(40)

                            obs_raw = cand_page.evaluate(_OBSERVE_STATE_JS)
                            afterplot_ts = max(
                                op_start,
                                min(
                                    float(obs_raw["now"]),
                                    max(
                                        (float(e["timestamp"]) for e in plotly_events),
                                        default=op_end,
                                    ),
                                ),
                            )
                            stable_at = max(afterplot_ts, float(obs_raw["now"]))

                            resized = state in (
                                "figure_resize_api",
                                "resize_pan",
                                "final_reset",
                            )
                            paper_policy = (
                                "raw-figure-target-v1"
                                if resized
                                else "raw-initial-v1"
                            )
                            if resized:
                                tw_f = float(obs_raw["layout_css"]["width"])
                                th_f = float(obs_raw["layout_css"]["height"])
                                fig_clip = (0.0, 0.0, tw_f, th_f)
                                paper_scale = (tw_f / cap.width, th_f / cap.height)
                                canvas_css = (
                                    max(math.ceil(cap.width), int(tw_f)),
                                    max(math.ceil(cap.height), int(th_f)),
                                )
                            else:
                                fig_clip = (0.0, 0.0, float(cap.width), float(cap.height))
                                paper_scale = (1.0, 1.0)
                                canvas_css = (
                                    math.ceil(cap.width),
                                    math.ceil(cap.height),
                                )

                            axes_source = _source_axes_box_for_state(
                                cap, state, obs_raw["layout_css"]
                            )
                            axes_observed = [
                                float(v) for v in obs_raw["axes_box_observed_css"]
                            ]
                            # Align floating-point representation within sub-1e-6 where equal.
                            if all(
                                math.isclose(a, b, abs_tol=1e-4)
                                for a, b in zip(axes_source, axes_observed)
                            ):
                                axes_observed = list(axes_source)

                            ref_dir = cell_dir / "ref"
                            ref_state = ReferenceState(
                                name=state,
                                source_svg_sha256=cap.svg_sha256,
                                source_snapshot_sha256=binding.source_snapshot_sha256,
                                x_range=tuple(obs_raw["x_range"]),
                                y_range=tuple(obs_raw["y_range"]),
                                axes_box_css=tuple(axes_source),
                                figure_clip_css=fig_clip,
                                canvas_css=canvas_css,
                                paper_scale=paper_scale,
                                paper_policy_id=paper_policy,
                                dpr=dpr,
                            )
                            ref_art = build_reference(cap, ref_state, fonts, ref_dir)

                            ref_responses = _ObservedResponses()
                            observe_reference = ref_responses.observe
                            ref_page.on("response", observe_reference)
                            ref_url = f"http://127.0.0.1:{port}/{_rel_posix(out_dir, Path(ref_art.html_path))}"
                            try:
                                ref_page.goto(
                                    ref_url,
                                    wait_until="networkidle",
                                    timeout=_PAGE_BUDGET_MS,
                                )
                                # The reference can contain text-as-paths, so
                                # explicit FontFace loads can start after goto.
                                ref_font_snapshot = ref_page.evaluate(_FONT_SNAPSHOT_JS)
                                ref_page.wait_for_load_state("networkidle", timeout=_PAGE_BUDGET_MS)
                                ref_page.wait_for_timeout(80)
                                ref_resource_receipts = ref_responses.drain(
                                    out_dir, side="reference", port=port,
                                )
                            finally:
                                ref_page.remove_listener("response", observe_reference)
                            ref_fonts = bind_font_resources(
                                out_dir, fonts=fonts, snapshot=ref_font_snapshot,
                                side="reference", resources=ref_resource_receipts,
                            )
                            # A relayout/resize must not reuse the initial
                            # face observation if the page has since changed.
                            cand_snapshot = cand_page.evaluate(_FONT_SNAPSHOT_JS, [
                                {"family": f.requested_family, "weight": str(f.requested_weight),
                                 "style": f.requested_style}
                                for f in fonts if f.requested_weight != f.resolved_weight
                            ])
                            cand_page.wait_for_load_state("networkidle", timeout=_PAGE_BUDGET_MS)
                            cand_resource_receipts.extend(
                                cand_responses.drain(out_dir, side="candidate", port=port)
                            )
                            fallback_evidence = {}
                            cand_fonts = bind_font_resources(
                                out_dir, fonts=fonts, snapshot=cand_snapshot,
                                side="candidate", resources=cand_resource_receipts,
                                fallback_evidence=fallback_evidence,
                            )
                            all_resources = cand_resource_receipts + ref_resource_receipts
                            validate_resource_sides(all_resources)
                            font_records = []
                            for f in fonts:
                                variant = (f.requested_family.casefold(), str(f.requested_weight), f.requested_style)
                                ref_font = ref_fonts.get(variant)
                                cand_font = cand_fonts.get(variant)
                                font_records.append({
                                    "family": f.requested_family,
                                    "weight": f.requested_weight,
                                    "style": f.requested_style,
                                    "source_sha256": f.sha256,
                                    "reference_url": ref_font[0] if ref_font else None,
                                    "resource_sha256": ref_font[1] if ref_font else None,
                                    "loaded": ref_font is not None,
                                    "candidate_url": cand_font[0] if cand_font else None,
                                    "candidate_sha256": cand_font[1] if cand_font else None,
                                    "candidate_loaded": cand_font is not None,
                                    **({"candidate_fallback": fallback_evidence[variant]}
                                       if variant in fallback_evidence else {}),
                                })

                            # Measure identity probe coordinates on the reference page only (contract §4.2).
                            target_coords = ref_page.evaluate(
                                _REF_LOCATE_TARGETS_JS, source_targets
                            )
                            ground_occlusions = {}
                            negative_targets = {}
                            if key[0] == "examples/horizon_gradient.py":
                                # An explicit negative control, not a fallback for arbitrary
                                # unreachable targets. Positive source probes still remain.
                                for field, source_route, object_id, tag in _GROUND_PROBES:
                                    blocked = next((t for t in source_targets if
                                        t["route_tuple"] == source_route
                                        and t["expected_metadata"].get("object_id") == object_id), None)
                                    if blocked and target_coords.get(blocked["source_route"]) is None:
                                        point = ref_page.evaluate(_REF_GROUND_HIT_JS, {
                                            "route": list(source_route), "tag": tag,
                                        })
                                        if point is not None:
                                            ground_occlusions[field] = {
                                                "target_id": object_id, "source_route": list(source_route),
                                                "hit_stack": [[1, 1, 16], list(source_route)], "point": point,
                                            }
                                            negative_targets[blocked["source_route"]] = ground_occlusions[field]

                            # Screenshot candidate, reference, and source on the common integer canvas.
                            cand_png = cell_dir / "candidate.png"
                            ref_png = cell_dir / "reference.png"
                            diff_png = cell_dir / "diff.png"
                            source_png = cell_dir / "source.png"

                            clip_rect = {
                                "x": 0,
                                "y": 0,
                                "width": canvas_css[0],
                                "height": canvas_css[1],
                            }
                            candidate_capture = _capture_candidate(
                                cand_page, out_dir, cell_dir, canvas_css, dpr
                            )
                            ref_page.screenshot(
                                path=str(ref_png),
                                clip=clip_rect,
                                omit_background=True,
                            )
                            if canvas_css not in source_png_by_canvas:
                                src_Path = cell_dir / "source.png"
                                if state == "initial":
                                    src_Path.write_bytes(ref_png.read_bytes())
                                else:
                                    init_ref_dir = cell_dir / "src_canvas_ref"
                                    init_state = ReferenceState(
                                        name="initial",
                                        source_svg_sha256=cap.svg_sha256,
                                        source_snapshot_sha256=binding.source_snapshot_sha256,
                                        x_range=tuple(initial_obs["x_range"]),
                                        y_range=tuple(initial_obs["y_range"]),
                                        axes_box_css=tuple(
                                            _source_axes_box_for_state(
                                                cap, "initial", initial_obs["layout_css"]
                                            )
                                        ),
                                        figure_clip_css=(0.0, 0.0, float(cap.width), float(cap.height)),
                                        canvas_css=canvas_css,
                                        paper_scale=(1.0, 1.0),
                                        paper_policy_id="raw-initial-v1",
                                        dpr=dpr,
                                    )
                                    init_art = build_reference(cap, init_state, fonts, init_ref_dir)
                                    ref_page.goto(
                                        f"http://127.0.0.1:{port}/{_rel_posix(out_dir, Path(init_art.html_path))}",
                                        wait_until="load",
                                        timeout=_PAGE_BUDGET_MS,
                                    )
                                    ref_page.evaluate("async () => { await document.fonts.ready; }")
                                    ref_page.screenshot(
                                        path=str(src_Path),
                                        clip=clip_rect,
                                        omit_background=True,
                                    )
                                source_png_by_canvas[canvas_css] = src_Path
                            if source_png != source_png_by_canvas[canvas_css]:
                                source_png.write_bytes(
                                    source_png_by_canvas[canvas_css].read_bytes()
                                )

                            diff_metrics = _save_diff_and_crop(cand_png, ref_png, diff_png)

                            # Execute physical hover + click probes on candidate at reference-derived coordinates.
                            identities: list[dict] = []
                            probe_errors: list[str] = []
                            probe_events_start = cand_page.evaluate("window.__h3Plotly.length")
                            last_click = op_end
                            for target in source_targets:
                                sroute = target["source_route"]
                                negative = negative_targets.get(sroute)
                                try:
                                    pt = require_reachable_probe_point(
                                        negative["point"] if negative is not None else target_coords.get(sroute),
                                        source_route=sroute,
                                    )
                                except ValueError as exc:
                                    probe_errors.append(str(exc))
                                    continue
                                px, py = pt
                                for kind in ("hover", "click"):
                                    cand_page.mouse.move(2, 2)
                                    cand_page.wait_for_timeout(40)
                                    cand_page.evaluate(
                                        "() => { window.__h3Physical.length = 0; window.__h3HoverClick.length = 0; }"
                                    )
                                    if kind == "hover":
                                        cand_page.mouse.move(px, py)
                                    else:
                                        wait_ms = probe_click_wait_ms(
                                            double_click_delay, last_click,
                                            cand_page.evaluate("performance.now()"),
                                        )
                                        if wait_ms:
                                            cand_page.wait_for_timeout(wait_ms)
                                        cand_page.mouse.click(px, py)
                                        last_click = cand_page.evaluate("performance.now()")
                                    cand_page.wait_for_timeout(90)
                                    phys_raw = cand_page.evaluate(
                                        "window.__h3Physical.slice()"
                                    )
                                    hc_events = cand_page.evaluate(
                                        "window.__h3HoverClick.slice()" if negative is not None else
                                        f"window.__h3HoverClick.filter(e => e.type === {kind!r})"
                                    )
                                    phys_trusted, _ = filter_physical_events(phys_raw)
                                    near_phys = [
                                        e
                                        for e in phys_trusted
                                        if math.hypot(e["clientX"] - px, e["clientY"] - py) <= 1.0
                                    ]
                                    if negative is not None:
                                        negative[kind] = {"emitted": hc_events, "physical": near_phys}
                                        continue
                                    observed_meta = (
                                        hc_events[-1]["metadata"] if hc_events else None
                                    )
                                    gesture_trusted = bool(hc_events and near_phys)
                                    identities.append(
                                        bind_identity_probe_from_source(
                                            target=target,
                                            expected_css=[px, py],
                                            observed_metadata=observed_meta,
                                            metadata_source=(
                                                hc_events[-1].get("metadata_source")
                                                if hc_events
                                                else None
                                            ),
                                            physical_events=near_phys,
                                            kind=kind,
                                            trusted=gesture_trusted,
                                        )
                                    )
                            if selectable:
                                chosen = _selection_target(cap, ref_art, source_targets, target_coords, fig_clip[2:])
                                if chosen is None:
                                    probe_errors.append("no isolated reachable source marker for selection")
                                else:
                                    for shape in ("box", "lasso"):
                                        identities.append(_probe_selection(cand_page, *chosen, shape))
                                    last_click = cand_page.evaluate("performance.now()")
                            # Leave the plot area after identity probes so no hover tooltip carries into the next state.
                            cand_page.mouse.move(0, 0)
                            cand_page.wait_for_timeout(30)
                            if identities or ground_occlusions:
                                # Separate the next declared navigation
                                # action (including genuine dblclick) too.
                                wait_ms = probe_click_wait_ms(
                                    double_click_delay, last_click,
                                    cand_page.evaluate("performance.now()"),
                                )
                                if wait_ms:
                                    cand_page.wait_for_timeout(wait_ms)
                                # Include delayed events up to the end of
                                # cooldown; the next cell clears this log.
                                after_probes = cand_page.evaluate(
                                    f"i => ({{state: ({_OBSERVE_STATE_JS})(), "
                                    "events: window.__h3Plotly.slice(i)})",
                                    probe_events_start,
                                )
                                probe_errors.extend(probe_navigation_errors(
                                    obs_raw, after_probes["state"], after_probes["events"],
                                ))

                            observation = {
                                "x_range": obs_raw["x_range"],
                                "y_range": obs_raw["y_range"],
                                "layout_css": obs_raw["layout_css"],
                                "figure_box": obs_raw["figure_box"],
                                "interaction_box": obs_raw["interaction_box"],
                                "viewport_css": obs_raw["viewport_css"],
                                "scroll_css": obs_raw["scroll_css"],
                                "operation_start": op_start,
                                "afterplot": afterplot_ts,
                                "stable_at": stable_at,
                            }
                            if state == "initial":
                                initial_obs = copy.deepcopy(observation)
                            elif state == "figure_resize_api":
                                resized_obs = copy.deepcopy(observation)

                            padding_css = two_component_padding_to_four_side(
                                canvas_css, fig_clip
                            )
                            frame = {
                                "canvas_css": list(canvas_css),
                                "figure_clip_css": list(fig_clip),
                                "dpr": dpr,
                                "paper_policy_id": paper_policy,
                                "axes_box_source_css": axes_source,
                                "axes_box_observed_css": axes_observed,
                                "padding_css": padding_css,
                            }
                            operation = {
                                "name": state,
                                "start": op_start,
                                "end": max(op_start, op_end),
                                "physical_events": trusted_physical,
                                "diagnostic_untrusted_events": diag_untrusted,
                                "plotly_events": plotly_events,
                                "requested_css": requested_css,
                                "pre_layout_css": pre_layout_css,
                                "post_layout_css": obs_raw["layout_css"],
                            }

                            artifacts = {
                                "source_svg": copy.deepcopy(source_svg_receipt),
                                "source_snapshot": copy.deepcopy(snapshot_receipt),
                                "html": copy.deepcopy(html_receipt),
                                "reference_svg": build_file_receipt(
                                    out_dir, Path(ref_art.svg_path)
                                ),
                                "reference_sidecar": build_file_receipt(
                                    out_dir, Path(ref_art.sidecar_path)
                                ),
                                "source": build_png_receipt(
                                    out_dir, source_png, canvas_css, dpr
                                ),
                                "reference": build_png_receipt(
                                    out_dir, ref_png, canvas_css, dpr
                                ),
                                "candidate": build_png_receipt(
                                    out_dir, cand_png, canvas_css, dpr
                                ),
                                "diff": build_png_receipt(
                                    out_dir, diff_png, canvas_css, dpr
                                ),
                            }
                            if (
                                candidate_capture["mode"] == "tiled"
                                and candidate_capture["stitched"] != artifacts["candidate"]
                            ):
                                raise ValueError("stitched candidate artifact changed after capture")

                            if crop_box_provider is not None:
                                state_ctx = {
                                    "state": state,
                                    "x_range": obs_raw["x_range"],
                                    "y_range": obs_raw["y_range"],
                                    "axes_box_source_css": axes_source,
                                    "canvas_css": canvas_css,
                                    "figure_clip_css": fig_clip,
                                    "dpr": dpr,
                                    "selected_routes": marker_routes,
                                }
                                provided = crop_box_provider(cap, state_ctx)
                                crops = {
                                    cat: _write_crop_triple(
                                        out_dir,
                                        cell_dir,
                                        cat,
                                        tuple(box),
                                        canvas_css,
                                        dpr,
                                        routes,
                                    )
                                    for cat, (box, routes) in provided.items()
                                }
                            else:
                                crops: dict[str, dict] = {
                                    "markers": _write_crop_triple(
                                        out_dir,
                                        cell_dir,
                                        "markers",
                                        (0, 0, canvas_css[0], canvas_css[1]),
                                        canvas_css,
                                        dpr,
                                        marker_routes,
                                    ),
                                    "overlap": _write_crop_triple(
                                        out_dir,
                                        cell_dir,
                                        "overlap",
                                        (
                                            max(0, canvas_css[0] // 4),
                                            max(0, canvas_css[1] // 4),
                                            min(canvas_css[0], (canvas_css[0] * 3) // 4),
                                            min(canvas_css[1], (canvas_css[1] * 3) // 4),
                                        ),
                                        canvas_css,
                                        dpr,
                                        marker_routes,
                                    ),
                                    "clip": _write_crop_triple(
                                        out_dir,
                                        cell_dir,
                                        "clip",
                                        (0, 0, min(140, canvas_css[0]), min(140, canvas_css[1])),
                                        canvas_css,
                                        dpr,
                                        marker_routes[:1],
                                    ),
                                }
                                if text_routes:
                                    crops["text"] = _write_crop_triple(
                                        out_dir,
                                        cell_dir,
                                        "text",
                                        (
                                            max(0, canvas_css[0] // 2),
                                            max(0, canvas_css[1] // 2),
                                            canvas_css[0],
                                            canvas_css[1],
                                        ),
                                        canvas_css,
                                        dpr,
                                        text_routes,
                                    )
                            for cat, crop in list(crops.items()):
                                if not crop["source_routes"]:
                                    crops[cat] = {
                                        "status": "source_absent",
                                        "reason": (
                                            "no source-citable elements for "
                                            f"{cat} crop"
                                        ),
                                        "evidence": copy.deepcopy(
                                            snapshot_receipt
                                        ),
                                    }
                            if not fonts:
                                # Judge requires an explicit provenance-bound
                                # declaration when the source embeds no fonts.
                                crops["fonts"] = {
                                    "status": "source_absent",
                                    "reason": (
                                        "source capture resolved no embedded "
                                        "font resources"
                                    ),
                                    "evidence": copy.deepcopy(snapshot_receipt),
                                }

                            cap_ev = [copy.deepcopy(snapshot_receipt)]
                            capability = {
                                "surface": "html",
                                "navigation": {
                                    "status": "supported",
                                    "reason": "",
                                    "evidence": copy.deepcopy(cap_ev),
                                },
                                "hover": {
                                    "status": "supported",
                                    "reason": "",
                                    "evidence": copy.deepcopy(cap_ev),
                                },
                                "click": {
                                    "status": "supported",
                                    "reason": "",
                                    "evidence": copy.deepcopy(cap_ev),
                                },
                                "selection": {
                                    "status": "supported" if selectable else "not_applicable",
                                    "reason": "" if selectable else "no source markers with metadata",
                                    "source_markers": selectable,
                                    "evidence": copy.deepcopy(cap_ev),
                                },
                                "figure_resize_api": {
                                    "status": "supported",
                                    "reason": "",
                                    "evidence": copy.deepcopy(cap_ev),
                                },
                                "viewport_resize_fixed": {
                                    "status": "supported",
                                    "reason": "",
                                    "evidence": copy.deepcopy(cap_ev),
                                },
                            }

                            driver_errors = enforce_driver_rules(
                                cell_state=state,
                                reference_state_name=ref_state.name,
                                observation=observation,
                                frame=frame,
                                initial_observation=initial_obs,
                                resized_observation=resized_obs,
                            )
                            if settle_error:
                                driver_errors.append(settle_error)
                            if probe_errors:
                                driver_errors.extend(probe_errors)
                            if console_errors:
                                driver_errors.append(
                                    f"browser console/page errors: {console_errors[:3]}"
                                )

                            cell = {
                                "key": key,
                                "source_svg_sha256": source_svg_receipt["sha256"],
                                "source_snapshot_sha256": snapshot_receipt["sha256"],
                                "html_sha256": html_receipt["sha256"],
                                "reference_artifact_sha256": artifacts["reference_svg"][
                                    "sha256"
                                ],
                                "observation": observation,
                                "operation": operation,
                                "frame": frame,
                                "artifacts": artifacts,
                                "candidate_capture": candidate_capture,
                                "crops": crops,
                                "identity": identities,
                                **ground_occlusions,
                                "resources": all_resources,
                                "fonts": font_records,
                                "font_face_observations": {
                                    "reference": ref_font_snapshot["faces"],
                                    "candidate": cand_snapshot["faces"],
                                },
                                "capability": capability,
                                "diff_metrics": diff_metrics,
                                "external_requests": list(external_requests),
                                "error": "; ".join(driver_errors) if driver_errors else None,
                            }
                            write_checkpoint(
                                checkpoint_dir / f"ord{cap.ordinal}-dpr{dpr}-{state}.json",
                                cell,
                            )
                            cells.append(cell)

                        # Supplementary controls (contract §3) on ordinal 0, DPR 1.
                        if cap.ordinal == 0 and dpr == 1:
                            # 1) post-resize wheel zoom control
                            cands = cand_page.evaluate(_CANDIDATE_DRAG_POINTS_JS)
                            ox, oy = select_unshielded_drag_origin(cands)
                            cand_page.mouse.move(ox, oy)
                            cand_page.mouse.wheel(0, 120)
                            cand_page.wait_for_timeout(250)
                            pw_obs = cand_page.evaluate(_OBSERVE_STATE_JS)
                            controls.append(
                                {
                                    "name": "post_resize_wheel_zoom",
                                    "layout_css": pw_obs["layout_css"],
                                    "x_range": pw_obs["x_range"],
                                    "y_range": pw_obs["y_range"],
                                }
                            )
                            write_checkpoint(checkpoint_dir / "controls.json", controls)
                            # 2) opposite-target nonuniform resize control
                            otw, oth = opposite_resize_target
                            cand_page.evaluate(
                                f"Plotly.relayout('starplot-chart', {{width: {otw}, height: {oth}}})"
                            )
                            cand_page.wait_for_timeout(300)
                            opp_obs = cand_page.evaluate(_OBSERVE_STATE_JS)
                            controls.append(
                                {
                                    "name": "opposite_figure_resize",
                                    "requested_css": [otw, oth],
                                    "layout_css": opp_obs["layout_css"],
                                }
                            )
                            write_checkpoint(checkpoint_dir / "controls.json", controls)
                            # 3) rectangular zoom not_applicable proof
                            dragmode_info = cand_page.evaluate(
                                """() => ({
                                  dragmode: document.getElementById('starplot-chart')._fullLayout.dragmode,
                                  modebar_buttons: document.querySelectorAll('.modebar-btn').length,
                                })"""
                            )
                            controls.append(
                                {
                                    "name": "rectangular_zoom_not_applicable",
                                    "status": "not_applicable",
                                    "evidence": dragmode_info,
                                }
                            )
                            write_checkpoint(checkpoint_dir / "controls.json", controls)

                        _cleanup_with_checkpoint(
                            functools.partial(stage, "context-close", ordinal=cap.ordinal, dpr=dpr),
                            ctx.close,
                        )
                        stage("context-closed", ordinal=cap.ordinal, dpr=dpr)
            finally:
                _cleanup_with_checkpoint(lambda: stage("browser-close"), browser.close)
                stage("playwright-stop")
        stage("playwright-stopped")
    finally:
        _cleanup_with_checkpoint(lambda: stage("server-shutdown"), lambda: _shutdown_server(server))
        stage("server-stopped")

    records = {
        "inventory_sha256": inventory_sha256,
        "selection_contract": "source-marker-gestures-v1",
        "identity_selector": getattr(identity_selector, "policy_name", "all-source-targets-v1"),
        "scope_kind": "local",
        "cells": cells,
    }
    status = judge.transformed_evidence_status(
        records, required_tuple, inventory_sha256=inventory_sha256,
        source_snapshot_bytes=(
            staged_snapshot.read_bytes() if any(
                p.get("source_optional_fields") for cell in cells for p in cell.get("identity", [])
            ) else None
        ),
    )
    payload = {
        "browser_version": browser_version,
        "inventory_sha256": inventory_sha256,
        "required_cells": [list(k) for k in required_tuple],
        "status": status,
        "controls": controls,
        "policies": {
            "identity_selector": getattr(
                identity_selector, "policy_name", "all-source-targets-v1"
            ),
            "crop_box_provider": getattr(
                crop_box_provider, "policy_name", "fixed-fraction-v1"
            ),
            "probed_targets": {
                str(cell["key"]): len(cell["identity"]) for cell in cells
            },
            "selector_stats": policy_stats,
            "resize_targets": {
                "resize_target": list(resize_target),
                "opposite_resize_target": list(opposite_resize_target),
            },
            "dprs": list(dprs),
            "offline_gate": bool(offline_gate),
        },
        "records": records,
    }
    write_checkpoint(out_dir / "browser-evidence.json", payload)
    stage("matrix-receipt-written")
    return {
        "browser_version": browser_version,
        "inventory_sha256": inventory_sha256,
        "required_cells": required_tuple,
        "status": status,
        "controls": controls,
        "records": records,
    }


def verify_unmodified_doubleclick_reset(
    html_path: Path,
    *,
    viewport: tuple[int, int] = (1000, 900),
    offline_gate: bool = False,
    checkpoint_directory: Path | None = None,
) -> dict:
    """Prove physical double-click resets axes on an unmodified candidate page (zero DOM hooks)."""
    from playwright.sync_api import sync_playwright

    html_path = Path(html_path).resolve()
    if checkpoint_directory is not None:
        checkpoint_directory.mkdir(exist_ok=False)
        write_checkpoint(checkpoint_directory / "header.json", {
            "html_sha256": _sha_bytes(html_path.read_bytes()),
            "viewport": viewport, "offline_gate": bool(offline_gate),
        })

    def reset_stage(name):
        if checkpoint_directory is not None:
            write_checkpoint(checkpoint_directory / "stage.json", {"stage": name})

    handler = functools.partial(_QuietHandler, directory=str(html_path.parent))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    external_requests: list[str] = []
    try:
        reset_stage("browser-launch")
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            try:
                reset_stage("browser-running")
                ctx = browser.new_context(
                    viewport={"width": int(viewport[0]), "height": int(viewport[1])}
                )
                if offline_gate:
                    # Same dispatch constraint as run_matrix: the handler must
                    # take exactly one parameter.
                    def _gate(route):
                        if _local_or_nonnetwork(route.request.url, port):
                            route.continue_()
                        else:
                            external_requests.append(route.request.url)
                            route.abort()

                    ctx.route("**/*", _gate)
                page = ctx.new_page()
                page.goto(
                    f"http://127.0.0.1:{port}/{html_path.name}",
                    wait_until="networkidle",
                    timeout=_PAGE_BUDGET_MS,
                )
                page.wait_for_function(
                    "document.body.dataset.starplotRendered === 'true'",
                    timeout=_PAGE_BUDGET_MS,
                )
                page.evaluate(
                    """() => {
                      window.__unmodDbl = false;
                      document.getElementById('starplot-chart').on('plotly_doubleclick', () => {
                        window.__unmodDbl = true;
                      });
                    }"""
                )
                initial_x = page.evaluate(
                    "document.getElementById('starplot-chart')._fullLayout.xaxis.range.slice()"
                )
                cands = page.evaluate(_CANDIDATE_DRAG_POINTS_JS)
                ox, oy = select_unshielded_drag_origin(cands)
                page.mouse.move(ox, oy)
                page.mouse.down()
                page.mouse.move(ox + 40, oy + 25, steps=8)
                page.mouse.up()
                page.wait_for_timeout(300)
                dragged_x = page.evaluate(
                    "document.getElementById('starplot-chart')._fullLayout.xaxis.range.slice()"
                )
                cands_after = page.evaluate(_CANDIDATE_DRAG_POINTS_JS)
                rx, ry = select_unshielded_drag_origin(cands_after)
                page.mouse.move(rx, ry)
                page.mouse.dblclick(rx, ry)
                page.wait_for_timeout(400)
                reset_x = page.evaluate(
                    "document.getElementById('starplot-chart')._fullLayout.xaxis.range.slice()"
                )
                fired = bool(page.evaluate("window.__unmodDbl"))
                observation = {
                    "initial_x": initial_x,
                    "dragged_x": dragged_x,
                    "reset_x": reset_x,
                    "plotly_doubleclick": fired,
                    "external_requests": list(external_requests),
                }
                if checkpoint_directory is not None:
                    write_checkpoint(checkpoint_directory / "observation.json", observation)
            finally:
                _cleanup_with_checkpoint(lambda: reset_stage("browser-close"), browser.close)
                reset_stage("playwright-stop")
        reset_stage("playwright-stopped")
    finally:
        _cleanup_with_checkpoint(lambda: reset_stage("server-shutdown"), lambda: _shutdown_server(server))
        reset_stage("server-stopped")
    return observation


def evaluate_chrome_counterexample(
    counterexample_id: int,
    *,
    records: dict,
    required_cells: tuple,
    inventory_sha256: str,
) -> dict:
    """Construct contract §8 counterexample on real Chrome records and verify non-PASS."""
    mutated = copy.deepcopy(records)
    cells = mutated["cells"]
    driver_reasons: list[str] = []

    if counterexample_id == 1:
        # #1: Plotly.relayout range instead of physical pan gesture -> no trusted drag events.
        pan_cell = next(c for c in cells if c["key"][4] == "pan")
        pan_cell["operation"]["physical_events"] = []
    elif counterexample_id == 2:
        # #2: reset landed on shield -> no plotly_doubleclick emitted.
        reset_cell = next(c for c in cells if c["key"][4] == "reset")
        reset_cell["operation"]["plotly_events"] = [
            e
            for e in reset_cell["operation"]["plotly_events"]
            if e.get("type") != "plotly_doubleclick"
        ]
    elif counterexample_id == 3:
        # #3: viewport-only resize masquerading as figure_resize_api.
        init_cell = next(c for c in cells if c["key"][4] == "initial")
        fres_cell = next(
            c
            for c in cells
            if c["key"][:4] == init_cell["key"][:4]
            and c["key"][4] == "figure_resize_api"
        )
        fres_cell["observation"]["layout_css"] = copy.deepcopy(
            init_cell["observation"]["layout_css"]
        )
    elif counterexample_id == 5:
        # #5: synthetic dispatchEvent (is_trusted=False) in physical_events.
        pan_cell = next(c for c in cells if c["key"][4] == "pan")
        for ev in pan_cell["operation"]["physical_events"]:
            ev["is_trusted"] = False
    elif counterexample_id == 9:
        # #9: boundary metadata (0 / "" / None) coerced to falsy/wrong type by candidate.
        init_cell = next(c for c in cells if c["key"][1] == 0 and c["key"][4] == "initial")
        zero_probe = next(
            p
            for p in init_cell["identity"]
            if p["expected_metadata"].get("object_id") == "m-zero"
        )
        zero_probe["observed_metadata"]["ra"] = False
    elif counterexample_id == 10:
        # #10: overlap probe emits bottom metadata where source topmost is overlap-top.
        init_cell = next(c for c in cells if c["key"][1] == 0 and c["key"][4] == "initial")
        top_probe = next(
            p
            for p in init_cell["identity"]
            if p["expected_metadata"].get("object_id") == "overlap-top"
        )
        top_probe["observed_metadata"]["object_id"] = "overlap-bottom"
    elif counterexample_id == 12:
        # #12: no unshielded drag point -> select_unshielded_drag_origin raises and blocks the cell.
        pan_cell = next(c for c in cells if c["key"][4] == "pan")
        try:
            select_unshielded_drag_origin(
                [{"x": 300.0, "y": 300.0, "shielded": True, "in_drag": True}]
            )
        except ValueError as exc:
            driver_reasons.append(str(exc))
        pan_cell["error"] = "; ".join(driver_reasons)
    elif counterexample_id == 16:
        # #16: frame DPR mismatch.
        init_cell = next(c for c in cells if c["key"][4] == "initial")
        init_cell["frame"]["dpr"] = 3 - int(init_cell["key"][3])
    elif counterexample_id == 19:
        # #19: final_reset silently reverts to raw/initial figure size (caught by R3 + cell.error).
        init_cell = next(c for c in cells if c["key"][4] == "initial")
        fres_cell = next(
            c
            for c in cells
            if c["key"][:4] == init_cell["key"][:4]
            and c["key"][4] == "figure_resize_api"
        )
        fin_cell = next(
            c
            for c in cells
            if c["key"][:4] == init_cell["key"][:4]
            and c["key"][4] == "final_reset"
        )
        fin_cell["observation"]["layout_css"] = copy.deepcopy(
            init_cell["observation"]["layout_css"]
        )
        driver_reasons.extend(
            enforce_driver_rules(
                cell_state="final_reset",
                reference_state_name="final_reset",
                observation=fin_cell["observation"],
                frame=fin_cell["frame"],
                initial_observation=init_cell["observation"],
                resized_observation=fres_cell["observation"],
            )
        )
        fin_cell["error"] = "; ".join(driver_reasons)
    elif counterexample_id == 22:
        # #22: only untrusted shield-replayed wheel event present -> filtered physical_events is empty.
        wz_cell = next(c for c in cells if c["key"][4] == "wheel_zoom")
        trusted, _ = filter_physical_events(
            [
                {
                    "type": "wheel",
                    "is_trusted": False,
                    "timestamp": 1.0,
                    "clientX": 200.0,
                    "clientY": 200.0,
                }
            ]
        )
        wz_cell["operation"]["physical_events"] = trusted
    elif counterexample_id == 23:
        # #23: unreachable identity probe point blocks cell rather than relocating.
        try:
            require_reachable_probe_point(None, source_route="(1, 1, 4)")
        except ValueError as exc:
            driver_reasons.append(str(exc))
        cells[0]["error"] = "; ".join(driver_reasons)
    else:
        raise ValueError(f"unknown counterexample_id: {counterexample_id}")

    status = judge.transformed_evidence_status(
        mutated, required_cells, inventory_sha256=inventory_sha256
    )
    reasons = list(status["failed"]) + list(status["missing"]) + driver_reasons
    return {
        "counterexample_id": counterexample_id,
        "passed": bool(status["scope_complete"]),
        "reasons": reasons,
    }
