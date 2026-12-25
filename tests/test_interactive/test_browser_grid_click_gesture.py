"""Real-browser regression for physical grid-click gesture correlation."""

import json
import logging
import shutil
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("playwright.sync_api", reason="playwright not installed")


def _chrome_path() -> str | None:
    for candidate in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def test_grid_click_correlates_real_gestures_and_current_trace_anchors(tmp_path):
    from playwright.sync_api import sync_playwright

    from starplot.interactive.canvas import RecordingCanvas
    from starplot.interactive.web_export import export_scene_html
    from starplot.projections import CoordinateReferenceSystem, PlateCarree
    from starplot.styles import MarkerStyle, PlotStyle

    canvas = RecordingCanvas(
        resolution=600,
        projection=PlateCarree(),
        bounds=[10, -40, 80, 40],
        style=PlotStyle(),
        crs=CoordinateReferenceSystem.WNU,
        logger=logging.getLogger("grid-click-gesture-test"),
    )
    canvas.layout.axes.elements = []
    canvas.markers(
        np.asarray([35.0, 55.0]), np.asarray([0.0, 10.0]),
        MarkerStyle(size=12, fill="#c43b3b", stroke="#222222"),
        gid="gesture-stars", sizes=[12.0, 12.0], colors=["#c43b3b"] * 2,
        metadata=[
            {"object_id": "GESTURE-0", "name": "First marker"},
            {"object_id": "GESTURE-1", "name": "Second marker"},
        ],
    )
    html = export_scene_html(
        canvas.compile_scene(), tmp_path / "grid-click.html",
        data_mode="inline", library_mode="inline",
    ).html_path

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except Exception:
            executable = _chrome_path()
            if executable is None:
                raise
            browser = playwright.chromium.launch(
                executable_path=executable, headless=True,
            )
        try:
            page = browser.new_page(viewport={"width": 1100, "height": 850})
            page.goto(html.as_uri(), wait_until="load", timeout=120_000)
            page.wait_for_function(
                "document.body.dataset.starplotRendered === 'true' "
                "|| document.body.dataset.starplotError !== undefined",
                timeout=30_000,
            )
            assert page.locator("body").get_attribute("data-starplot-error") is None
            page.evaluate(INSTALL_PICKER)

            def click_row(index):
                point = page.evaluate("idx => window.__gridClick.screen(idx)", index)
                before = page.evaluate("window.__gridClick.domClicks")
                page.mouse.click(point["x"], point["y"])
                page.wait_for_function(
                    "before => window.__gridClick.domClicks > before", arg=before,
                )
                # Plotly's native mousedown click and the browser's later DOM
                # click are separate parts of one completed physical gesture.
                page.wait_for_timeout(100)
                return page.evaluate("() => structuredClone(window.__gridClick.events)")

            ordinary = click_row(0)
            assert len(ordinary) == 1
            assert ordinary[0]["points"][0]["objectId"] == "GESTURE-0"
            assert ordinary[0]["points"][0]["dataIsRendered"]
            assert ordinary[0]["points"][0]["fullDataIsRendered"]

            page.evaluate("window.__gridClick.events = []")
            page.evaluate("window.__gridClick.install()")
            page.evaluate(
                "async () => Plotly.restyle(window.__gridClick.gd, "
                "{hoverinfo:'skip'}, [window.__gridClick.curve])"
            )
            hybrid = click_row(0)
            raw = page.evaluate("() => structuredClone({events:window.__gridClick.events, "
                "dom:window.__gridClick.dom, sources:window.__gridClick.sources})")
            if len(hybrid) > 1:
                Path("/tmp/starplot-grid-click-gesture-red.json").write_text(
                    json.dumps(raw, indent=2) + "\n",
                )
            assert len(hybrid) == 1, hybrid
            assert hybrid[0]["points"][0]["objectId"] == "GESTURE-0"
            assert hybrid[0]["points"][0]["dataIsRendered"]
            assert hybrid[0]["points"][0]["fullDataIsRendered"]

            page.evaluate("window.__gridClick.events = []")
            different_row = click_row(1)
            assert len(different_row) == 1, different_row
            assert different_row[0]["points"][0]["objectId"] == "GESTURE-1"
            assert different_row[0]["points"][0]["dataIsRendered"]
            assert different_row[0]["points"][0]["fullDataIsRendered"]

            page.evaluate("window.__gridClick.events = []")
            repeated = click_row(0)
            assert len(repeated) == 1, repeated
            assert repeated[0]["points"][0]["objectId"] == "GESTURE-0"
            assert repeated[0]["points"][0]["dataIsRendered"]
            assert repeated[0]["points"][0]["fullDataIsRendered"]

            # A clip veto must not let an off-clip grid point be restored.
            page.evaluate("window.__gridClick.installOutsideClip()")
            page.evaluate("window.__gridClick.events = []")
            outside = click_row(0)
            assert not any(event["grid"] for event in outside), outside
            page.screenshot(path="/tmp/starplot-grid-click-gesture-green.png", full_page=True)
        finally:
            browser.close()


INSTALL_PICKER = r"""async () => {
  const gd = document.querySelector('#starplot-chart');
  const data = Uint8Array.from(atob(document.getElementById('starplot-manifest').textContent),
    value => value.charCodeAt(0));
  const manifestJson = new TextDecoder('utf-8', {fatal:true}).decode(data);
  const manifest = JSON.parse(manifestJson), layers = {};
  for (const [index, layer] of manifest.layers.entries()) {
    layers[layer.id] = document.getElementById(`starplot-layer-${index}`).textContent;
  }
  const source = new StarplotScene.InlineSceneSource({manifest, manifestJson, layers});
  const loaded = await source.loadManifest();
  const traceIndex = gd.data.findIndex(trace => trace.meta?.starplot_layer_id);
  const makeEntry = (trace, index) => {
    const layer = loaded.layers.find(item => item.id === trace.meta.starplot_layer_id);
    const entryPromise = (async () => {
      const table = await StarplotScene.collectLayerTable(source, layer);
      const columns = layer.hover_fields.map(name => {
        const vector = table.getChild(name);
        return new Proxy(vector, {get(target, prop) {
          if (typeof prop === 'string' && prop !== '' && String(Number(prop)) === prop) {
            return target.get(Number(prop));
          }
          const value = target[prop];
          return typeof value === 'function' ? value.bind(target) : value;
        }});
      });
      return {layerId: trace.meta.starplot_layer_id, trace,
        x: Float64Array.from(trace.x), y: Float64Array.from(trace.y),
        size: Float64Array.from(trace.marker.size), rows: null,
        names: layer.hover_fields, fieldColumns: columns,
        symbol: trace.marker.symbol || 'circle', lineWidth: Number(trace.marker.line.width) || 0,
        squareCapPick: false, grid: null, maxRadiusPx: 0, curveNumber: index};
    })();
    return entryPromise;
  };
  const installWith = async (geometry) => {
    const index = gd.data.findIndex(trace => trace.meta?.starplot_layer_id);
    const entry = await makeEntry(gd.data[index], index);
    StarplotScene._installGridPick(gd, [entry], geometry || (() => {
      const full = gd._fullLayout; return {xaxis:full.xaxis, yaxis:full.yaxis, clipPoints:null};
    }));
    window.__gridClick.curve = index;
    window.__gridClick.entry = entry;
  };
  window.__gridClick = {
    gd, curve: traceIndex, events: [], dom: [], sources: [], domClicks: 0,
    objectIdIndex: loaded.layers.find(item =>
      item.id === gd.data[traceIndex].meta.starplot_layer_id).hover_fields.indexOf('object_id'),
    screen(index) {
      const trace = gd.data[this.curve], full = gd._fullLayout;
      const rect = gd.getBoundingClientRect();
      return {x:rect.left + full.xaxis._offset + full.xaxis.l2p(trace.x[index]),
        y:rect.top + full.yaxis._offset + full.yaxis.l2p(trace.y[index])};
    },
    async install() { await installWith(); },
    async installOutsideClip() {
      await installWith(() => {
        const full = gd._fullLayout;
        return {xaxis:full.xaxis, yaxis:full.yaxis,
          clipPoints:[[0,0],[5,0],[5,5],[0,5]]};
      });
    },
  };
  document.addEventListener('mousedown', event => {
    window.__gridClick.lastMousedown = event;
    window.__gridClick.dom.push({type:event.type, button:event.button,
      clientX:event.clientX, clientY:event.clientY});
  }, true);
  document.addEventListener('click', event => {
    window.__gridClick.domClicks += 1;
    window.__gridClick.dom.push({type:event.type, button:event.button, detail:event.detail,
      clientX:event.clientX, clientY:event.clientY,
      sameAsMousedown:event === window.__gridClick.lastMousedown});
  }, true);
  gd.on('plotly_click', event => {
    window.__gridClick.sources.push({eventType:event.event?.type || null,
      sameAsMousedown:event.event === window.__gridClick.lastMousedown});
    window.__gridClick.events.push({grid:!!event._starplotGrid,
      eventType:event.event?.type || null,
      points:(event.points || []).map(point => ({curve:point.curveNumber,
        index:point.pointIndex, customdata:point.customdata,
        objectId:point.customdata?.[window.__gridClick.objectIdIndex],
        dataIsRendered:point.data === gd.data[point.curveNumber],
        fullDataIsRendered:point.fullData === gd._fullData[point.curveNumber]}))});
  });
}"""
