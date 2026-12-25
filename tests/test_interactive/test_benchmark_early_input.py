"""Fail-closed early-input measurement contracts.

The small browser fixture intentionally uses a Plotly-shaped event emitter but
is driven only through Chrome DevTools Protocol mouse input.  It gives the
measurement helper a deterministic pending grid warm without claiming that a
script-created DOM event is a user input.
"""

from __future__ import annotations

import contextlib
import http.server
import socketserver
import sys
import threading
from pathlib import Path

import pytest

_MODULE_PATH = (
    Path(__file__).resolve().parents[2] / "benchmarks" / "interactive_early_input.py"
)


def _load_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "interactive_early_input", _MODULE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("interactive_early_input", module)
    spec.loader.exec_module(module)
    return module


early_input = _load_module()


@pytest.mark.parametrize(
    ("at_handler", "expected"),
    [
        ({"layer": [2, 0], "other": [1, 1]}, "pending-at-handler"),
        ({"layer": [2, 2], "other": [1, 0]}, "ready-at-handler"),
        ({"layer": [2, 1]}, None),
        ({"other": [2, 2]}, None),
    ],
)
def test_target_layer_readiness_never_uses_another_layers_grid(at_handler, expected):
    timing = {
        "render_at_ms": 1, "armed_at_ms": 2, "dispatch_at_ms": 3,
        "handler_started_at_ms": 4, "emitted_at_ms": 6, "warmed_at_ms": 10,
        "driver_elapsed_ms": 4, "input_trusted": True,
        "index_built_at_arm": False, "index_built_at_handler": True,
        "target_layers_at_arm": {"layer": [2, 0]},
        "target_layers_at_handler": at_handler,
        "target_layers_after_warm": {"layer": [2, 2]},
    }
    result = early_input.evaluate_target_layer_input(timing, "layer")
    assert result.get("classification") == expected
    assert result["status"] == ("measured" if expected else "failed")
    assert early_input.evaluate_early_input(timing)["status"] == "failed"
    assert early_input.evaluate_target_layer_input(
        {**timing, "input_trusted": False}, "layer"
    )["status"] == "failed"


def _valid_timing():
    return {
        "dispatch_at_ms": 100.0,
        "handler_started_at_ms": 112.0,
        "emitted_at_ms": 126.0,
        "warmed_at_ms": 200.0,
        "index_built_at_arm": False,
        "index_built_at_handler": False,
        "input_trusted": True,
    }


def test_evaluate_early_input_accepts_real_pre_warm_timeline():
    result = early_input.evaluate_early_input(_valid_timing())

    assert result == {
        "status": "measured",
        "reason": None,
        "queue_ms": 12.0,
        "page_elapsed_ms": 26.0,
    }


def test_closed_transport_cleanup_preserves_fail_closed_result(caplog):
    class ClosedCDP:
        def send(self, method, _params=None):
            if method == "Page.addScriptToEvaluateOnNewDocument":
                return {"identifier": "fixture"}
            if method == "Page.removeScriptToEvaluateOnNewDocument":
                raise RuntimeError("transport closed")

        def on(self, *_args):
            pass

        def detach(self):
            raise RuntimeError("transport closed")

    class ClosedPage:
        @property
        def context(self):
            return self

        def new_cdp_session(self, _page):
            return ClosedCDP()

        def goto(self, *_args, **_kwargs):
            raise RuntimeError("navigation closed")

        def evaluate(self, *_args):
            raise RuntimeError("transport closed")

    result = early_input.measure_early_input(
        ClosedPage(), "fixture", "hover", 100, lambda _page: {"client": [80, 60]},
        lambda *_args: True,
    )
    assert result["status"] == "failed"
    assert "navigation closed" in result["reason"]
    assert "Could not retain early-input timing" in caplog.text
    assert "Could not remove early-input capture script" in caplog.text
    assert "Could not detach early-input CDP session" in caplog.text
    assert "transport closed" in caplog.text


def test_source_candidate_sampling_never_calls_geometry_or_identity_scan(monkeypatch):
    from benchmarks import interactive_scene_pipeline as pipeline

    def forbidden(*_args):
        pytest.fail("pre-navigation candidates performed page/oracle work")

    monkeypatch.setattr(pipeline, "_source_oracle_geometry", forbidden)
    monkeypatch.setattr(pipeline, "_source_oracle_pick", forbidden)
    oracle = [{"x": [float("nan"), 80.0, float("inf")], "y": [60.0, 60.0, 60.0]}]
    assert pipeline._source_oracle_aim(None, oracle) == {"candidates": [[80.0, 60.0]]}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"dispatch_at_ms": None}, "missing dispatch_at_ms"),
        ({"input_trusted": False}, "input was not trusted"),
        ({"index_built_at_arm": True}, "index was already built before dispatch"),
        ({"index_built_at_handler": True}, "index was built before the page handler"),
        ({"warmed_at_ms": None}, "missing warmed_at_ms"),
        (
            {
                "dispatch_at_ms": 130.0,
                "handler_started_at_ms": 135.0,
                "emitted_at_ms": 140.0,
                "warmed_at_ms": 120.0,
            },
            "dispatch was not before warm",
        ),
        (
            {"handler_started_at_ms": 201.0, "emitted_at_ms": 220.0},
            "handler was not before warm",
        ),
        ({"emitted_at_ms": 99.0}, "emission precedes dispatch"),
        ({"emitted_at_ms": 111.0}, "emission precedes the page handler"),
    ],
)
def test_evaluate_early_input_fails_closed_without_pre_warm_evidence(change, reason):
    timing = _valid_timing()
    timing.update(change)

    result = early_input.evaluate_early_input(timing)

    assert result["status"] == "failed"
    assert result["reason"] == reason


@pytest.mark.parametrize(
    ("dispatch", "handler", "warmed", "classification"),
    [(130, 135, 120, "ready-before-dispatch"), (110, 135, 120, "ready-before-handler")],
)
def test_ready_before_handler_is_diagnostic_not_early_pass(dispatch, handler, warmed, classification):
    timing = {
        **_valid_timing(), "render_at_ms": 90, "armed_at_ms": 95,
        "dispatch_at_ms": dispatch, "handler_started_at_ms": handler,
        "emitted_at_ms": 145, "warmed_at_ms": warmed,
        "warmed_at_handler_ms": warmed, "index_built_at_handler": True,
    }
    assert early_input.evaluate_early_input(timing)["status"] == "failed"
    evidence = early_input.evaluate_ready_before_handler(timing)
    assert evidence["classification"] == classification
    assert evidence["ready_after_render_ms"] == 30
    assert evidence["queue_ms"] == handler - dispatch
    assert evidence["page_elapsed_ms"] == 145 - dispatch


@pytest.mark.parametrize("change", [
    {"input_trusted": False}, {"index_built_at_arm": True},
    {"index_built_at_handler": False}, {"warmed_at_ms": None},
    {"warmed_at_handler_ms": 140}, {"handler_started_at_ms": 100},
    {"emitted_at_ms": 100}, {"armed_at_ms": 140}, {"render_at_ms": 130},
])
def test_ready_before_handler_requires_consistent_trusted_timeline(change):
    timing = {
        **_valid_timing(), "render_at_ms": 90, "armed_at_ms": 95,
        "dispatch_at_ms": 130, "handler_started_at_ms": 135,
        "emitted_at_ms": 145, "warmed_at_ms": 120,
        "warmed_at_handler_ms": 120, "index_built_at_handler": True,
        **change,
    }
    assert early_input.evaluate_ready_before_handler(timing) is None


_FIXTURE_HTML = """<!doctype html>
<meta charset="utf-8">
<style>#starplot-chart { width: 160px; height: 120px; background: #101820; }</style>
<div id="starplot-chart"></div>
<script>
  (() => {
    const gd = document.getElementById("starplot-chart");
    const callbacks = new Map();
    gd.on = (name, callback) => callbacks.set(name, callback);
    gd.emit = (name, payload) => callbacks.get(name)?.(payload);
    gd._starplotGridPick = { entries: [{ grid: null }], warmedAt: null };
    window.__fixture = { trusted: [], targetHandlers: [] };
    const point = { pointIndex: 7, x: 3, y: 5, customdata: ["fixture-row"],
      data: { meta: { starplot_layer_id: "fixture-layer",
        starplot_source_rows: Uint32Array.from([11, 12, 13, 14, 15, 16, 17, 29]) } } };
    const emit = (kind) => {
      window.__fixture.targetHandlers.push({ kind, at: performance.now() });
      const until = performance.now() + 25;
      while (performance.now() < until) { /* deliberate main-thread work */ }
      gd.emit(kind === "hover" ? "plotly_hover" : "plotly_click", {
        points: [point], _starplotGrid: true,
      });
      window.setTimeout(() => {
        gd._starplotGridPick.entries[0].grid = { ready: true };
        gd._starplotGridPick.warmedAt = performance.now();
      }, 0);
    };
    gd.addEventListener("pointermove", (event) => {
      window.__fixture.trusted.push(event.isTrusted);
      emit("hover");
    });
    gd.addEventListener("click", (event) => {
      window.__fixture.trusted.push(event.isTrusted);
      emit("click");
    });
    document.body.dataset.starplotRendered = "true";
  })();
</script>
"""


_ALREADY_WARM_HTML = _FIXTURE_HTML.replace(
    "{ entries: [{ grid: null }], warmedAt: null }",
    "{ entries: [{ grid: { ready: true } }], warmedAt: performance.now() }",
)


_NEVER_WARM_HTML = _FIXTURE_HTML.replace(
    """      window.setTimeout(() => {
        gd._starplotGridPick.entries[0].grid = { ready: true };
        gd._starplotGridPick.warmedAt = performance.now();
      }, 0);""",
    """      // Deliberately leave warmedAt null: it is not a timestamp.""",
)


@contextlib.contextmanager
def _served_fixture(tmp_path, html):
    page = tmp_path / "fixture.html"
    page.write_text(html, encoding="utf-8")
    def handler(*args, **kwargs):
        return http.server.SimpleHTTPRequestHandler(
            *args, directory=str(tmp_path), **kwargs
        )
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/fixture.html"
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture(scope="module")
def chromium():
    pytest.importorskip("playwright.sync_api", reason="playwright is not installed")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except Exception as first_error:  # noqa: BLE001 - bundled Chromium can fail many ways
            executable = Path(
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            )
            if not executable.is_file():
                pytest.skip(f"no usable Chromium: {first_error}")
            try:
                browser = playwright.chromium.launch(
                    executable_path=str(executable), headless=True
                )
            except Exception as error:  # noqa: BLE001 - system Chrome can fail too
                pytest.skip(f"no usable Chromium: {error}")
        try:
            yield browser
        finally:
            browser.close()


def _aim(_page):
    return {"client": [80, 60], "fixture": "independent-source-row-7"}


def test_source_candidate_setup_precedes_navigation(chromium, tmp_path):
    with _served_fixture(tmp_path, _FIXTURE_HTML) as uri:
        page = chromium.new_page()
        try:
            def aim(target):
                assert target.url == "about:blank", "candidate setup waited for render"
                return _aim(target)

            result = early_input.measure_early_input(
                page, uri, "hover", 10_000, aim, lambda *_args: True
            )
        finally:
            page.close()
    assert result["status"] == "measured", result


def test_plotly_mouseup_emit_is_correlated_with_trusted_release(chromium, tmp_path):
    html = _FIXTURE_HTML.replace('gd.addEventListener("click"', 'gd.addEventListener("mouseup"')
    with _served_fixture(tmp_path, html) as uri:
        page = chromium.new_page()
        try:
            result = early_input.measure_early_input(
                page, uri, "click", 10_000, _aim, lambda *_args: True
            )
        finally:
            page.close()
    assert result["status"] == "measured", result
    assert result["timing"]["input_trusted"] is True


def test_live_axes_project_source_candidates_on_each_fresh_navigation(chromium, tmp_path):
    html = _FIXTURE_HTML.replace(
        '    window.__fixture =',
        '''    gd._fullLayout = {
      xaxis: {_offset: 0, _length: 160, l2p: value => value},
      yaxis: {_offset: 0, _length: 120, l2p: value => value},
    };
    window.__fixture =''',
    )
    with _served_fixture(tmp_path, html) as uri:
        page = chromium.new_page(viewport={"width": 320, "height": 240})
        try:
            results = [
                early_input.measure_early_input(
                    page, uri, kind, 10_000,
                    lambda _page: {"candidates": [[-100, 80], [80, 60]]},
                    lambda _page, _aim, event, pointer: (
                        pointer["client"] == [88, 68] and event["sourceRow"] == 29
                    ),
                )
                for kind in ("hover", "click")
            ]
        finally:
            page.close()
    for result in results:
        assert result["status"] == "measured", result
        assert result["identity"] is True


@pytest.mark.parametrize("kind", ("hover", "click"))
def test_real_cdp_input_is_dispatched_before_fixture_grid_warms(
    chromium, tmp_path, kind
):
    with _served_fixture(tmp_path, _FIXTURE_HTML) as uri:
        page = chromium.new_page(viewport={"width": 320, "height": 240})
        try:
            result = early_input.measure_early_input(
                page,
                uri,
                kind,
                10_000,
                _aim,
                lambda _page, aim, event, _pointer: (
                    aim["fixture"] == "independent-source-row-7"
                    and event["pointIndex"] == 7
                    and event["customdata"] == ["fixture-row"]
                ),
            )
        finally:
            page.close()

    assert result["status"] == "measured", result
    assert result["identity"] is True
    assert result["ms"] >= result["timing"]["page_elapsed_ms"]
    assert result["timing"]["queue_ms"] >= 0
    assert result["timing"]["dispatch_at_ms"] < result["timing"]["warmed_at_ms"]
    assert result["timing"]["handler_started_at_ms"] < result["timing"]["warmed_at_ms"]
    assert result["event"] == {
        "layerId": "fixture-layer",
        "sourceRow": 29,
        "pointIndex": 7,
        "x": 3,
        "y": 5,
        "customdata": ["fixture-row"],
        "grid": True,
    }


def test_already_warm_navigation_fails_closed_without_sending_input(chromium, tmp_path):
    with _served_fixture(tmp_path, _ALREADY_WARM_HTML) as uri:
        page = chromium.new_page(viewport={"width": 320, "height": 240})
        try:
            result = early_input.measure_early_input(
                page, uri, "hover", 10_000, _aim, lambda *_args: True
            )
            trusted = page.evaluate("window.__fixture.trusted")
        finally:
            page.close()

    assert result["status"] == "failed"
    assert result["reason"] == "index was already built before dispatch"
    assert result["event"] is None
    assert trusted == []


@pytest.mark.parametrize("kind", ("hover", "click"))
def test_actual_ready_before_dispatch_event_is_preserved_separately(chromium, tmp_path, monkeypatch, kind):
    html = _FIXTURE_HTML.replace(
        'document.body.dataset.starplotRendered = "true";',
        'document.body.dataset.starplotRenderMs = String(performance.now());\n'
        'document.body.dataset.starplotRendered = "true";',
    ).replace(
        "gd._starplotGridPick.warmedAt = performance.now();",
        "gd._starplotGridPick.warmedAt ??= performance.now();",
    )
    real_dispatch = early_input._dispatch_cdp_mouse
    with _served_fixture(tmp_path, html) as uri:
        page = chromium.new_page(viewport={"width": 320, "height": 240})

        def dispatch_after_ready(cdp, kind, x, y):
            # Deterministic negative control: the fixture finishes warming
            # between arm and physical input, not the actual product route.
            page.evaluate("""() => {
              const pick = document.getElementById('starplot-chart')._starplotGridPick;
              pick.entries[0].grid = {ready: true};
              pick.warmedAt = performance.now();
            }""")
            real_dispatch(cdp, kind, x, y)

        monkeypatch.setattr(early_input, "_dispatch_cdp_mouse", dispatch_after_ready)
        try:
            result = early_input.measure_early_input(
                page, uri, kind, 10_000, _aim,
                lambda _page, _aim, event, _pointer: event["sourceRow"] == 29,
            )
        finally:
            page.close()
    assert result["status"] == "failed"
    assert result["identity"] is result["event"] is result["ms"] is None
    diagnostic = result["ready_before_handler_evidence"]
    assert diagnostic["classification"] == "ready-before-dispatch"
    assert diagnostic["identity"] is True
    assert diagnostic["event"]["sourceRow"] == 29
    assert result["timing"]["input_trusted"] is True


def test_null_warmed_at_is_unmeasured_not_a_zero_timestamp(chromium, tmp_path):
    with _served_fixture(tmp_path, _NEVER_WARM_HTML) as uri:
        page = chromium.new_page(viewport={"width": 320, "height": 240})
        try:
            result = early_input.measure_early_input(
                page, uri, "hover", 2_000, _aim, lambda *_args: True
            )
        finally:
            page.close()

    assert result["status"] == "failed"
    assert result["reason"].startswith("early input evidence unavailable: TimeoutError")
    assert result["timing"]["input_trusted"] is True
    assert result["timing"]["warmed_at_ms"] is None


def test_identity_oracle_must_return_a_strict_boolean(chromium, tmp_path):
    with _served_fixture(tmp_path, _FIXTURE_HTML) as uri:
        page = chromium.new_page(viewport={"width": 320, "height": 240})
        try:
            result = early_input.measure_early_input(
                page, uri, "hover", 10_000, _aim, lambda *_args: 1
            )
        finally:
            page.close()

    assert result["status"] == "measured", result
    assert result["identity"] is None


def test_event_latency_excludes_later_idle_grid_warm(chromium, tmp_path):
    delayed_warm = _FIXTURE_HTML.replace("      }, 0);", "      }, 800);")
    with _served_fixture(tmp_path, delayed_warm) as uri:
        page = chromium.new_page(viewport={"width": 320, "height": 240})
        try:
            result = early_input.measure_early_input(
                page, uri, "hover", 10_000, _aim, lambda *_args: True
            )
        finally:
            page.close()

    assert result["status"] == "measured", result
    timing = result["timing"]
    warm_delay = timing["warmed_at_ms"] - timing["dispatch_at_ms"]
    assert warm_delay >= 800
    assert result["ms"] < warm_delay - 400
    assert timing["driver_elapsed_ms"] == result["ms"]
