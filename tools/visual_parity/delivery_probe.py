"""H5 delivery-mode verification: re-export the same compiled scene to
``data_mode="external" + library_mode="directory"`` and physically verify the
offline-capable artifact.

The interactive example scripts only emit ``inline`` outputs (pinned by the
AST pair contract).  ``run_delivery_export`` executes the interactive script
with ``starplot.interactive.plots.export_scene_html`` wrapped so every export
also writes an ``external+directory`` artifact of the **same ScenePackage** —
byte-identical layers/manifest to what a user calling ``export_scene_html``
with those modes would produce.  ``verify_delivery_initial`` then serves the
delivery directory, opens the page under an offline gate, waits for
``starplotRendered``, runs the bounded-stratified identity probes, performs a
physical pan + double-click reset, and records resource receipts for every
bundle artifact the page fetched.
"""

from __future__ import annotations

import argparse
import base64
import functools
import hashlib
import http.server
import json
import math
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.visual_parity import browser_policies, judge
from tools.visual_parity.transformed_browser import (
    _GRID_WARM_JS,
    _INSTALL_LISTENERS_JS,
    _OBSERVE_STATE_JS,
    _launch_browser,
    _local_or_nonnetwork,
    bind_identity_probe_from_source,
    build_resource_receipt,
    filter_physical_events,
    probe_click_wait_ms,
    probe_navigation_errors,
)
from tools.visual_parity.transformed_svg_reference import (
    IDENTITY,
    multiply,
    parse_transform,
    point,
)

_DELIVERY_SUFFIX = "-external-directory"
# These are the two independently verified opaque-ground controls in the
# original Horizon Gradient source, not a generic missing-identity fallback.
_GROUND_NEGATIVE_TARGETS = {
    "ground_occlusion": ("m:83", (1, 1, 5, 0)),
    "ground_star_occlusion": ("hip:93015", (1, 1, 10, 658)),
}
_GROUND_EXAMPLE = "examples/horizon_gradient.py"
_RUNNER = """import random, runpy, sys
from pathlib import Path
import numpy as np

script = Path(sys.argv[1]).resolve()
delivery_dir = Path(sys.argv[2])
suffix = sys.argv[3]
seed = int(sys.argv[4])
random.seed(seed)
np.random.seed(seed)
# run_path does not add the script's directory to sys.path; sibling imports
# need it (same role as import_root in the harness run_script runner).
sys.path.insert(0, str(script.parent))

import starplot.interactive.plots as plots
from starplot.interactive.web_export import export_scene_html as _orig

_hashes = {}

def _wrapped(scene, filename, **kwargs):
    # The script's own export must run first and must succeed or fail exactly
    # as it would unwrapped; the secondary delivery export never poisons it.
    result = _orig(scene, filename, **kwargs)
    base = Path(filename)
    delivery = delivery_dir / (base.stem + suffix)
    try:
        delivery_result = _orig(
            scene,
            # suffix carries no extension; append .html literally so a dotted
            # stem (chart.v2) is not truncated by with_suffix.
            Path(str(delivery) + ".html"),
            data_mode="external",
            library_mode="directory",
        )
        _hashes[base.stem] = {
            "script_export_scene_hash": result.scene_hash,
            "delivery_export_scene_hash": delivery_result.scene_hash,
        }
    except Exception as exc:  # noqa: BLE001
        (delivery_dir / "_delivery_error.txt").write_text(
            f"{type(exc).__name__}: {exc}"
        )
    return result

plots.export_scene_html = _wrapped
try:
    runpy.run_path(str(script), run_name="__main__")
finally:
    import json
    (delivery_dir / "_delivery_hashes.json").write_text(
        json.dumps(_hashes, indent=1, sort_keys=True)
    )
"""


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def run_delivery_export(
    interactive_script: Path,
    delivery_dir: Path,
    *,
    env: dict | None = None,
    log: Path | None = None,
    expected_scene_hashes: dict[str, str] | None = None,
    seed: int = 0,
) -> dict:
    """Execute ``interactive_script`` with cwd=``delivery_dir``; additionally
    write the same scene's ``external+directory`` export beside the script's
    own duplicate outputs there.

    cwd is deliberately NOT the bound candidate directory: the script's own
    relative exports re-mint fresh bytes (nonce) and would otherwise overwrite
    the binding-recorded candidate artifacts.
    """
    delivery_dir = Path(delivery_dir)
    delivery_dir.mkdir(parents=True, exist_ok=True)
    runner = delivery_dir / "_delivery_runner.py"
    runner.write_text(_RUNNER)
    process_env = os.environ.copy() if env is None else dict(env)
    process_env["PYTHONHASHSEED"] = str(seed)
    out = subprocess.run(
        [sys.executable, str(runner), str(interactive_script),
         str(delivery_dir), _DELIVERY_SUFFIX, str(seed)],
        cwd=str(delivery_dir), capture_output=True, text=True,
        env=process_env, timeout=1200, check=False,
    )
    if log is not None:
        log.write_text(out.stdout + "\n" + out.stderr)
    htmls = sorted(delivery_dir.glob(f"*{_DELIVERY_SUFFIX}.html"))
    bundles = sorted(delivery_dir.glob(f"*{_DELIVERY_SUFFIX}.scene"))
    files = {}
    for d in bundles:
        for p in sorted(d.rglob("*")):
            if p.is_file():
                files[str(p.relative_to(delivery_dir))] = {
                    "sha256": _sha_bytes(p.read_bytes()),
                    "byte_length": p.stat().st_size,
                }
    for h in htmls:
        files[h.name] = {
            "sha256": _sha_bytes(h.read_bytes()),
            "byte_length": h.stat().st_size,
        }
    delivery_error = delivery_dir / "_delivery_error.txt"
    hashes_file = delivery_dir / "_delivery_hashes.json"
    hashes = (
        json.loads(hashes_file.read_text()) if hashes_file.exists() else {}
    )
    paired_same = bool(hashes) and all(
        h["script_export_scene_hash"] == h["delivery_export_scene_hash"]
        for h in hashes.values()
    )
    original_same = expected_scene_hashes is not None and expected_scene_hashes == {
        stem: h["script_export_scene_hash"] for stem, h in hashes.items()
    }
    return {
        "runner_rc": out.returncode,
        "stderr_tail": out.stderr[-2000:],
        "html": [h.name for h in htmls],
        "bundles": [d.name + "/" for d in bundles],
        "bundle_files": files,
        "delivery_error": (
            delivery_error.read_text().strip() if delivery_error.exists() else None
        ),
        "scene_hashes": hashes,
        "paired_same_scene": paired_same,
        "original_same_scene": original_same,
        "expected_scene_hashes": expected_scene_hashes,
        "same_scene": paired_same and original_same,
        "seed": seed,
        "log": str(log) if log else None,
    }


def _serve(root: Path):
    class _Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            try:
                super().do_GET()
            except BrokenPipeError:
                pass

    handler = functools.partial(_Quiet, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _probe_screen_point(capture, layout, anchor):
    """Project an absolute source anchor through the observed candidate axes."""
    x, y = browser_policies._source_to_screen(capture, {
        "axes_box_source_css": layout["axes_box_css"],
        "x_range": layout["x_range"], "y_range": layout["y_range"],
    }, *anchor)
    return [x, y]


def _absolute_source_anchor(node, nodes):
    """Convert a typed marker call's local anchor to the source figure frame.

    Canvas glyph anchors are local to the nested axes SVG (and may sit under
    another transformed group). The delivery axes mapping expects absolute
    figure coordinates, as does ``world_motion`` in the SVG reference.
    """
    anchor = browser_policies._anchor(node)
    if anchor is None:
        return None
    ctm = IDENTITY
    for depth in range(len(node.route) + 1):
        ancestor = nodes.get(tuple(node.route[:depth]))
        if ancestor is None:
            raise ValueError(f"missing source ancestor: {node.route[:depth]}")
        attrs = ancestor.attrs or {}
        local = parse_transform(attrs.get("transform", ""))
        if ancestor.kind == "svg":
            props = ancestor.properties
            width, height = props["width"], props["height"]
            if (attrs.get("viewBox") != f"0 0 {width} {height}"
                    or attrs.get("preserveAspectRatio") is not None
                    or attrs.get("overflow") not in (None, "hidden")):
                raise ValueError("unsupported source viewport in delivery anchor")
            local = multiply(local, (1, 0, 0, 1, props.get("x") or 0, props.get("y") or 0))
        ctm = multiply(ctm, local)
    return point(ctm, anchor)


def _target_source_anchor(target, nodes):
    # The actual visible native reference hit is preferred, even on ordinary
    # markers; do not replace it with a center which may be partly occluded.
    reference_point = target.get("reference_source_point")
    if reference_point is not None:
        return reference_point
    route = target.get("route_tuple")
    node = nodes.get(tuple(route)) if route is not None else None
    if node is None:
        node = next((n for route, n in nodes.items()
                     if str(route) == target["source_route"]), None)
    return _absolute_source_anchor(node, nodes) if node is not None else None


def _delivery_identity_probe(target, point, kind, emitted, raw_physical):
    matching = [event for event in emitted if event["type"] == kind]
    event = matching[-1] if matching else {}
    timestamp = event.get("timestamp")
    trusted, _ = filter_physical_events(raw_physical)
    near = [e for e in trusted if judge._physical_valid([e], xy=point)
            and judge._number(timestamp) and e["timestamp"] <= timestamp]
    if kind == "hover":
        gesture = judge._gesture(near, [judge._MOVE])
    else:
        down_seen = gesture = False
        for physical in near:
            if physical["type"] in judge._DOWN:
                down_seen = True
            if down_seen and physical["type"] in judge._UP:
                gesture = True
                break
    probe = bind_identity_probe_from_source(
        target=target, expected_css=point, observed_metadata=event.get("metadata"),
        metadata_source=event.get("metadata_source"), physical_events=near,
        kind=kind, trusted=bool(event and gesture),
    )
    probe["emitted_event"] = {k: event[k] for k in ("type", "timestamp", "event_trusted") if k in event}
    return probe


def _delivery_probe_passes(probe):
    return probe["match"] == "exact" and probe["observed_event"]["trusted"]


def _validate_ground_reference(example, target, field, proof):
    """Fail closed on anything other than a pinned, proven negative target."""
    spec = _GROUND_NEGATIVE_TARGETS.get(field)
    if example != _GROUND_EXAMPLE or spec is None:
        raise ValueError("unrecognized delivery ground negative control")
    target_id, route = spec
    if (
        target.get("source_route") != str(route)
        or tuple(target.get("route_tuple", ())) != route
        or target.get("expected_metadata", {}).get("object_id") != target_id
        or not judge._ground_negative_valid(proof, target_id, list(route))
    ):
        raise ValueError(f"invalid pinned inline ground proof: {field}")


def _delivery_ground_record(capture, target, point):
    binding = target.get("ground_negative_reference")
    if binding is None:
        return None
    field, proof = binding["field"], binding["proof"]
    _validate_ground_reference(capture.source.original, target, field, proof)
    if not judge._vector(target.get("reference_source_point"), 2):
        raise ValueError(f"missing independent reference point for {field}")
    return {
        "field": field,
        "target_id": proof["target_id"],
        "source_route": proof["source_route"],
        # The hit stack is from the pinned inline source reference, not a
        # claim that the candidate's browser DOM independently proved it.
        "hit_stack": proof["hit_stack"],
        "inline_reference_proof": proof,
        "reference_source_point": target["reference_source_point"],
        "point": point,
    }


def _delivery_negative_probe(point, emitted, raw_physical):
    trusted, _ = filter_physical_events(raw_physical)
    return {
        # Preserve every observed hover/click, including the wrong identity.
        "emitted": emitted,
        "physical": [e for e in trusted if judge._physical_valid([e], xy=point)],
    }


def _delivery_negative_passes(record, *, navigation_unchanged):
    target_id, route = _GROUND_NEGATIVE_TARGETS[record["field"]]
    return navigation_unchanged and judge._ground_negative_valid(
        record, target_id, list(route)
    )


def _delivery_drag_origin(observed):
    """Use identical integer request coordinates for drag and reset receipt.

    Chromium's trusted MouseEvent clientX/Y can truncate fractional requests
    on both axes, making a valid double click exceed the 1px Euclidean gate.
    """
    x, y, width, height = observed["axes_box_css"]
    return round(x + width / 2), round(y + height / 2)


def verify_delivery_initial(
    html_path: Path,
    capture,
    targets: list[dict],
    out_dir: Path,
    *,
    viewport: tuple[int, int] = (1280, 1280),
) -> dict:
    """Physical initial-state verification of one offline delivery artifact.

    Returns a receipt dict (never raises on interaction findings — every
    anomaly lands in ``errors`` so the caller stays fail-closed).
    """
    from playwright.sync_api import sync_playwright

    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    root = Path(html_path).resolve().parent
    server = _serve(root)
    errors: list[str] = []
    identity: list[dict] = []
    negative_occlusions: list[dict] = []
    probe_navigation = None
    resources: list[dict] = []
    external_requests: list[str] = []
    observed: dict = {}
    try:
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            ctx = browser.new_context(
                viewport={"width": viewport[0], "height": viewport[1]}
            )

            # See run_matrix: Playwright calls handlers taking >1 parameter
            # with (route, request), so this must take exactly `route`.
            def _route(route):
                if _local_or_nonnetwork(route.request.url, server.server_port):
                    route.continue_()
                else:
                    external_requests.append(route.request.url)
                    route.abort()

            ctx.route("**/*", _route)
            page = ctx.new_page()
            responses: list[tuple] = []

            def _on_resp(resp):
                if resp.url.endswith("/favicon.ico"):
                    return
                try:
                    responses.append((resp.url, resp.status, resp.body(), None, "network"))
                except Exception as exc:  # noqa: BLE001
                    served_root = root
                    parsed = urlparse(resp.url)
                    rel = parsed.path.lstrip("/")
                    served = (served_root / rel).resolve()
                    body = None
                    try:
                        if served.is_relative_to(served_root.resolve()) and served.is_file():
                            body = served.read_bytes()
                    except ValueError:
                        body = None
                    if body is not None:
                        responses.append(
                            (resp.url, resp.status, body, None,
                             f"served-file after body() error: {type(exc).__name__}")
                        )
                    else:
                        responses.append((resp.url, resp.status, b"", str(exc), None))

            page.on("response", _on_resp)
            page.goto(
                f"http://127.0.0.1:{server.server_port}/{Path(html_path).name}",
                wait_until="networkidle",
                timeout=300_000,
            )
            try:
                page.wait_for_function(
                    "document.body.dataset.starplotRendered === 'true'"
                    " || document.body.dataset.starplotError !== undefined",
                    timeout=300_000,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"render did not settle within 300s: {type(exc).__name__}")
            page.evaluate(_INSTALL_LISTENERS_JS)
            double_click_delay = page.evaluate(
                "() => document.getElementById('starplot-chart')._context.doubleClickDelay"
            )
            if (type(double_click_delay) not in (int, float)
                    or not math.isfinite(double_click_delay) or double_click_delay < 0):
                raise ValueError("cannot establish delivery double-click window")
            try:
                page.wait_for_function(_GRID_WARM_JS, timeout=300_000)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"grid pick did not warm within page-budget: {type(exc).__name__}")

            observed = page.evaluate(
                """() => {
                  const gd = document.getElementById('starplot-chart');
                  const L = gd && gd._fullLayout;
                  const plot = gd && gd.querySelector('.nsewdrag');
                  const r = plot ? plot.getBoundingClientRect() : null;
                  return L && r ? {
                    x_range: L.xaxis.range.slice(),
                    y_range: L.yaxis.range.slice(),
                    layout_css: {width: L.width, height: L.height},
                    axes_box_css: [r.left, r.top, r.width, r.height],
                    rendered: document.body.dataset.starplotRendered === 'true',
                    error: document.body.dataset.starplotError || null,
                  } : null;
                }"""
            )
            if observed is None:
                errors.append("no _fullLayout/.nsewdrag observed")
            elif not observed["rendered"] or observed["error"]:
                errors.append("delivery did not render successfully")

            # Bounded-stratified identity probes at capture-anchor-derived points.
            if observed:
                last_click = page.evaluate("performance.now()")
                probe_event_start = page.evaluate("window.__h3Plotly.length")
                source_nodes = {tuple(n.route): n for n in capture.nodes}
                for target in targets:
                    sroute = target["source_route"]
                    anchor = _target_source_anchor(target, source_nodes)
                    if anchor is None:
                        errors.append(f"probe anchor unresolved: {sroute}")
                        continue
                    px, py = _probe_screen_point(capture, observed, anchor)
                    negative = _delivery_ground_record(capture, target, [px, py])
                    if negative is not None:
                        negative_occlusions.append(negative)
                    for kind in ("hover", "click"):
                        page.mouse.move(2, 2)
                        page.wait_for_timeout(40)
                        page.evaluate(
                            "() => { window.__h3Physical.length = 0; window.__h3HoverClick.length = 0; }"
                        )
                        if kind == "hover":
                            page.mouse.move(px, py)
                        else:
                            wait_ms = probe_click_wait_ms(
                                double_click_delay, last_click, page.evaluate("performance.now()"),
                            )
                            if wait_ms:
                                page.wait_for_timeout(wait_ms)
                            page.mouse.click(px, py)
                            last_click = page.evaluate("performance.now()")
                        page.wait_for_timeout(160)
                        receipt = page.evaluate("() => ({hc: window.__h3HoverClick, phys: window.__h3Physical})")
                        if negative is not None:
                            negative[kind] = _delivery_negative_probe(
                                [px, py], receipt["hc"], receipt["phys"]
                            )
                        else:
                            identity.append(
                                _delivery_identity_probe(target, [px, py], kind, receipt["hc"], receipt["phys"])
                            )
                wait_ms = probe_click_wait_ms(double_click_delay, last_click, page.evaluate("performance.now()"))
                if wait_ms:
                    page.wait_for_timeout(wait_ms)
                after_probes = page.evaluate(
                    f"i => ({{state: ({_OBSERVE_STATE_JS})(), events: window.__h3Plotly.slice(i)}})",
                    probe_event_start,
                )
                navigation_errors = probe_navigation_errors(
                    observed, after_probes["state"], after_probes["events"]
                )
                if negative_occlusions and any(
                    event["type"] in {"plotly_relayout", "plotly_autosize"}
                    for event in after_probes["events"]
                ):
                    navigation_errors.append("ground negative probes observed navigation events")
                errors.extend(navigation_errors)
                probe_navigation = {
                    "before": {key: observed[key] for key in ("x_range", "y_range", "layout_css")},
                    "after": {key: after_probes["state"][key] for key in ("x_range", "y_range", "layout_css")},
                    "events": after_probes["events"],
                    "unchanged": not navigation_errors,
                }
                for negative in negative_occlusions:
                    negative["passed"] = _delivery_negative_passes(
                        negative, navigation_unchanged=probe_navigation["unchanged"]
                    )
                    if not negative["passed"]:
                        errors.append(f"delivery ground negative invalid: {negative['field']}")
            for p in identity:
                if not _delivery_probe_passes(p):
                    errors.append(
                        f"delivery probe invalid: {p['source_route']} "
                        f"{p['observed_event']['type']} match={p['match']} "
                        f"trusted={p['observed_event']['trusted']}"
                    )
            probe_count = len(identity) + sum(
                kind in negative for negative in negative_occlusions for kind in ("hover", "click")
            )
            if probe_count != 2 * len(targets) or (not targets and any(n.metadata for n in capture.nodes)):
                errors.append("delivery probes missing for selected targets")

            page.mouse.move(0, 0)
            page.wait_for_timeout(60)

            # Physical pan + double-click reset on the unmodified delivery page.
            reset = {"skipped": "no drag point" if not observed else None}
            if observed:
                ox, oy = _delivery_drag_origin(observed)
                def ranges(state):
                    return [state["x_range"], state["y_range"]]

                pre = ranges(observed)
                page.mouse.move(ox, oy)
                page.mouse.down()
                page.mouse.move(ox + 60, oy + 40, steps=6)
                page.mouse.up()
                page.wait_for_timeout(300)
                mid = ranges(page.evaluate(_OBSERVE_STATE_JS))
                reset_event_start = page.evaluate(
                    "() => { window.__h3Physical.length = 0; return window.__h3Plotly.length; }"
                )
                page.mouse.dblclick(ox, oy)
                page.wait_for_timeout(400)
                post = ranges(page.evaluate(_OBSERVE_STATE_JS))
                dbl = any(
                    e.get("type") == "plotly_doubleclick"
                    for e in page.evaluate("i => window.__h3Plotly.slice(i)", reset_event_start)
                )
                reset_physical, _ = filter_physical_events(page.evaluate("window.__h3Physical.slice()"))
                trusted_dbl = any(e["type"] == "dblclick" and judge._physical_valid([e], xy=[ox, oy])
                                  for e in reset_physical)
                reset = {
                    "requested_point": [ox, oy],
                    "initial_x": pre[0], "initial_y": pre[1],
                    "dragged_x": mid[0], "dragged_y": mid[1],
                    "reset_x": post[0], "reset_y": post[1],
                    "plotly_doubleclick": bool(dbl),
                    "physical_events": reset_physical,
                    "trusted_doubleclick": trusted_dbl,
                    "restored": post == pre,
                }
                if not dbl or not trusted_dbl or any(m == p for m, p in zip(mid, pre, strict=True)) or post != pre:
                    errors.append("delivery pan/reset did not move and restore both initial ranges")
            if observed:
                observed["reset"] = reset

            for (u, st, b, rf, bs) in responses:
                resources.append(
                    build_resource_receipt(
                        out_dir,
                        side="candidate",
                        url=u,
                        status=st,
                        body=b,
                        request_failure=rf,
                        body_source=bs,
                    )
                )
            browser.close()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        server.shutdown()

    if external_requests:
        errors.append("unexpected external requests during offline delivery")
    record = {
        "html": Path(html_path).name,
        "observed": observed,
        "identity": identity,
        "negative_occlusions": negative_occlusions,
        "probe_navigation": probe_navigation,
        "resources": resources,
        "external_requests": external_requests,
        "probes": len(identity) + sum(
            kind in negative for negative in negative_occlusions for kind in ("hover", "click")
        ),
        "probes_exact": sum(_delivery_probe_passes(p) for p in identity)
        + 2 * sum(negative.get("passed", False) for negative in negative_occlusions),
        "errors": errors,
        "status": "PASS" if not errors else "FAIL",
    }
    (out_dir / "delivery-evidence.json").write_text(json.dumps(record, indent=1))
    return record


def _inline_manifest(path):
    data = Path(path).read_bytes()
    found = re.findall(
        rb'<script[^>]*id="starplot-manifest"[^>]*>([^<]+)</script>', data
    )
    if len(found) != 1:
        raise ValueError("missing or duplicate inline manifest")
    return json.loads(base64.b64decode(found[0], validate=True))


def inline_scene_hashes(bindings):
    """Extract scene IDs only from hash-verified bound original HTML files."""
    result = {}
    for binding in bindings:
        path = Path(binding.html_path)
        if _sha_bytes(path.read_bytes()) != binding.html_sha256 or path.stem in result:
            raise ValueError("original inline candidate hash/output mismatch")
        result[path.stem] = _inline_manifest(path)["content_hash"]
    return result


def _verified_bundle_file(directory, name, receipt):
    path = (directory / name).resolve(strict=True)
    if not path.is_relative_to(directory.resolve()) or not path.is_file():
        raise ValueError(f"delivery bundle path escaped: {name}")
    if path.stat().st_size != receipt["byte_length"] or _sha_bytes(path.read_bytes()) != receipt["sha256"]:
        raise ValueError(f"delivery bundle hash mismatch: {name}")
    return path


def reexport_bound_delivery(evidence_dir, output_dir):
    """Re-export only the saved example using the original capture seed."""
    from tools.visual_parity.harness import bind_outputs
    from tools.visual_parity.source_svg_reference import load_native_captures

    evidence_dir, output_dir = Path(evidence_dir).resolve(), Path(output_dir).resolve()
    if output_dir.is_relative_to(evidence_dir):
        raise ValueError("re-export output must be separate from immutable evidence")
    gen = json.loads((evidence_dir / "generation.json").read_text())
    captures = load_native_captures(ROOT / gen["source"]["original"], evidence_dir / "native", seed=gen["generator_random_seed"])
    bindings = bind_outputs(captures, evidence_dir / "candidate")
    if [b.html_sha256 for b in bindings] != [item["html_sha256"] for item in gen["bindings"]]:
        raise ValueError("saved candidate hash mismatch")
    output_dir.mkdir(parents=True, exist_ok=False)
    env = os.environ.copy()
    env["STARPLOT_DATA_PATH"] = gen["environment"]["bound_data_locator"]
    env["PYTHONPATH"] = os.pathsep.join((str(ROOT), str(ROOT / "src"), env.get("PYTHONPATH", "")))
    export = run_delivery_export(ROOT / gen["source"]["interactive"], output_dir, env=env,
                                 log=output_dir / "delivery-export.log", expected_scene_hashes=inline_scene_hashes(bindings), seed=gen["generator_random_seed"])
    (output_dir / "delivery-export-receipt.json").write_text(json.dumps(export, indent=2))
    return export


def replay_delivery(evidence_dir, output_dir, *, delivery_dir=None):
    """Recheck an immutable single-output delivery bundle without regenerating it.

    Bind its exact external bundle and sibling inline scene to the saved export
    receipt, and the original source/browser matrix separately. A rerun scene
    may differ from the original inline scene (e.g. label layout); disclose
    that difference rather than conflating the two scene hashes.
    """
    from tools.visual_parity.harness import (
        _BROWSER_POLICIES,
        bind_delivery_reference_points,
        bind_outputs,
    )
    from tools.visual_parity.source_svg_reference import load_native_captures
    from tools.visual_parity.transformed_browser import _extract_source_targets

    evidence_dir, output_dir = Path(evidence_dir).resolve(), Path(output_dir).resolve()
    if output_dir.is_relative_to(evidence_dir):
        raise ValueError("replay output must be separate from immutable evidence")
    gen_file = evidence_dir / "generation.json"
    browser_file = evidence_dir / "browser/browser-evidence.json"
    gen, matrix = (json.loads(p.read_text()) for p in (gen_file, browser_file))
    source = ROOT / gen["source"]["original"]
    captures = load_native_captures(source, evidence_dir / "native", seed=gen["generator_random_seed"])
    (capture,) = captures
    (binding,) = bind_outputs(captures, evidence_dir / "candidate")
    (original_binding,) = gen["bindings"]
    if (binding.html_sha256 != original_binding["html_sha256"]
            or binding.source_snapshot_sha256 != original_binding["source_snapshot_sha256"]
            or capture.svg_sha256 != original_binding["source_svg_sha256"]
            or not gen["source_files_unchanged"]
            or gen["actual_read_provenance"]["status"] != "OBSERVED_READER_INPUTS_V1:PASS"):
        raise ValueError("saved source/inline provenance mismatch")
    for cell in matrix["records"]["cells"]:
        if (cell["source_svg_sha256"] != capture.svg_sha256
                or cell["source_snapshot_sha256"] != binding.source_snapshot_sha256
                or cell["html_sha256"] != binding.html_sha256):
            raise ValueError("inline browser cell provenance mismatch")
    if not matrix["status"]["scope_complete"]:
        raise ValueError("inline browser matrix is not complete")
    directory = evidence_dir / "delivery" if delivery_dir is None else Path(delivery_dir).resolve()
    export = (gen["browser"]["delivery"]["export"] if delivery_dir is None
              else json.loads((directory / "delivery-export-receipt.json").read_text()))
    if export["runner_rc"] != 0 or export["delivery_error"] or not export["same_scene"]:
        raise ValueError("saved delivery export is not a successful same-scene pair")
    files = {name: _verified_bundle_file(directory, name, item)
             for name, item in export["bundle_files"].items()}
    (html_name,) = export["html"]
    html = files[html_name]
    (bundle_name,) = export["bundles"]
    manifest_file = files[bundle_name + "manifest.json"]
    external = json.loads(manifest_file.read_text())
    stem = html.stem.removesuffix(_DELIVERY_SUFFIX)
    sibling_path = directory / f"{stem}.html"
    sibling = _inline_manifest(sibling_path)
    expected = export["scene_hashes"][stem]
    if (external["content_hash"] != expected["delivery_export_scene_hash"]
            or sibling["content_hash"] != expected["script_export_scene_hash"]
            or external != sibling):
        raise ValueError("saved paired inline/external manifests disagree")
    assets = ROOT / "src/starplot/interactive/assets"
    runtime_hashes = {}
    for name in ("starplot-scene-loader.js", "starplot-selection.js", "plotly-scene-adapter.js",
                 "apache-arrow-21.1.0.min.js", "plotly-starplot-3.3.1-starplot-color-v2.min.js"):
        current = (assets / name if not name.startswith(("apache-", "plotly-starplot")) else assets / "vendor" / ("apache-arrow.min.js" if name.startswith("apache-") else name))
        bundled = files[bundle_name + "assets/" + name]
        runtime_hashes[name] = _sha_bytes(current.read_bytes())
        if runtime_hashes[name] != _sha_bytes(bundled.read_bytes()):
            raise ValueError(f"delivery uses stale runtime asset: {name}")
    original = _inline_manifest(binding.html_path)
    policy = _BROWSER_POLICIES[gen["browser"]["policy"]]
    selector = getattr(browser_policies, policy["identity_selector"])
    targets = bind_delivery_reference_points(capture, matrix["records"]["cells"], selector(capture, _extract_source_targets(capture)))
    if any("reference_source_point" not in target for target in targets):
        raise ValueError("inline source reference hit missing for delivery replay")
    # Verify original and paired delivery marker layer identity payloads. The
    # original matrix may have other changed layers; retain the exact list.
    original_layers = {l["id"]: l for l in original["layers"]}
    external_layers = {l["id"]: l for l in external["layers"]}
    changed = sorted(k for k in original_layers.keys() | external_layers.keys()
                     if original_layers.get(k) != external_layers.get(k))
    if any((original_layers.get(k) or external_layers[k])["interactive"] for k in changed):
        raise ValueError("delivery differs from original interactive layer data")
    viewport = (max(1100, math.ceil(capture.width)+240, matrix["policies"]["resize_targets"]["resize_target"][0]+240),
                max(1000, math.ceil(capture.height)+240, matrix["policies"]["resize_targets"]["resize_target"][1]+240))
    output_dir.mkdir(parents=True, exist_ok=False)
    source_input_sha = _sha_bytes((evidence_dir / "native/source-input-data.json").read_bytes())
    candidate_input_sha = _sha_bytes((evidence_dir / "candidate/candidate-input-data.json").read_bytes())
    input_binding = gen["actual_read_provenance"]
    if (source_input_sha != input_binding["source_manifest_sha256"]
            or candidate_input_sha != input_binding["candidate_manifest_sha256"]):
        raise ValueError("source/candidate reader-input receipt mismatch")
    provenance = {
        "generation_sha256": _sha_bytes(gen_file.read_bytes()),
        "browser_evidence_sha256": _sha_bytes(browser_file.read_bytes()),
        "source_svg_sha256": capture.svg_sha256,
        "source_snapshot_sha256": binding.source_snapshot_sha256,
        "source_input_sha256": source_input_sha,
        "candidate_input_sha256": candidate_input_sha,
        "original_matrix_html_sha256": binding.html_sha256,
        "paired_inline_html_sha256": _sha_bytes(sibling_path.read_bytes()),
        "external_html_sha256": _sha_bytes(html.read_bytes()),
        "bundle_files_verified": len(files), "runtime_sha256": runtime_hashes,
        "delivery_export_receipt_sha256": (_sha_bytes((directory / "delivery-export-receipt.json").read_bytes()) if delivery_dir else None),
        "original_matrix_scene_hash": original["content_hash"],
        "paired_delivery_scene_hash": external["content_hash"],
        "original_matrix_scene_equal": original == external,
        "changed_layers_vs_original_matrix": changed,
    }
    (output_dir / "replay-provenance.json").write_text(json.dumps(provenance, indent=2))
    record = verify_delivery_initial(html, capture, targets, output_dir, viewport=viewport)
    record["replay_provenance"] = provenance
    if not provenance["original_matrix_scene_equal"]:
        record["scoped_probe_status"] = record["status"]
        record["errors"].append("paired delivery scene differs from original matrix scene")
        if record["status"] == "PASS":
            record["status"] = "UNVERIFIED"
    (output_dir / "delivery-evidence.json").write_text(json.dumps(record, indent=2))
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Replay a preserved external delivery browser probe")
    parser.add_argument("evidence_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--reexport-only", action="store_true")
    parser.add_argument("--delivery-dir", type=Path)
    args = parser.parse_args()
    if args.reexport_only:
        export = reexport_bound_delivery(args.evidence_dir, args.output_dir)
        print(f"seeded delivery same_scene={export['same_scene']}")
        raise SystemExit(not export["same_scene"])
    result = replay_delivery(args.evidence_dir, args.output_dir, delivery_dir=args.delivery_dir)
    print(f"{result['status']}: {result['probes_exact']}/{result['probes']} probes")
    raise SystemExit(result["status"] != "PASS")
