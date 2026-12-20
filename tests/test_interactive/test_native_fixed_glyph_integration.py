"""Custom marker symbols are fixed-size glyphs, not sky-space polygons."""

import numpy as np
import pytest

pytest.importorskip("playwright.sync_api")

from starplot.interactive.web_export import export_scene_html
from starplot.styles import MarkerStyle, PolygonStyle
from tests.test_interactive.test_paint_order_parity import (
    _client_point,
    _open_rendered,
    _recording_canvas,
)
from tests.test_interactive.test_paint_order_parity import (
    browser as browser,  # noqa: PLC0414
)


@pytest.mark.parametrize("dpr", [1, 2])
def test_custom_marker_glyphs_keep_size_while_sky_polygon_scales(
    browser, tmp_path, dpr
):
    canvas = _recording_canvas()
    canvas.marker(
        32,
        12,
        MarkerStyle(symbol="plus", size=14, fill="#ff0000", stroke=None),
        metadata={"object_id": "plus"},
    )
    canvas.markers(
        np.array([53, 66]),
        np.array([12, 12]),
        MarkerStyle(symbol="satellite", size=15, stroke=None),
        colors=["#008000", "#ff00ff"],
        metadata=[{"object_id": "sat-1"}, {"object_id": "sat-2"}],
    )
    canvas.polygon(
        [(40, -19), (52, -19), (52, -9), (40, -9), (40, -19)],
        PolygonStyle(fill="#0000ff", stroke=None),
    )
    reference = tmp_path / "native.svg"
    candidate = tmp_path / "native.html"
    canvas.export(reference)
    scene = canvas.compile_scene()
    export_scene_html(scene, candidate, data_mode="inline", library_mode="inline")

    # Union all of a marker's primitive boxes, so a compound symbol's child
    # centers must stay in the same relative positions as its native source.
    def box(page, color, native):
        shapes = ("polygon", "polyline", "rect", "path", "circle", "ellipse", "line")
        selector = ",".join(
            f"{'svg' if native else '.starplot-native-leaf'} {tag}" for tag in shapes
        )
        rgb = (
            f"rgb({int(color[1:3], 16)}, {int(color[3:5], 16)}, {int(color[5:7], 16)})"
        )
        return page.locator(selector).evaluate_all(
            """(nodes,color) => {
          const r = nodes.filter(n=>getComputedStyle(n).fill===color).map(n=>n.getBoundingClientRect()).filter(b=>b.width>0&&b.height>0);
          if(!r.length) return null;
          const l=Math.min(...r.map(b=>b.left)), t=Math.min(...r.map(b=>b.top));
          const x=Math.max(...r.map(b=>b.right)), y=Math.max(...r.map(b=>b.bottom));
          return [l,t,x-l,y-t];
        }""",
            rgb,
        )

    colors = ("#ff0000", "#008000", "#ff00ff", "#0000ff")
    page = browser.new_page(
        viewport={"width": 420, "height": 340}, device_scale_factor=dpr
    )
    try:
        _open_rendered(page, reference)
        original = {color: box(page, color, True) for color in colors}
        assert all(original.values()), original
        _open_rendered(page, candidate)
        page.evaluate("""() => {
          const gd = document.getElementById('starplot-chart');window.glyphEvents=[];
          gd.on('plotly_click', e=>{ for(const point of e.points) glyphEvents.push(point.customdata[0]); });
        }""")
        for state in ("initial", "zoom-out", "resize", "pan"):
            if state == "zoom-out":
                page.evaluate("""async () => {
                  const gd=document.getElementById('starplot-chart');
                  const expand=range=>{const c=(range[0]+range[1])/2;return [c-(range[1]-range[0]),c+(range[1]-range[0])];};
                  await Plotly.relayout(gd,{'xaxis.range':expand(gd.layout.xaxis.range),'yaxis.range':expand(gd.layout.yaxis.range)});
                }""")
            elif state == "resize":
                page.evaluate(
                    "Plotly.relayout('starplot-chart',{width:160,height:130})"
                )
            elif state == "pan":
                page.evaluate("""async () => {
                  const gd=document.getElementById('starplot-chart');
                  await Plotly.relayout(gd,{'xaxis.range':gd.layout.xaxis.range.map(v=>v+5),'yaxis.range':gd.layout.yaxis.range.map(v=>v-3)});
                }""")
            for color in colors[:3]:
                actual = box(page, color, False)
                assert actual is not None, (state, color)
                assert actual[2:] == pytest.approx(original[color][2:], abs=0.75), (
                    state,
                    color,
                    actual,
                    original[color],
                )
            body = box(page, colors[-1], False)
            assert body is not None
            if state == "initial":
                assert body[2:] == pytest.approx(original[colors[-1]][2:], abs=0.75)
            elif state == "zoom-out":
                assert body[2:] == pytest.approx(
                    [x / 2 for x in original[colors[-1]][2:]], abs=0.75
                )

            # Real click still resolves the documented source identity at
            # the visible plus's world anchor after navigation.
            marker = box(page, colors[0], False)
            center = page.evaluate("""() => {
                const gd=document.getElementById('starplot-chart'), item=gd._starplotNativeState.leaves.find(i=>i.leaf.fixedAnchor&&i.pathElement&&getComputedStyle(i.pathElement).fill==='rgb(255, 0, 0)');
                return item?.leaf.fixedAnchor;
            }""")
            assert center is not None
            target = _client_point(page, *center)
            assert [target["x"], target["y"]] == pytest.approx(
                [marker[0] + marker[2] / 2, marker[1] + marker[3] / 2], abs=0.75
            )
            page.mouse.move(1, 1)
            page.wait_for_timeout(320)
            page.evaluate("glyphEvents.length=0")
            page.mouse.click(target["x"], target["y"])
            page.wait_for_timeout(100)
            assert page.evaluate("glyphEvents") == ["plus"], state
    finally:
        page.close()
