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

import functools
import hashlib
import http.server
import json
import math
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

_DELIVERY_SUFFIX = "-external-directory"
_RUNNER = """import runpy, sys
from pathlib import Path

script = Path(sys.argv[1]).resolve()
delivery_dir = Path(sys.argv[2])
suffix = sys.argv[3]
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
    out = subprocess.run(
        [sys.executable, str(runner), str(interactive_script),
         str(delivery_dir), _DELIVERY_SUFFIX],
        cwd=str(delivery_dir), capture_output=True, text=True,
        env=env, timeout=1200, check=False,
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
        "same_scene": bool(hashes)
        and all(
            h["script_export_scene_hash"] == h["delivery_export_scene_hash"]
            for h in hashes.values()
        ),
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
                for target in targets:
                    sroute = target["source_route"]
                    node = None
                    for n in capture.nodes:
                        if str(tuple(n.route)) == sroute:
                            node = n
                            break
                    anchor = browser_policies._anchor(node) if node else None
                    if anchor is None and node is not None:
                        anchor = target.get("reference_source_point")
                    if anchor is None:
                        errors.append(f"probe anchor unresolved: {sroute}")
                        continue
                    px, py = _probe_screen_point(capture, observed, anchor)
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
                errors.extend(probe_navigation_errors(observed, after_probes["state"], after_probes["events"]))
            for p in identity:
                if not _delivery_probe_passes(p):
                    errors.append(
                        f"delivery probe invalid: {p['source_route']} "
                        f"{p['observed_event']['type']} match={p['match']} "
                        f"trusted={p['observed_event']['trusted']}"
                    )
            if len(identity) != 2 * len(targets) or (not targets and any(n.metadata for n in capture.nodes)):
                errors.append("delivery probes missing for selected targets")

            page.mouse.move(0, 0)
            page.wait_for_timeout(60)

            # Physical pan + double-click reset on the unmodified delivery page.
            reset = {"skipped": "no drag point" if not observed else None}
            if observed:
                ox = observed["axes_box_css"][0] + observed["axes_box_css"][2] / 2
                oy = observed["axes_box_css"][1] + observed["axes_box_css"][3] / 2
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
        "resources": resources,
        "external_requests": external_requests,
        "probes": len(identity),
        "probes_exact": sum(_delivery_probe_passes(p) for p in identity),
        "errors": errors,
        "status": "PASS" if not errors else "FAIL",
    }
    (out_dir / "delivery-evidence.json").write_text(json.dumps(record, indent=1))
    return record
