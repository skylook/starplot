"""Real-browser proof that >=100k interactive rows keep hover/click identity.

The product path runs end to end: ``canvas.markers`` -> ``compile_scene`` ->
external Arrow export -> loopback ``starplot serve`` stack -> headless
Chromium.  A synthetic marker field with one tagged target row is driven with
real pointer events; hover and click identity are asserted before and after
zoom and pan, plus region silence outside the data-bound clip.

Skipped entirely when playwright or a usable browser is missing - the grid
machinery itself is covered by the Node unit tests either way.
"""

import shutil
import threading
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("playwright.sync_api", reason="playwright not installed")

ROWS = 120_001
BACKSIDE_ROWS = 8
TARGET = {"name": "target-star", "object_id": "hd-0"}


def _system_chrome() -> str | None:
    for candidate in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _launch(playwright):
    try:
        return playwright.chromium.launch(headless=True)
    except Exception:
        executable = _system_chrome()
        if executable is None:
            raise
        return playwright.chromium.launch(executable_path=executable, headless=True)


@pytest.fixture(scope="module")
def served_scene(tmp_path_factory):
    """Build, export, and serve a >=100k-row interactive marker scene once."""
    from starplot import Orthographic
    from starplot.cli import create_server
    from starplot.interactive import InteractiveMapPlot
    from starplot.interactive.web_export import (
        DataMode,
        LibraryMode,
        export_scene_html,
    )
    from starplot.styles.elements import MarkerStyle

    # The figure must fit inside the test viewport or real pointer events
    # cannot reach every pick position (Plotly sizes the plot to the figure,
    # not the container).
    plot = InteractiveMapPlot(
        projection=Orthographic(),
        ra_min=0,
        ra_max=360,
        dec_min=-90,
        dec_max=90,
        resolution=512,
    )
    rng = np.random.default_rng(7)
    # Row 0 sits at the projection's visible center (ra 180, dec 0 for this
    # sky window). Supply >100k *finite projected* rows, not >100k source
    # rows with half on the hidden hemisphere. Keep a small explicit backside
    # control: those rows remain in Arrow but cannot be painted or picked.
    xs = np.concatenate(
        ([180.0], rng.uniform(100.0, 260.0, ROWS - 1), np.zeros(BACKSIDE_ROWS))
    )
    ys = np.concatenate(
        ([0.0], rng.uniform(-89.0, 89.0, ROWS - 1), np.zeros(BACKSIDE_ROWS))
    )
    metadata = [TARGET] + [
        {"name": f"star-{i}", "object_id": f"hd-{i}"}
        for i in range(1, ROWS + BACKSIDE_ROWS)
    ]
    plot.canvas.markers(
        xs,
        ys,
        MarkerStyle(symbol="circle", stroke=None),
        gid="stars",
        sizes=np.full(len(xs), 3.0),
        colors=np.full(len(xs), "#ffffff"),
        opacity_values=np.ones(len(xs)),
        metadata=metadata,
    )
    scene = plot.compile_scene()
    stars = next(layer for layer in scene.layers if layer.group_id == "stars")
    finite = np.ones(len(xs), dtype=bool)
    for axis in ("x", "y"):
        values = stars.data.columns[axis]
        if axis in stars.coordinate_encoding:
            values = stars.coordinate_encoding[axis].decode(values)
        finite &= np.isfinite(values)
    expected_rows = np.flatnonzero(finite).tolist()
    assert expected_rows == list(range(ROWS))
    root = tmp_path_factory.mktemp("grid-pick-scene")
    exported = export_scene_html(
        scene,
        root / "scene.html",
        data_mode=DataMode.EXTERNAL,
        library_mode=LibraryMode.DIRECTORY,
    )
    server = create_server(Path(root), host="127.0.0.1", port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    host, port = server.server_address[:2]
    yield {
        "url": f"http://{host}:{port}/scene.html",
        "expected_rows": expected_rows,
        "arrow_payload_bytes": sum(
            len(payload) for payload in exported.layer_bytes.values()
        ),
        "html_bytes": exported.html_path.stat().st_size,
        "bundle_bytes": sum(
            p.stat().st_size for p in Path(root).rglob("*") if p.is_file()
        ),
    }
    server.shutdown()
    server.server_close()
    worker.join(timeout=5)


def _install(page):
    """Hook the standard event surface and return pick-trace facts."""
    return page.evaluate(
        """() => {
          const gd = document.getElementById("starplot-chart");
          const pick = gd.data.find((t) => t.meta && t.meta.starplot_source_rows);
          window.__events = { hover: [], click: [], unhover: 0 };
          const record = (name) => (event) => {
            const point = event.points && event.points[0];
            window.__events[name].push(point ? {
              index: point.pointIndex,
              curve: point.curveNumber,
              custom: point.customdata,
              text: point.text,
              clientX: event.event ? event.event.clientX : null,
              clientY: event.event ? event.event.clientY : null,
              layer: point.data && point.data.meta && point.data.meta.starplot_layer_id,
            } : { empty: true });
          };
          gd.on("plotly_hover", record("hover"));
          gd.on("plotly_click", record("click"));
          gd.on("plotly_unhover", () => { window.__events.unhover += 1; });
          return {
            bounded: pick.customdata === undefined
              && pick.text === undefined
              && pick.hoverinfo === "skip",
            pickRows: pick.meta.starplot_source_rows.length,
            sourceRows: Array.from(pick.meta.starplot_source_rows),
            gridEntries: gd._starplotGridPick
              ? gd._starplotGridPick.entries.length : 0,
          };
        }"""
    )


# Read the last recorded event of a kind back against the source columns:
# the fabricated point's customdata must resolve through starplot_source_rows
# to the same strings the Arrow columns carry, and (when the DOM event's own
# coordinates are known) the picked row must sit inside its pick bound.
_VERIFY_JS = """(kind) => {
  const gd = document.getElementById("starplot-chart");
  const st = gd._starplotGridPick;
  const list = window.__events[kind];
  const event = list[list.length - 1];
  if (!event || event.index === undefined) return { event, row: null };
  const entry = st.entries.find((item) =>
    item.trace && item.trace.meta
    && item.trace.meta.starplot_layer_id === event.layer);
  const row = entry.rows[event.index];
  const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
  const rect = gd.getBoundingClientRect();
  const gx = xa.l2p(entry.x[event.index]);
  const gy = ya.l2p(entry.y[event.index]);
  const bound = (entry.size[event.index] + entry.lineWidth) / 2 + 1;
  return {
    event, row,
    names: [String(entry.fieldColumns[0][row]), String(entry.fieldColumns[1][row])],
    withinBound: event.clientX === null ? null
      : Math.hypot(
          gx - (event.clientX - rect.left - xa._offset),
          gy - (event.clientY - rect.top - ya._offset)) <= bound,
  };
}"""


def _row_screen(page, pick_index: int):
    """The live subplot px position of a pick row -> client coordinates."""
    return page.evaluate(
        """(idx) => {
          const gd = document.getElementById("starplot-chart");
          const pick = gd.data.find((t) => t.meta && t.meta.starplot_source_rows);
          const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
          const rect = gd.getBoundingClientRect();
          return {
            x: rect.left + xa._offset + xa.l2p(pick.x[idx]),
            y: rect.top + ya._offset + ya.l2p(pick.y[idx]),
            row: pick.meta.starplot_source_rows[idx],
          };
        }""",
        pick_index,
    )


def _corner_screen(page):
    """A position inside the axes box but outside the circular native clip."""
    return page.evaluate(
        """() => {
          const gd = document.getElementById("starplot-chart");
          const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
          const rect = gd.getBoundingClientRect();
          return { x: rect.left + xa._offset + 3, y: rect.top + ya._offset + 3 };
        }"""
    )


def _hover_count(page) -> int:
    return page.evaluate("() => window.__events.hover.length")


def test_grid_pick_identity_survives_zoom_and_pan(served_scene):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = _launch(playwright)
        browser_version = browser.version
        try:
            page = browser.new_page(viewport={"width": 900, "height": 700})
            page.goto(served_scene["url"], wait_until="load", timeout=120_000)
            page.wait_for_function(
                "() => document.body.dataset.starplotRendered === 'true'"
                " || document.body.dataset.starplotError !== undefined",
                timeout=120_000,
            )
            render_error = page.evaluate("() => document.body.dataset.starplotError")
            assert render_error is None, (
                f"scene render failed in browser: {render_error}"
            )
            facts = _install(page)
            assert facts["bounded"], (
                "past the hover cap the pick trace must stay bounded: "
                "no per-row customdata/text arrays"
            )
            assert facts["pickRows"] >= 100_000
            assert facts["sourceRows"] == served_scene["expected_rows"], (
                "every finite projected row must survive picking, with its "
                "original source identity; only backside controls are excluded"
            )
            assert facts["gridEntries"] >= 1

            def move_and_expect(idx: int, phase: str, expected_row=None):
                point = _row_screen(page, idx)
                hovers_before = _hover_count(page)
                page.mouse.move(point["x"], point["y"])
                page.wait_for_function(
                    f"() => window.__events.hover.length > {hovers_before}",
                    timeout=10_000,
                )
                hover = page.evaluate(_VERIFY_JS, "hover")
                assert hover["event"]["custom"] == hover["names"], (
                    f"{phase}: hover customdata {hover['event']['custom']} "
                    f"does not match source row {hover['row']} "
                    f"columns {hover['names']}"
                )
                if expected_row is not None:
                    assert hover["row"] == expected_row, (
                        f"{phase}: hover resolved source row {hover['row']}, "
                        f"expected {expected_row}"
                    )
                assert hover["withinBound"] is True, (
                    f"{phase}: hovered row outside its own pick bound"
                )

                clicks_before = page.evaluate("() => window.__events.click.length")
                page.mouse.click(point["x"], point["y"])
                page.wait_for_function(
                    f"() => window.__events.click.length > {clicks_before}",
                    timeout=10_000,
                )
                click = page.evaluate(_VERIFY_JS, "click")
                assert click["event"]["custom"] == click["names"], (
                    f"{phase}: click customdata {click['event']['custom']} "
                    f"does not match source row {click['row']} "
                    f"columns {click['names']}"
                )
                # The DOM click event's coordinates are floored a sub-pixel
                # from the pointermove, so at 100k+ density the click can
                # legitimately pick a different near row than the hover did;
                # the contract is that whichever row it reports carries that
                # row's true identity and sits under the pointer.
                assert click["withinBound"] is True, (
                    f"{phase}: clicked row {click['row']} outside its pick bound"
                )
                return hover, click

            # Baseline: hover resolves the target row (the pointer lands on
            # its exact center, so it is the unambiguous nearest pick); the
            # click must carry whichever row it reports, correctly identified.
            move_and_expect(0, "initial", expected_row=0)

            # Region silence: inside the axes box but outside the circular
            # orthographic clip -> no hover identity at all.
            corner = _corner_screen(page)
            hovers_before = _hover_count(page)
            page.mouse.move(corner["x"], corner["y"])
            page.wait_for_timeout(400)
            assert _hover_count(page) == hovers_before

            # Zoom 8x into the target's neighborhood, then verify identity at
            # its new screen position through the changed transforms.
            page.evaluate(
                """() => {
                  const gd = document.getElementById("starplot-chart");
                  const pick = gd.data.find((t) => t.meta && t.meta.starplot_source_rows);
                  const cx = pick.x[0], cy = pick.y[0];
                  const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                  const dx = (xa.range[1] - xa.range[0]) / 16;
                  const dy = (ya.range[1] - ya.range[0]) / 16;
                  return Plotly.relayout(gd, {
                    "xaxis.range": [cx - dx, cx + dx],
                    "yaxis.range": [cy - dy, cy + dy],
                  });
                }"""
            )
            page.wait_for_function(
                "() => new Promise((resolve) => setTimeout(resolve, 120))",
                timeout=10_000,
            )
            move_and_expect(0, "after zoom", expected_row=0)

            # Pan so the viewport shifts; identity still follows the row.
            page.evaluate(
                """() => {
                  const gd = document.getElementById("starplot-chart");
                  const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                  const dx = (xa.range[1] - xa.range[0]) / 4;
                  const dy = (ya.range[1] - ya.range[0]) / 4;
                  return Plotly.relayout(gd, {
                    "xaxis.range": [xa.range[0] + dx, xa.range[1] + dx],
                    "yaxis.range": [ya.range[0] - dy, ya.range[1] - dy],
                  });
                }"""
            )
            page.wait_for_function(
                "() => new Promise((resolve) => setTimeout(resolve, 120))",
                timeout=10_000,
            )
            # After the pan the target moved off-screen; pick a pick-row whose
            # current position is near the axes center instead.
            center = page.evaluate(
                """() => {
                  const gd = document.getElementById("starplot-chart");
                  const pick = gd.data.find((t) => t.meta && t.meta.starplot_source_rows);
                  const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                  const cx = (xa.range[0] + xa.range[1]) / 2;
                  const cy = (ya.range[0] + ya.range[1]) / 2;
                  let best = 0, dist = Infinity;
                  const n = Math.min(pick.x.length, 40000);
                  for (let i = 0; i < n; i += 1) {
                    const d = (pick.x[i] - cx) ** 2 + (pick.y[i] - cy) ** 2;
                    if (d < dist) { dist = d; best = i; }
                  }
                  return { idx: best, row: pick.meta.starplot_source_rows[best] };
                }"""
            )
            move_and_expect(center["idx"], "after pan", expected_row=center["row"])

            js_heap = page.evaluate(
                "() => (performance.memory ? performance.memory.usedJSHeapSize : null)"
            )
            print(
                f"\ngrid-pick browser evidence: chromium={browser_version}, "
                f"rows={facts['pickRows']}, "
                f"arrow={served_scene['arrow_payload_bytes']} B, "
                f"html={served_scene['html_bytes']} B, "
                f"bundle={served_scene['bundle_bytes']} B, "
                f"js_heap={js_heap} B"
            )
        finally:
            browser.close()
