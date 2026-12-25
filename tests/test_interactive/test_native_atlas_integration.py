"""Real Chromium checks of atlas clipping, paint order and retained identities."""

import io

import numpy as np
import pytest

pytest.importorskip("playwright.sync_api")

from PIL import Image

from starplot.interactive.canvas import DeferredMarkerBatch
from starplot.interactive.native_walker import compile_composition
from starplot.interactive.web_export import export_scene_html
from starplot.svg import elements as e
from starplot.svg.layout import Composition, RegionPlacement
from tests.test_interactive.test_native_selection import _drag
from tests.test_interactive.test_paint_order_parity import (
    _client_point,
    _close,
    _open_rendered,
)
from tests.test_interactive.test_paint_order_parity import (
    browser as browser,  # noqa: PLC0414
)


def _atlas_scene():
    # Filler rows induce the real atlas path without crowding the probes or
    # exceeding the pre-existing vector fallback's chunk limit.
    xx, yy = np.meshgrid(np.linspace(36, 284, 500), np.linspace(150, 205, 200))
    x = np.r_[xx.ravel(), 32, 75, 127, 149]
    y = np.r_[yy.ravel(), 55, 83, 95, 115]
    count = len(x)
    stars = DeferredMarkerBatch(
        x,
        y,
        np.r_[np.full(100_000, 0.45), 16, 12, 12, 12],
        np.full(count, "red", dtype="U3"),
        np.ones(count),
        "circle",
        gid="stars",
        attrs={"stroke": "white", "stroke-width": 0.36},
        metadata=[{"object_id": "filler"}] * 100_000
        + [{"object_id": name} for name in ("edge", "visible", "covered", "other")],
        dense=True,
    )
    clip = e.ClipPath(
        id="window", children=[e.Rectangle(x=30, y=30, width=260, height=180)]
    )
    svg = e.SVG(
        width=320,
        height=240,
        children=[
            e.Defs(children=[clip]),
            e.Rectangle(x=0, y=0, width=320, height=240, attrs={"fill": "white"}),
            e.Group(
                attrs={"clip-path": "url(#window)"},
                children=[
                    stars,
                    e.Rectangle(
                        x=112, y=80, width=30, height=30, attrs={"fill": "blue"}
                    ),
                ],
            ),
        ],
    )
    return svg, compile_composition(
        Composition(svg, {"axes": RegionPlacement(30, 30, 260, 180)})
    )


def test_atlas_clip_occlusion_and_real_source_gestures(browser, tmp_path):
    svg, scene = _atlas_scene()
    reference = tmp_path / "source.svg"
    reference.write_text(svg.render())
    html = tmp_path / "atlas.html"
    export_scene_html(scene, html, data_mode="inline", library_mode="inline")
    page = browser.new_page(viewport={"width": 500, "height": 400})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        probes = [(26, 55), (34, 55), (75, 83), (127, 95), (149, 115)]
        _open_rendered(page, reference)
        native = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
        expected = [native.getpixel(p) for p in probes]
        assert expected == [
            (255, 255, 255),
            (255, 0, 0),
            (255, 0, 0),
            (0, 0, 255),
            (255, 0, 0),
        ]
        _open_rendered(page, html)
        assert page.locator(".starplot-native-leaf foreignObject canvas").count() == 1

        def point(x, y):
            p = _client_point(page, x, 240 - y)
            return p["x"], p["y"]

        def check_pixels():
            image = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
            actual = [image.getpixel(tuple(map(int, point(x, y)))) for x, y in probes]
            assert all(_close(a, b) for a, b in zip(actual, expected)), (
                actual,
                expected,
            )

        check_pixels()
        page.evaluate("""() => {
          const gd = window.chart = document.getElementById('starplot-chart');
          window.received = []; window.selected = [];
          for(const kind of ['hover','click']) gd.on('plotly_'+kind, event => {
            for(const p of event.points) received.push([kind, p.customdata[0],
              p.data.meta.starplot_source_rows[p.pointIndex]]);
          });
          gd.on('plotly_selected', event => selected.push({trusted:event.event.isTrusted,
            shape:event.range?'box':'lasso',rows:event.points.map(p=>[p.starplotSourceRow,p.customdata[0]])}));
        }""")

        def check_click(x, y, name, row):
            page.mouse.move(1, 1)
            page.wait_for_timeout(320)
            page.evaluate("received.length = 0")
            p = point(x, y)
            page.mouse.move(*p)
            page.wait_for_timeout(150)
            page.mouse.click(*p)
            page.wait_for_timeout(320)
            events = page.evaluate("received")
            assert {tuple(v) for v in events} == (
                {("hover", name, row), ("click", name, row)} if name else set()
            ), events

        check_click(34, 55, "edge", 100_000)
        check_click(26, 55, None, None)
        check_click(75, 83, "visible", 100_001)
        check_click(127, 95, None, None)
        _drag(page, [point(65, 73), point(159, 125)], "Shift")
        assert page.evaluate("selected") == [
            {
                "trusted": True,
                "shape": "box",
                "rows": [[100_001, "visible"], [100_003, "other"]],
            }
        ]
        page.keyboard.press("Escape")

        # Pan with a physical drag. The clip must move with the painted leaf.
        p = point(180, 60)
        _drag(page, [p, (p[0] + 25, p[1] + 12)], None)
        page.wait_for_function("chart._fullLayout.xaxis.range[0] < 10")
        check_pixels()
        check_click(149, 115, "other", 100_003)
        check_click(127, 95, None, None)
        _drag(
            page,
            [point(65, 73), point(90, 73), point(90, 93), point(65, 93), point(65, 73)],
            "Alt",
        )
        assert page.evaluate("selected[1]") == {
            "trusted": True,
            "shape": "lasso",
            "rows": [[100_001, "visible"]],
        }
        assert not errors

        # CSS-scaled embeddings cannot reuse the original device-pixel
        # atlas radii. Trigger a sync in both directions and check no stale
        # foreignObject/vector paths remain.
        page.evaluate("""async () => {
           chart.style.transformOrigin='0 0'; chart.style.transform='scale(1.1)';
           await Plotly.relayout(chart,{width:330,height:245});
        }""")
        assert page.locator(".starplot-native-leaf foreignObject canvas").count() == 0
        assert page.evaluate(
            "chart._starplotNativeState.leaves.some(i=>i.plan?.length>0)"
        )
        page.evaluate("""async () => {
           chart.style.transform=''; await Plotly.relayout(chart,{width:320,height:240});
        }""")
        assert page.locator(".starplot-native-leaf foreignObject canvas").count() == 1
        assert page.evaluate(
            "chart._starplotNativeState.leaves.filter(i=>i.atlasPaint).every(i=>!i.plan)"
        )
        assert not errors
    finally:
        page.close()
