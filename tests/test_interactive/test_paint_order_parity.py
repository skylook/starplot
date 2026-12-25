"""Real-browser paint-semantics parity: draw order, alpha, stroke, gradients.

Each case draws through the public ``Canvas.markers`` API on a
``RecordingCanvas``, exports BOTH the native SVG and the product HTML, renders
both in real Chromium, and asserts on actual pixels sampled at computed
geometry - never on DOM presence alone.  The cases below are the review
counterexamples migrated into stable regressions:

* 1001 same-centre opaque circles ``red/blue*500 + red``: the native last
  paint is red; the dense-bucket HTML renderer used to repaint whole style
  buckets and showed blue.
* Two circles sharing one linear ``GradientStyle``: native gives each glyph
  its own objectBoundingBox gradient; the dense compound path shared one
  bounding box across the batch.
* Same-bucket translucent overlap: ``opacity=.5`` overlapping discs must
  composite twice, not paint a single union.
* Stroked same-style overlap: a later circle's fill must cover the earlier
  circle's stroke (fill/stroke pass order differs between compound paths and
  separate elements).

Skipped when playwright or a usable browser is missing; the pure-geometry
plan behind the fix is also covered by Python/Node unit tests.
"""

import io
import shutil
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("playwright.sync_api", reason="playwright not installed")

from PIL import Image
from playwright.sync_api import sync_playwright

from starplot.interactive.web_export import export_scene_html
from starplot.styles import MarkerStyle, PolygonStyle
from starplot.styles.elements import GradientStyle
from starplot.svg.elements import Group
from tests.test_interactive.test_canvas_bridge import canvas

RED = (255, 0, 0)
GREEN = (0, 128, 0)


def _system_chrome() -> str | None:
    for candidate in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ):
        if candidate and Path(candidate).exists():
            return candidate
    return None


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        try:
            instance = playwright.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001 - bundled chromium can fail many ways
            executable = _system_chrome()
            if executable is None:
                pytest.skip("no usable chromium")
            instance = playwright.chromium.launch(
                executable_path=executable, headless=True
            )
        yield instance
        instance.close()


def _recording_canvas():
    from starplot.interactive.canvas import RecordingCanvas

    c = canvas(RecordingCanvas)
    c.layout.axes.elements = []
    c.style = c.style.extend({"axes": {"border": None}})
    c.layout.axes_border.elements = []
    return c


def _render_pair(tmp_path, name, draw):
    """Draw on a RecordingCanvas, export native SVG + product HTML.

    Returns (svg_path, html_path, to_display) where ``to_display`` maps the
    caller's data coords to the figure-space coords the browser axes use.
    """
    c = _recording_canvas()
    draw(c)
    svg_path = tmp_path / f"{name}.svg"
    html_path = tmp_path / f"{name}.html"
    c.export(svg_path)
    export_scene_html(
        c.compile_scene(), html_path, data_mode="inline", library_mode="inline"
    )
    return svg_path, html_path, c._to_display


def _open_rendered(page, path):
    page.goto(path.as_uri())
    page.wait_for_load_state("load")
    if path.suffix == ".html":
        page.wait_for_function(
            "document.body.dataset.starplotRendered === 'true'"
            " || document.body.dataset.starplotError !== undefined",
            timeout=30000,
        )
        error = page.evaluate("document.body.dataset.starplotError")
        assert error is None, f"render failed: {error}"


def _client_point(page, dx, dy):
    """Figure-space coords -> client px via the live axis transform."""
    return page.evaluate(
        """([dx, dy]) => {
          const gd = document.getElementById("starplot-chart");
          const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
          const rect = gd.getBoundingClientRect();
          return {x: rect.left + xa._offset + xa.l2p(dx),
                  y: rect.top + ya._offset + ya.l2p(dy)};
        }""",
        [dx, dy],
    )


def _pixel_at(page, point):
    shot = page.screenshot(
        clip={"x": point["x"] - 1.5, "y": point["y"] - 1.5, "width": 3, "height": 3}
    )
    image = Image.open(io.BytesIO(shot)).convert("RGB")
    return image.getpixel(((image.width - 1) // 2, (image.height - 1) // 2))


def _html_pixel(page, to_display, x, y):
    dx, dy = to_display(x, y)
    return _pixel_at(page, _client_point(page, dx, dy))


def _html_pixel_display(page, dx, dy):
    """Sample at raw figure-space coords (marker edges, strokes)."""
    return _pixel_at(page, _client_point(page, dx, dy))


def _element_box(page, selector, index=0):
    return page.evaluate(
        """([sel, i]) => {
          const els = [...document.querySelectorAll(sel)];
          const r = els[i].getBoundingClientRect();
          return {x: r.x, y: r.y, w: r.width, h: r.height};
        }""",
        [selector, index],
    )


def _element_sample(page, selector, index, fx, fy):
    box = _element_box(page, selector, index)
    shot = page.screenshot(
        clip={"x": box["x"], "y": box["y"], "width": box["w"], "height": box["h"]}
    )
    image = Image.open(io.BytesIO(shot)).convert("RGB")
    px = min(max(round(fx * (box["w"] - 1)), 0), int(box["w"]) - 1)
    py = min(max(round(fy * (box["h"] - 1)), 0), int(box["h"]) - 1)
    return image.getpixel((px, py))


def _close(a, b, tol=12):
    return all(abs(int(x) - int(y)) <= tol for x, y in zip(a, b))


@pytest.mark.parametrize("surface", [None, "unified-leaf"], ids=["classic", "unified"])
def test_data_polygon_identity_is_exact_after_physical_pan(browser, tmp_path, surface):
    from starplot.interactive.native_walker import compile_composition
    from starplot.svg import elements as e
    from starplot.svg.layout import Composition, RegionPlacement

    clip = e.ClipPath(id="frame", children=[e.Rectangle(x=40, y=30, width=200, height=160)])
    polygon = e.Polygon(points=[(95, 80), (125, 80), (125, 110), (95, 110)],
                        attrs={"fill": "blue", "clip-path": "url(#frame)"},
                        metadata={"object_id": "body:1"})
    clipped = e.Polygon(points=[(20, 115), (65, 115), (65, 150), (20, 150)],
                        attrs={"fill": "green", "clip-path": "url(#frame)"},
                        metadata={"object_id": "body:2"})
    svg = e.SVG(width=280, height=220, children=[e.Defs(children=[clip]), polygon, clipped])
    scene = compile_composition(Composition(svg, {"axes": RegionPlacement(40, 30, 200, 160)},
                                            native_paint_surface=surface))
    html = tmp_path / "path.html"
    export_scene_html(scene, html, data_mode="inline", library_mode="inline")
    page = browser.new_page(viewport={"width": 400, "height": 320})
    try:
        _open_rendered(page, html)
        page.evaluate("""() => {
            const gd = document.querySelector('#starplot-chart');
            window.received = [];
            for (const kind of ['hover', 'click']) gd.on('plotly_'+kind, event => {
                for (const point of event.points) window.received.push([kind, point.customdata[0]]);
            });
        }""")

        def pick(x, y, identity):
            page.mouse.move(1, 1)
            page.wait_for_timeout(320)
            page.evaluate("window.received.length = 0")
            point = _client_point(page, x, 220 - y)
            page.mouse.move(point["x"], point["y"])
            page.wait_for_timeout(120)
            page.mouse.click(point["x"], point["y"])
            page.wait_for_timeout(100)
            assert {tuple(p) for p in page.evaluate("window.received")} == (
                {("hover", identity), ("click", identity)} if identity else set()
            )
            return point

        initial = pick(110, 95, "body:1")
        pick(52, 135, "body:2")
        pick(28, 135, None)
        page.wait_for_timeout(320)
        drag = page.locator(".nsewdrag").bounding_box()
        assert drag is not None
        x, y = drag["x"] + drag["width"] * 0.7, drag["y"] + drag["height"] * 0.7
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 20, y + 12, steps=6)
        page.mouse.up()
        page.wait_for_timeout(300)
        moved = pick(110, 95, "body:1")
        assert moved["x"] == pytest.approx(initial["x"] + 20, abs=1)
        assert moved["y"] == pytest.approx(initial["y"] + 12, abs=1)
        pick(52, 135, "body:2")
        pick(28, 135, None)
    finally:
        page.close()


@pytest.mark.parametrize("surface", [None, "unified-leaf"])
def test_paper_stroke_scales_with_nonuniform_figure_resize(browser, tmp_path, surface):
    from starplot.interactive.native_walker import compile_composition
    from starplot.svg import elements as e
    from starplot.svg.layout import Composition, RegionPlacement

    svg = e.SVG(
        width=200,
        height=200,
        children=[
            e.Rectangle(x=0, y=0, width=200, height=200, attrs={"fill": "white"}),
            e.Polyline(
                points=[(30, 50), (100, 50), (100, 150), (30, 150)],
                attrs={"fill": "none", "stroke": "red", "stroke-width": 20},
            ),
        ],
    )
    scene = compile_composition(
        Composition(
            svg,
            {"axes": RegionPlacement(0, 0, 200, 200)},
            native_paint_surface=surface,
        )
    )
    html = tmp_path / "paper.html"
    export_scene_html(scene, html, data_mode="inline", library_mode="inline")
    reference = tmp_path / "paper.svg"
    reference.write_text(
        svg.render()
        .replace('height="200" width="200"', 'height="100" width="300"', 1)
        .replace("<svg ", '<svg preserveAspectRatio="none" ', 1)
    )
    page = browser.new_page(viewport={"width": 400, "height": 320})
    try:
        _open_rendered(page, reference)
        points = [
            {"x": 90, "y": 32},
            {"x": 162, "y": 50},
            {"x": 90, "y": 25},
            {"x": 150, "y": 50},
        ]
        expected = [_pixel_at(page, point) for point in points]
        assert expected == [(255, 255, 255), RED, RED, RED]
        _open_rendered(page, html)
        page.evaluate("Plotly.relayout('starplot-chart', {width: 300, height: 100})")
        assert [_pixel_at(page, point) for point in points] == expected
    finally:
        page.close()


@pytest.mark.parametrize("anchor", ["start", "middle", "end"])
def test_native_text_preserves_line_breaks_and_block_anchor(browser, tmp_path, anchor):
    from starplot.interactive.native_walker import compile_composition
    from starplot.svg.elements import SVG, Text
    from starplot.svg.fonts import find_font
    from starplot.svg.layout import Composition, RegionPlacement

    text = Text(x=110, y=22, text="CANIS\n\noffice", attrs={
        "font-family": "Inter", "font-size": 20, "font-weight": 400,
        "font-style": "normal", "text-anchor": anchor,
    })
    scene = compile_composition(Composition(SVG(width=240, height=120, children=[text]),
                                            {"axes": RegionPlacement(0, 0, 240, 120)}))
    html = tmp_path / "multiline.html"
    export_scene_html(scene, html, data_mode="inline", library_mode="inline")
    page = browser.new_page(viewport={"width": 350, "height": 200})
    try:
        _open_rendered(page, html)
        points, width = page.locator(".starplot-native-leaf text").evaluate("""node => [
            [...node.querySelectorAll('tspan')].filter(span => span.textContent).map(span => {
                const p = span.getStartPositionOfChar(0); return [p.x, p.y];
            }), node.getComputedTextLength(),
        ]""")
        native_font = find_font(family="Inter", weight=400, italic=False)
        cmap = native_font.getBestCmap()
        native_width = sum(native_font["hmtx"].metrics[cmap[ord(c)]][0]
                           for c in text.text if c != "\n") * 20 / native_font["head"].unitsPerEm
        assert width == pytest.approx(native_width, abs=0.15)
        x = {"start": 0, "middle": -native_width / 2, "end": -native_width}[anchor]
        assert len(points) == 2
        assert points[0] == pytest.approx([x, 0], abs=0.15)
        assert points[1] == pytest.approx([x, 45.2], abs=0.15)
    finally:
        page.close()


def test_native_single_line_text_uses_source_glyph_advances(browser, tmp_path):
    from starplot.interactive.native_walker import compile_composition
    from starplot.svg.elements import SVG, Rectangle, Text
    from starplot.svg.fonts import find_font
    from starplot.svg.layout import Composition, RegionPlacement

    width, height = 1000, 760
    labels = [(anchor, name) for anchor in ("start", "middle", "end")
              for name in ("PAVO", "SAGITTARIUS", " office  AV ")]
    texts = [Text(x=500, y=70 + i * 75, text=name, attrs={
        "font-family": "Inter", "font-size": 61.8, "font-weight": 700,
        "font-style": "normal", "text-anchor": anchor, "fill": "black",
    }) for i, (anchor, name) in enumerate(labels)]
    svg = SVG(width=width, height=height, children=[
        Rectangle(x=0, y=0, width=width, height=height, attrs={"fill": "white"}),
        *texts,
    ])
    scene = compile_composition(Composition(svg, {"axes": RegionPlacement(0, 0, width, height)}))
    html = tmp_path / "single-line.html"
    reference = tmp_path / "single-line.svg"
    reference.write_text(svg.render(text_as_path=True))
    export_scene_html(scene, html, data_mode="inline", library_mode="inline")
    native_font = find_font(family="Inter", weight=700, italic=False)
    cmap = native_font.getBestCmap()
    hmtx = native_font["hmtx"].metrics
    unit = 61 / native_font["head"].unitsPerEm
    page = browser.new_page(viewport={"width": width, "height": height})

    def glyph_boxes():
        im = np.asarray(Image.open(io.BytesIO(page.screenshot())).convert("RGB"))
        boxes = []
        for i in range(len(texts)):
            points = np.where(im[i * 75:(i + 1) * 75].max(axis=2) < 128)
            assert len(points[1]) > 0
            boxes.append((points[1].min(), points[1].max(), points[0].min(), points[0].max()))
        return np.asarray(boxes)

    try:
        _open_rendered(page, reference)
        expected_boxes = glyph_boxes()
        _open_rendered(page, html)
        rendered = page.locator(".starplot-native-leaf text").evaluate_all("""nodes => nodes.map(node => ({
            text: node.textContent, width: node.getComputedTextLength(),
            count: node.getNumberOfChars(),
            starts: Array.from({length: node.getNumberOfChars()}, (_, i) => node.getStartPositionOfChar(i).x),
        }))""")
        assert len(rendered) == len(labels)
        for (anchor, name), actual in zip(labels, rendered, strict=True):
            advances = np.asarray([hmtx[cmap[ord(c)]][0] * unit for c in name])
            native_width = float(advances.sum())
            x = {"start": 0, "middle": -native_width / 2, "end": -native_width}[anchor]
            assert actual["text"] == name
            assert actual["count"] == len(name)
            assert actual["width"] == pytest.approx(native_width, abs=0.3), (anchor, name)
            assert actual["starts"] == pytest.approx(x + np.r_[0, advances.cumsum()[:-1]], abs=0.3), (anchor, name)
        np.testing.assert_allclose(glyph_boxes(), expected_boxes, atol=2, rtol=0)
    finally:
        page.close()


@pytest.mark.parametrize("rows", [1, 1001], ids=["sparse", "dense"])
@pytest.mark.parametrize("opacity", [1, 0.5], ids=["opaque", "translucent"])
def test_later_ground_gradient_only_blocks_occluded_marker(browser, tmp_path, rows, opacity):
    c = _recording_canvas()
    marker = MarkerStyle(stroke=None, fill="red", zorder=1)
    c.markers(np.full(rows, 29.), np.full(rows, -9.), marker, sizes=[9.] * rows,
              metadata=[{"object_id": "covered"}] * rows)
    c.markers(np.array([62.]), np.zeros(1), marker, sizes=[9.], metadata=[{"object_id": "exposed"}])
    c.polygon([(22., -12.), (44., -12.), (44., 12.), (22., 12.)],
              PolygonStyle(fill=GradientStyle(stops=((0, "blue"), (1, "green")), type="linear"),
                           opacity=opacity, stroke=None, zorder=2))
    c.markers(np.array([40.]), np.array([8.]), MarkerStyle(stroke=None, fill="red", zorder=3),
              sizes=[9.], metadata=[{"object_id": "above"}])
    path = tmp_path / "ground.html"
    export_scene_html(c.compile_scene(), path, data_mode="inline", library_mode="inline")
    page = browser.new_page(viewport={"width": 600, "height": 400})
    try:
        _open_rendered(page, path)
        left, top = page.evaluate("""() => {
            const gd = document.getElementById('starplot-chart');
            window.seen = [];
            for (const kind of ['hover', 'click']) gd.on('plotly_'+kind, event => {
                for (const p of event.points) window.seen.push([kind, p.customdata[0]]);
            });
            return [gd._fullLayout.xaxis.range[0], gd._fullLayout.yaxis.range[1]];
        }""")
        for x, y, expected in [(62., 0., "exposed"), (40., 8., "above"),
                               (29., -9., "covered" if opacity < 1 else None)]:
            page.mouse.move(1, 1)
            page.wait_for_timeout(320)
            page.evaluate("window.seen.length = 0")
            dx, dy = c._to_display(x, y)
            p = _client_point(page, left + dx, top - dy)
            page.mouse.move(p["x"], p["y"])
            page.wait_for_timeout(120)
            page.mouse.click(p["x"], p["y"])
            page.wait_for_timeout(100)
            events = page.evaluate("window.seen")
            assert {tuple(e) for e in events} == (
                {("hover", expected), ("click", expected)} if expected else set()
            )
    finally:
        page.close()


@pytest.mark.parametrize("rows", [1, 1001], ids=["sparse", "dense"])
def test_physical_pan_paints_past_fixed_subplot_inside_source_clip(browser, tmp_path, rows):
    from starplot.interactive.canvas import RecordingCanvas

    c = canvas(RecordingCanvas)
    c.style = c.style.extend({"figure": {"padding": 40}, "axes": {"border": None}})
    c.layout.axes_border.elements = []
    x = max((13.0, 77.0), key=lambda v: c._to_display(v, 0.0)[0])
    c.markers(
        np.full(rows, x),
        np.zeros(rows),
        MarkerStyle(stroke=None, fill="red"),
        sizes=[18.0] * rows,
    )
    html = tmp_path / "moving-clip.html"
    export_scene_html(c.compile_scene(), html, data_mode="inline", library_mode="inline")
    page = browser.new_page(viewport={"width": 360, "height": 320})
    try:
        _open_rendered(page, html)
        drag = page.locator(".nsewdrag").bounding_box()
        assert drag is not None
        right = drag["x"] + drag["width"]
        # The canvas projection is axes-local; compose adds the actual
        # axes origin and the browser uses figure-space y-up coordinates.
        local_x, local_y = c._to_display(x, 0.0)
        left, top = page.evaluate("""() => {
            const l = document.getElementById('starplot-chart')._fullLayout;
            return [l.xaxis.range[0], l.yaxis.range[1]];
        }""")
        dx, dy = left + local_x, top - local_y
        initial = _client_point(page, dx, dy)
        assert initial["x"] < right
        assert _close(_pixel_at(page, initial), RED)
        ox, oy = drag["x"] + drag["width"] / 2, drag["y"] + drag["height"] / 2
        page.mouse.move(ox, oy)
        page.mouse.down()
        page.mouse.move(ox + 22, oy, steps=8)
        page.mouse.up()
        page.mouse.move(1, 1)
        page.wait_for_function(
            """([x, before]) => {
                const xa = document.getElementById("starplot-chart")._fullLayout.xaxis;
                return xa._offset + xa.l2p(x) > before + 15;
            }""",
            arg=[float(dx), initial["x"]],
        )
        moved = _client_point(page, dx, dy)
        assert moved["x"] > right + 5
        assert _close(_pixel_at(page, moved), RED), "fixed subplot clipped visible marker"
        # The disc crosses the source clip's right edge (3.75 px from the
        # centre). Its paint 7 px to the right must still be clipped.
        beyond_clip = {**moved, "x": moved["x"] + 7}
        assert not _close(_pixel_at(page, beyond_clip), RED)
        page.mouse.dblclick(ox, oy, delay=50)
        page.wait_for_function(
            """([x, before]) => {
                const xa = document.getElementById("starplot-chart")._fullLayout.xaxis;
                return Math.abs(xa._offset + xa.l2p(x) - before) < 0.5;
            }""",
            arg=[float(dx), initial["x"]],
        )
        assert _close(_pixel_at(page, initial), RED)
        assert not _close(_pixel_at(page, moved), RED)
    finally:
        page.close()


@pytest.mark.parametrize("rows", [1000, 1001, 1004])
def test_same_center_paint_order_matches_native(browser, tmp_path, rows):
    """Concentric opaque circles: the last-painted red must win at the
    dense-routing boundary (1000) and past it (1001+)."""
    colors = ["red" if i % 2 == 0 else "blue" for i in range(rows)]
    colors[-1] = "red"

    def draw(c):
        c.markers(
            np.full(rows, 45.0),
            np.zeros(rows),
            MarkerStyle(stroke=None, fill="red"),
            sizes=[18.0] * rows,
            colors=colors,
        )

    svg_path, html_path, to_display = _render_pair(tmp_path, f"order{rows}", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, html_path)
    html_px = _html_pixel(page, to_display, 45.0, 0.0)
    _open_rendered(page, svg_path)
    svg_px = _element_sample(page, "circle", 0, 0.5, 0.5)
    page.close()
    assert _close(svg_px, RED), f"native centre {svg_px}"
    assert _close(html_px, RED), (
        f"rows={rows}: html centre {html_px}, expected red (last row wins)"
    )


def test_dense_partial_overlap_later_row_wins(browser, tmp_path):
    """A later different-colour row repaints over earlier ones where they
    overlap; a later small disc on top must be visible."""
    rows = 1004
    xs = np.concatenate(([44.0, 46.0, 45.0], np.full(rows - 3, 45.0)))
    ys = np.concatenate(([0.0, 0.0, 0.0], np.full(rows - 3, 30.0)))
    # Same size: rows 0 and 2 share one (size,color,opacity) bucket, so the
    # bucketed renderer paints row 2 BEFORE row 1's blue and buries it.
    sizes = [28.0, 28.0, 28.0] + [6.0] * (rows - 3)
    colors = ["red", "blue", "red"] + ["#dddddd"] * (rows - 3)

    def draw(c):
        c.markers(
            xs,
            ys,
            MarkerStyle(stroke=None, fill="red"),
            sizes=sizes,
            colors=colors,
        )

    svg_path, html_path, to_display = _render_pair(tmp_path, "overlap", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, html_path)
    html_px = _html_pixel(page, to_display, 45.0, 0.0)
    _open_rendered(page, svg_path)
    # DOM order matches source row order: element 2 is the last-painted
    # small red disc on top of the blue one.
    svg_px = _element_sample(page, "circle", 2, 0.5, 0.5)
    page.close()
    assert _close(svg_px, RED), f"native top {svg_px}"
    assert _close(html_px, RED), (
        f"html overlap top {html_px}, expected red (last row wins)"
    )


def _padding(rows_skip, count, y=32.0):
    """Non-overlapping tiny dots that only push the batch past the dense
    routing ceiling - distinct bucket, zero paint conflicts."""
    xs = np.linspace(10.0, 80.0, count)
    ys = np.full(count, y)
    return xs, ys, [0.05] * count


def test_dense_alpha_overlap_composites_twice(browser, tmp_path):
    """Two .5-alpha overlapping same-colour discs darken the overlap twice."""
    pad_x, pad_y, pad_s = _padding(0, 1000)
    xs = np.concatenate(([40.0, 50.0], pad_x))
    ys = np.concatenate(([0.0, 0.0], pad_y))
    sizes = [36.0, 36.0] + pad_s

    def draw(c):
        c.markers(
            xs,
            ys,
            MarkerStyle(stroke=None, fill="red"),
            sizes=sizes,
            colors=["red"] * len(xs),
            opacity_values=[0.5] * len(xs),
        )

    svg_path, html_path, to_display = _render_pair(tmp_path, "alpha", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, html_path)
    # Overlap centre (45,0) vs the left disc's single-covered region (27,0):
    # left disc spans x in [22,58], right in [32,68] in data units.
    html_overlap = _html_pixel(page, to_display, 45.0, 0.0)
    html_single = _html_pixel(page, to_display, 27.0, 0.0)
    _open_rendered(page, svg_path)
    big = sorted(
        (_element_box(page, "circle", i) for i in (0, 1)),
        key=lambda b: b["x"],
    )
    box_a, box_b = big[0], big[1]
    overlap_left = max(box_a["x"], box_b["x"])
    overlap_right = min(box_a["x"] + box_a["w"], box_b["x"] + box_b["w"])
    svg_overlap = _pixel_at(
        page,
        {
            "x": (overlap_left + overlap_right) / 2,
            "y": box_a["y"] + box_a["h"] / 2,
        },
    )
    svg_single = _pixel_at(
        page,
        {
            "x": box_a["x"] + (overlap_left - box_a["x"]) / 2,
            "y": box_a["y"] + box_a["h"] / 2,
        },
    )
    page.close()
    assert svg_overlap[0] == 255 and svg_overlap[1] < 100, (
        f"native overlap {svg_overlap} should be double-composited red"
    )
    assert svg_single[1] > 110, f"native single {svg_single} should be single-alpha red"
    assert html_overlap[0] == 255 and html_overlap[1] < 100, (
        f"html overlap {html_overlap} should match native {svg_overlap}; "
        "a union-compound path paints it once"
    )
    assert _close(html_single, svg_single, tol=30), (
        f"html single {html_single} vs native {svg_single}"
    )


def test_dense_stroked_overlap_fill_covers_stroke(browser, tmp_path):
    """A later same-style circle's fill covers the earlier circle's stroke.

    Sample ON the first circle's right-edge stroke ring inside the second
    circle's fill: native repaints it with the second fill; a compound path
    strokes every subpath after the fill pass, leaking the ring."""
    pad_x, pad_y, pad_s = _padding(0, 1000)
    # Centres 8 apart: the circles still overlap (forcing the stroke-aware
    # split) but the first circle's facing ring arc sits ~7 units inside the
    # second fill — comfortably clear of the second circle's own ±3-unit
    # stroke band at r≈15.
    xs = np.concatenate(([44.0, 52.0], pad_x))
    ys = np.concatenate(([0.0, 0.0], pad_y))
    size = 30.0
    sizes = [size, size] + pad_s

    def draw(c):
        c.markers(
            xs,
            ys,
            MarkerStyle(stroke="black", stroke_width=6, fill="red"),
            sizes=sizes,
            colors=["red"] * len(xs),
        )

    svg_path, html_path, to_display = _render_pair(tmp_path, "stroke", draw)
    dx1, dy1 = to_display(44.0, 0.0)
    dx2, _ = to_display(52.0, 0.0)
    import math

    # Probe the first circle's stroke ring on the arc facing the second
    # circle: inside the second fill and outside the second ring.  A leaked
    # ring reads black; repainted fill reads red.
    facing = 0.0 if dx2 > dx1 else math.pi
    arc = [
        (
            dx1 + (size / 2 - off) * math.cos(facing + theta),
            dy1 + (size / 2 - off) * math.sin(facing + theta),
        )
        for theta in (math.radians(-25), 0.0, math.radians(25))
        for off in (0.0, 1.0)
    ]
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, html_path)
    html_dark = min(_html_pixel_display(page, px, py)[0] for px, py in arc)
    _open_rendered(page, svg_path)
    box_a = _element_box(page, "circle", 0)
    box_b = _element_box(page, "circle", 1)
    acx, acy = box_a["x"] + box_a["w"] / 2, box_a["y"] + box_a["h"] / 2
    bcx = box_b["x"] + box_b["w"] / 2
    facing_svg = 0.0 if bcx > acx else math.pi
    svg_dark = min(
        _pixel_at(
            page,
            {
                "x": acx + (box_a["w"] / 2 - off) * math.cos(facing_svg + theta),
                "y": acy - (box_a["h"] / 2 - off) * math.sin(facing_svg + theta),
            },
        )[0]
        for theta in (math.radians(-25), 0.0, math.radians(25))
        for off in (0.0, 1.0)
    )
    page.close()
    assert svg_dark > 150, (
        f"native ring darkest {svg_dark} should be covered by the second fill's red"
    )
    assert html_dark > 150, (
        f"html ring darkest {html_dark} should match native red; a "
        "compound path strokes every subpath after the fill pass and "
        "leaks the ring"
    )


LINEAR = GradientStyle(stops=((0, "red"), (1, "blue")), type="linear")
RADIAL = GradientStyle(stops=((0, "red"), (1, "blue")), type="radial")


def _draw_gradient(
    c, gradient=LINEAR, sizes=(18.0, 18.0), xs=(30.0, 60.0), ys=(20.0, -20.0)
):
    c.markers(
        np.array(xs),
        np.array(ys),
        MarkerStyle(stroke=None, fill="red"),
        sizes=list(sizes),
        colors=[gradient] * 2,
    )


def _gradient_samples(page, expected=2):
    """Per-circle fractional pixel samplers on the currently open page."""
    vw, vh = page.viewport_size["width"], page.viewport_size["height"]
    boxes = sorted(
        (
            b
            for b in page.evaluate(
                """(sel) => [...document.querySelectorAll(sel)].map((el) => {
                    const r = el.getBoundingClientRect();
                    return {x: r.x, y: r.y, w: r.width, h: r.height};
                })""",
                ".starplot-native-leaf circle, .starplot-native-leaf ellipse,"
                " .starplot-native-leaf path,"
                " svg > g circle, svg circle",
            )
            # Clip-path hides off-viewport glyphs; their boxes cannot be
            # screenshotted, so only keep boxes inside the viewport.
            if b["w"] > 0
            and b["h"] > 0
            and b["x"] + b["w"] > 0
            and b["x"] < vw
            and b["y"] + b["h"] > 0
            and b["y"] < vh
        ),
        key=lambda b: b["x"],
    )
    assert len(boxes) == expected, (
        f"expected {expected} glyph elements, got {len(boxes)}"
    )

    def sampler(box):
        shot = page.screenshot(
            clip={"x": box["x"], "y": box["y"], "width": box["w"], "height": box["h"]}
        )
        image = Image.open(io.BytesIO(shot)).convert("RGB")

        def at(fx, fy):
            px = min(max(round(fx * (box["w"] - 1)), 0), int(box["w"]) - 1)
            py = min(max(round(fy * (box["h"] - 1)), 0), int(box["h"]) - 1)
            return image.getpixel((px, py))

        return at

    return [sampler(b) for b in boxes]


def test_linear_gradient_per_glyph_bounds(browser, tmp_path):
    """Same-relative-position pixels must match across both circles and with
    the native per-glyph objectBoundingBox render."""
    svg_path, html_path, _ = _render_pair(tmp_path, "gradient", _draw_gradient)
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, svg_path)
    svg_samples = _gradient_samples(page)
    _open_rendered(page, html_path)
    html_samples = _gradient_samples(page)
    for frac in (0.3, 0.7):
        first_svg, second_svg = svg_samples[0](frac, 0.5), svg_samples[1](frac, 0.5)
        first_html, second_html = html_samples[0](frac, 0.5), html_samples[1](frac, 0.5)
        assert _close(first_svg, second_svg, tol=30), (
            f"native sanity {first_svg} vs {second_svg}"
        )
        assert _close(first_html, second_html, tol=30), (
            f"html shares one bounding-box gradient: "
            f"{first_html} vs {second_html} at {frac}"
        )
        assert _close(first_html, first_svg, tol=50), (
            f"html {first_html} vs native {first_svg} at {frac}"
        )
    # The gradient must visibly span each glyph.  The linear gradient is
    # vertical (x1 == x2), so probe along y inside the glyph.
    top, bottom = html_samples[0](0.5, 0.15), html_samples[0](0.5, 0.85)
    assert abs(int(top[0]) - int(bottom[0])) > 40, (
        f"html gradient flattened {top} vs {bottom}"
    )
    page.close()


def test_radial_gradient_per_glyph_bounds(browser, tmp_path):
    svg_path, html_path, _ = _render_pair(
        tmp_path, "gradient_r", lambda c: _draw_gradient(c, gradient=RADIAL)
    )
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, svg_path)
    svg_samples = _gradient_samples(page)
    _open_rendered(page, html_path)
    html_samples = _gradient_samples(page)
    for frac in (0.1, 0.45):
        first_html, second_html = html_samples[0](frac, 0.5), html_samples[1](frac, 0.5)
        assert _close(first_html, second_html, tol=30), (
            f"radial html mismatch {first_html} vs {second_html}"
        )
        assert _close(first_html, svg_samples[0](frac, 0.5), tol=50)
    page.close()


def test_gradient_different_sizes_and_zoom(browser, tmp_path):
    """Different-size glyphs keep their own bounds, including after zoom."""
    _, html_path, _ = _render_pair(
        tmp_path,
        "gradient_s",
        lambda c: _draw_gradient(c, sizes=(24.0, 12.0)),
    )
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, html_path)
    samples = _gradient_samples(page)
    for frac in (0.3, 0.7):
        assert _close(samples[0](frac, 0.5), samples[1](frac, 0.5), tol=35), (
            "different-size glyphs must keep per-glyph gradients"
        )
    # Real zoom via relayout on the chart, centred on the first circle's
    # live leaf-space position (the axis domain is the recorded display
    # space; read the centre straight off the rendered path).
    page.evaluate(
        """() => {
          const d = document.querySelector(".starplot-native-leaf path")
            .getAttribute("d");
          const m = d.match(/M([\\d.eE+-]+),([\\d.eE+-]+)a([\\d.eE+-]+),/);
          const cx = parseFloat(m[1]) + parseFloat(m[3]);
          const cy = parseFloat(m[2]);
          return Plotly.relayout(
            document.getElementById("starplot-chart"),
            {"xaxis.range": [cx - 4, cx + 4],
             "yaxis.range": [cy - 4, cy + 4]}
          );
        }"""
    )
    page.wait_for_timeout(300)
    # Only the zoomed-in first circle remains inside the axes clip.
    samples = _gradient_samples(page, expected=1)
    top, bottom = samples[0](0.5, 0.15), samples[0](0.5, 0.85)
    assert abs(int(top[0]) - int(bottom[0])) > 40, (
        f"post-zoom gradient flattened: {top} vs {bottom}"
    )
    page.close()


@pytest.mark.parametrize(
    "paint",
    ["rgba(255,0,0,0.5)", "#ff000080", "#f008"],
    ids=["rgba", "hex8", "hex4"],
)
def test_dense_palette_alpha_composites_per_row(browser, tmp_path, paint, request):
    """A palette color carrying its own alpha is translucent paint:
    coincident rows must composite once per row until the pile saturates,
    never merge into a single opaque union pass.  rgba() and both
    alpha-bearing hex forms lock the same rule."""
    rows = 1001

    def draw(c):
        c.markers(
            np.full(rows, 45.0),
            np.zeros(rows),
            MarkerStyle(stroke=None, fill="red"),
            sizes=[18.0] * rows,
            colors=[paint] * rows,
        )

    svg_path, html_path, to_display = _render_pair(
        tmp_path, f"alpha-{request.node.callspec.id}", draw
    )
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, html_path)
    html_px = _html_pixel(page, to_display, 45.0, 0.0)
    _open_rendered(page, svg_path)
    svg_px = _element_sample(page, "circle", 0, 0.5, 0.5)
    page.close()
    assert _close(svg_px, RED), f"native centre {svg_px}"
    assert _close(html_px, RED), (
        f"{paint}: html centre {html_px} - a union batch composites the "
        "translucent paint once and stops at ~ (255,127,127)"
    )


def test_dense_evenodd_fill_rule_does_not_cancel(browser, tmp_path):
    """Inherited fill-rule=evenodd must not merge coincident glyphs into
    one compound path: shared winding cancels an even count to a hole
    where native per-element output stays painted red."""
    rows = 1002

    def draw(c):
        c.markers(
            np.full(rows, 45.0),
            np.zeros(rows),
            MarkerStyle(stroke=None, fill="red"),
            sizes=[18.0] * rows,
            colors=["red"] * rows,
        )
        z, child = c.layout.axes.elements[-1]
        c.layout.axes.elements[-1] = (
            z,
            Group(attrs={"fill-rule": "evenodd"}, children=[child]),
        )

    svg_path, html_path, to_display = _render_pair(tmp_path, "evenodd", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, html_path)
    html_px = _html_pixel(page, to_display, 45.0, 0.0)
    _open_rendered(page, svg_path)
    svg_px = _element_sample(page, "circle", 0, 0.5, 0.5)
    page.close()
    assert _close(svg_px, RED), f"native centre {svg_px}"
    assert _close(html_px, RED), (
        f"html centre {html_px} - even subpath winding in a merged "
        "compound path cancels the pile to white"
    )


@pytest.mark.parametrize(
    ("fill", "fill_opacity", "stroke", "stroke_opacity", "group_opacity"),
    [
        ("none", 1, "red", 1, 1),
        ("blue", 0, "red", 1, 1),
        ("none", 1, "rgba(255,0,0,0.5)", 0.5, 1),
        ("none", 1, "#ff000080", 1, 0.5),
    ],
)
def test_dense_stroke_only_matches_native(
    browser, tmp_path, fill, fill_opacity, stroke, stroke_opacity, group_opacity
):
    # Two coincident strokes must composite separately. Zero-size padding
    # routes this otherwise tiny case through the dense leaf plane.
    def draw(c):
        c.markers(
            np.full(1001, 45.0),
            np.zeros(1001),
            MarkerStyle(stroke="red", stroke_width=2, fill="red"),
            sizes=[18.0, 18.0] + [0.0] * 999,
            colors=[fill] * 1001,
        )
        zorder, child = c.layout.axes.elements[-1]
        child = type(child)(
            child.x,
            child.y,
            child.sizes,
            child.colors,
            child.opacity_values,
            child.symbol,
            gid=child.id,
            dense=True,
            attrs={
                **child.attrs,
                "fill-opacity": fill_opacity,
                "stroke": stroke,
                "stroke-opacity": stroke_opacity,
            },
        )
        c.layout.axes.elements[-1] = (
            zorder,
            Group(attrs={"opacity": group_opacity}, children=[child]),
        )

    svg, html, _ = _render_pair(tmp_path, "stroke-only", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, svg)
    box = _element_box(page, "circle")
    point = {"x": box["x"] + box["w"], "y": box["y"] + box["h"] / 2}
    native = _pixel_at(page, point)
    assert native[1] < 200, f"native stroke must be visible: {native}"
    _open_rendered(page, html)
    actual = _pixel_at(page, point)
    page.close()
    assert _close(actual, native), f"HTML stroke {actual} != native {native}"


@pytest.mark.parametrize("stroke", ["red", "rgba(255,0,0,0.5)"])
def test_dense_subpixel_stroke_keeps_circle_after_navigation(browser, tmp_path, stroke):
    def draw(c):
        c.markers(
            np.full(1001, 45.0),
            np.zeros(1001),
            MarkerStyle(stroke=stroke, stroke_width=8, fill="blue"),
            sizes=[2.0] * 1001,
        )

    svg, html, _ = _render_pair(tmp_path, "small-stroked-circle", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, svg)
    box = _element_box(page, "circle")
    native_center = _pixel_at(
        page, {"x": box["x"] + box["w"] / 2, "y": box["y"] + box["h"] / 2}
    )
    corner = {"x": box["x"] + box["w"] / 2 + 4, "y": box["y"] + box["h"] / 2 + 4}
    assert _close(_pixel_at(page, corner), (255, 255, 255))
    _open_rendered(page, html)
    dx, dy = page.evaluate(
        """([cx, cy]) => {
      const gd = document.getElementById('starplot-chart');
      const rect = gd.getBoundingClientRect();
      return [gd._fullLayout.xaxis.p2c(cx - rect.left - gd._fullLayout.xaxis._offset),
              gd._fullLayout.yaxis.p2c(cy - rect.top - gd._fullLayout.yaxis._offset)];
    }""",
        [box["x"] + box["w"] / 2, box["y"] + box["h"] / 2],
    )
    for navigation in ("initial", "pan", "zoom"):
        if navigation == "initial" and stroke == "red":
            assert page.locator(".starplot-native-leaf path").count() == 1001
        if navigation != "initial":
            page.evaluate(
                """async (mode) => {
              const gd = document.getElementById('starplot-chart');
              const xr = gd.layout.xaxis.range, yr = gd.layout.yaxis.range;
              const range = mode === 'pan'
                ? [xr[0] + 1, xr[1] + 1] : [xr[0] - 5, xr[1] + 5];
              await Plotly.relayout(gd, {'xaxis.range': range,
                'yaxis.range': [yr[0] - 1, yr[1] + 1]});
            }""",
                navigation,
            )
        center = _client_point(page, dx, dy)
        actual = _pixel_at(page, {"x": center["x"] + 4, "y": center["y"] + 4})
        assert _close(actual, (255, 255, 255)), f"{navigation}: square corner {actual}"
        assert _close(_pixel_at(page, center), native_center), (
            f"{navigation}: thick circle stroke must cover the center"
        )
    page.close()


@pytest.mark.parametrize("order", ["normal", "stroke", "fill stroke", "markers stroke", "STROKE FILL"])
@pytest.mark.parametrize("dpr", [1, 2])
def test_dense_overstroke_preserves_paint_order_and_group_opacity(browser, tmp_path, order, dpr):
    def draw(c):
        c.markers(
            np.full(1001, 45.0), np.zeros(1001),
            MarkerStyle(stroke="red", stroke_width=8, fill="blue"),
            sizes=[2.0, 2.0] + [0.0] * 999,
        )
        zorder, child = c.layout.axes.elements[-1]
        child = type(child)(
            child.x, child.y, child.sizes, child.colors, child.opacity_values,
            child.symbol, gid=child.id, dense=True,
            attrs={**child.attrs, "stroke-opacity": 0.5, "fill-opacity": 0.6,
                   "paint-order": order},
        )
        c.layout.axes.elements[-1] = (zorder, Group(attrs={"opacity": 0.5}, children=[child]))

    svg, html, _ = _render_pair(tmp_path, "overstroke-opacity", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400}, device_scale_factor=dpr)
    _open_rendered(page, svg)
    box = _element_box(page, "circle")
    center = {"x": box["x"] + box["w"] / 2, "y": box["y"] + box["h"] / 2}
    native = _pixel_at(page, center)
    _open_rendered(page, html)
    actual = _pixel_at(page, center)
    page.close()
    assert _close(actual, native), f"{order} DPR{dpr}: {actual} != {native}"


@pytest.mark.parametrize("stroke", ["red", None])
def test_dense_fixed_pixel_circle_survives_high_magnification(browser, tmp_path, stroke):
    def draw(c):
        c.markers(
            np.full(1001, 45.0), np.zeros(1001),
            MarkerStyle(stroke=stroke, stroke_width=8, fill="blue"),
            sizes=[6.0] + [0.0] * 1000,
        )

    svg, html, _ = _render_pair(tmp_path, "zoom-fixed-circle", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400})
    _open_rendered(page, svg)
    box = _element_box(page, "circle")
    native = _pixel_at(page, {"x": box["x"] + box["w"] / 2,
                              "y": box["y"] + box["h"] / 2})
    _open_rendered(page, html)
    position = page.evaluate("""async () => {
      const gd = document.getElementById('starplot-chart');
      const spec = gd._starplotNativePlan.leaves.find(
        leaf => leaf.spec && leaf.spec.kind === 'markers-dense').spec;
      const x = spec.x[0], y = spec.y[0];
      const hx = gd._fullLayout.xaxis._length / 400000;
      const hy = gd._fullLayout.yaxis._length / 400000;
      await Plotly.relayout(gd, {'xaxis.range':[x-hx,x+hx],
                                'yaxis.range':[y-hy,y+hy]});
      return [x,y];
    }""")
    actual = _pixel_at(page, _client_point(page, *position))
    page.close()
    assert _close(actual, native), f"fixed-size circle vanished on zoom: {actual} != {native}"


@pytest.mark.parametrize("dpr", [1, 2])
def test_dense_mixed_size_annulus_matches_native(browser, tmp_path, dpr):
    def draw(c):
        c.markers(
            np.array([30.0, 70.0] + [45.0] * 999), np.zeros(1001),
            MarkerStyle(stroke="rgba(255,0,0,0.5)", stroke_width=8, fill="blue"),
            sizes=[2.0, 18.0] + [0.0] * 999,
        )

    svg, html, _ = _render_pair(tmp_path, "mixed-annulus", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400}, device_scale_factor=dpr)
    _open_rendered(page, svg)
    points = []
    for index, offsets in ((0, (0, 3)), (1, (0, 7, 12))):
        box = _element_box(page, "circle", index)
        points.extend({"x": box["x"] + box["w"] / 2 + offset,
                       "y": box["y"] + box["h"] / 2} for offset in offsets)
    expected = [_pixel_at(page, point) for point in points]
    _open_rendered(page, html)
    assert page.evaluate("""() => document.getElementById('starplot-chart')
      ._starplotNativeState.leaves.some(item => item.plan && item.plan.some(
        chunk => chunk.rows.includes(0) && chunk.rows.includes(1)))"""), "must exercise mixed-size chunk"
    actual = [_pixel_at(page, point) for point in points]
    page.close()
    assert all(_close(a, b) for a, b in zip(actual, expected)), (actual, expected)


@pytest.mark.parametrize("dpr", [1, 2])
def test_medium_translucent_circle_flux_matches_native_after_pan(browser, tmp_path, dpr):
    """Faint stars must retain stroke flux in the medium-sized catalog path."""
    # Diverse subpixel phases, away from the other 1,250 visible markers.
    probe_x = np.array([43.17, 55.31, 68.73, 43.61, 55.89, 68.23])
    probe_y = np.array([-17.23, -16.79, -17.41, 13.37, 13.83, 13.19])
    xx, yy = np.meshgrid(np.linspace(15.0, 26.0, 50), np.linspace(-25.0, 25.0, 25))
    xs = np.r_[probe_x, xx.ravel()]
    ys = np.r_[probe_y, yy.ravel()]

    def draw(c):
        c.markers(
            xs, ys,
            MarkerStyle(stroke="black", stroke_width=1 / c.scale,
                        fill="black", opacity=0.8),
            sizes=np.full(len(xs), np.sqrt(2.0)),
            opacity_values=np.ones(len(xs)),
            metadata=[{"object_id": f"star:{i}"} for i in range(len(xs))],
        )

    svg, html, to_display = _render_pair(tmp_path, "medium-alpha-circles", draw)
    page = browser.new_page(viewport={"width": 600, "height": 400}, device_scale_factor=dpr)

    def measurements(image, point):
        # Integrate contrast rather than sample one pixel: antialiasing can
        # redistribute intensity between neighbours at different subpixel phases.
        center = np.array([point["x"], point["y"]]) * dpr
        x, y = np.floor(center).astype(int)
        radius = 4 * dpr
        patch = image[y-radius:y+radius+1, x-radius:x+radius+1]
        assert patch.shape == (2 * radius + 1, 2 * radius + 1, 3)
        weights = 255.0 - patch.mean(axis=2)
        assert np.all(weights[[0, -1], :] == 0) and np.all(weights[:, [0, -1]] == 0), (
            "probe must be isolated against white background"
        )
        flux = weights.sum()
        assert flux > 0
        yy, xx = np.indices(weights.shape)
        centroid = np.array([(weights * xx).sum(), (weights * yy).sum()]) / flux
        centroid = (centroid + [x-radius+0.5, y-radius+0.5]) / dpr
        # Equivalent diameter at a consistent contrast threshold.
        diameter = 2 * np.sqrt(np.count_nonzero(weights > 80) / np.pi) / dpr
        return flux, centroid, diameter

    def screenshot():
        return np.asarray(Image.open(io.BytesIO(page.screenshot())).convert("RGB"))

    try:
        _open_rendered(page, svg)
        assert page.locator("circle").count() == len(xs)
        centers = []
        for index in range(len(probe_x)):
            box = _element_box(page, "circle", index)
            assert box["w"] == pytest.approx(np.sqrt(2.0), abs=0.01)
            centers.append({"x": box["x"] + box["w"] / 2, "y": box["y"] + box["h"] / 2})
        source = screenshot()
        expected = [measurements(source, point) for point in centers]

        _open_rendered(page, html)
        left, top = page.evaluate("""() => {
          const gd = document.getElementById('starplot-chart');
          window.received = [];
          for (const kind of ['hover', 'click']) gd.on('plotly_'+kind, event => {
              for (const p of event.points) window.received.push([kind, p.customdata[0]]);
          });
          return [gd._fullLayout.xaxis.range[0], gd._fullLayout.yaxis.range[1]];
        }""")
        positions = [(left + dx, top - dy)
                     for dx, dy in (to_display(x, y) for x, y in zip(probe_x, probe_y))]
        initial = [_client_point(page, *position) for position in positions]
        for actual, native in zip(initial, centers):
            assert np.linalg.norm([actual["x"] - native["x"], actual["y"] - native["y"]]) <= 1

        for mode in ("initial", "pan"):
            if mode == "pan":
                drag = page.locator(".nsewdrag").bounding_box()
                assert drag is not None
                ox = round(drag["x"] + drag["width"] * 0.5)
                oy = round(drag["y"] + drag["height"] * 0.5)
                page.mouse.move(ox, oy)
                page.mouse.down()
                page.mouse.move(ox + 8, oy, steps=6)
                page.mouse.up()
                page.wait_for_function("""([x, before]) => {
                  const xa = document.getElementById('starplot-chart')._fullLayout.xaxis;
                  return xa._offset + xa.l2p(x) > before + 5;
                }""", arg=[float(positions[0][0]), initial[0]["x"]])
            page.mouse.move(1, 1)
            page.wait_for_timeout(350)
            rendered = screenshot()
            points = [_client_point(page, *position) for position in positions]
            for i, point in enumerate(points):
                flux, centroid, diameter = measurements(rendered, point)
                source_flux, source_centroid, source_diameter = expected[i]
                translation = np.array([point["x"] - initial[i]["x"], point["y"] - initial[i]["y"]])
                if mode == "pan":
                    assert translation == pytest.approx([8, 0], abs=0.5)
                # The former compound-path rasterizer lost almost half the
                # DPR1 flux on this style; allow only phase/AA rounding error.
                assert flux / source_flux == pytest.approx(1, abs=0.12), (mode, dpr, i, flux, source_flux)
                assert np.linalg.norm(centroid - source_centroid - translation) <= 1
                assert abs(diameter - source_diameter) <= 1

            page.evaluate("window.received.length = 0")
            page.mouse.move(points[0]["x"], points[0]["y"])
            page.wait_for_timeout(150)
            page.mouse.click(points[0]["x"], points[0]["y"])
            page.wait_for_timeout(150)
            assert {tuple(event) for event in page.evaluate("window.received")} == {
                ("hover", "star:0"), ("click", "star:0")
            }
    finally:
        page.close()


@pytest.mark.parametrize("dpr", [1, 2])
def test_catalog_atlas_retains_overlap_group_and_navigation(browser, tmp_path, dpr):
    def draw(c):
        count = 100_002
        xx, yy = np.meshgrid(np.linspace(12, 30, 400), np.linspace(-30, 30, 250))
        x = np.r_[xx.ravel(), 45.0, 45.0]
        y = np.r_[yy.ravel(), 0.0, 0.0]
        sizes = np.full(count, 0.45)
        sizes[-2:] = 8.0
        colors = np.full(count, "red", dtype="U5")
        colors[-1] = "blue"
        c.markers(
            x,
            y,
            MarkerStyle(stroke="white", stroke_width=0.36),
            sizes=sizes,
            colors=colors,
        )
        zorder, child = c.layout.axes.elements[-1]
        child = type(child)(
            child.x,
            child.y,
            child.sizes,
            child.colors,
            child.opacity_values,
            child.symbol,
            gid=child.id,
            dense=True,
            attrs={**child.attrs, "fill-opacity": 0.6},
        )
        c.layout.axes.elements[-1] = (
            zorder,
            Group(attrs={"opacity": 0.5}, children=[child]),
        )

    svg, html, _ = _render_pair(tmp_path, "catalog-atlas", draw)
    page = browser.new_page(
        viewport={"width": 600, "height": 400}, device_scale_factor=dpr
    )
    _open_rendered(page, svg)
    native = page.locator("circle").last.bounding_box()

    def screen_pixel(x, y):
        image = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
        return image.getpixel((int(x * dpr), int(y * dpr)))

    source_x = native["x"] + native["width"] / 2
    source_y = native["y"] + native["height"] / 2
    expected = screen_pixel(source_x, source_y)
    _open_rendered(page, html)
    for mode in ("initial", "pan", "zoom", "resize"):
        if mode == "resize":
            page.evaluate(
                "Plotly.relayout('starplot-chart', {width: 140, height: 120})"
            )
        elif mode != "initial":
            page.evaluate(
                """async mode => {
              const gd = document.getElementById('starplot-chart');
              const [lo, hi] = gd.layout.xaxis.range;
              await Plotly.relayout(gd, {'xaxis.range': mode === 'pan'
                ? [lo + 2, hi + 2] : [lo - 5, hi + 5]});
            }""",
                mode,
            )
        assert (
            page.locator(".starplot-native-leaf foreignObject canvas").count() == 1
        ), mode
        point = page.evaluate("""() => {
          const item = document.getElementById('starplot-chart')._starplotNativeState.leaves.find(i => i.atlasPaint);
          const spec = item.leaf.spec, row = spec.rows.at(-1), m = item.el.getScreenCTM();
          return [m.a * spec.x[row] + m.e, m.d * spec.y[row] + m.f];
        }""")
        if mode == "initial":
            assert np.linalg.norm(np.asarray(point) - [source_x, source_y]) <= 1
        actual = screen_pixel(*point)
        assert _close(actual, expected), (mode, dpr, actual, expected)
    page.close()


def test_catalog_atlas_low_alpha_overlap_matches_browser_rounding(browser):
    # Chromium's SVG paint target itself rounds to 8 bits after each blend.
    # Check that repeated tiny coverage does not diverge from that behavior.
    adapter = (
        Path(__file__).parents[2]
        / "src/starplot/interactive/assets/plotly-scene-adapter.js"
    )
    page = browser.new_page(viewport={"width": 40, "height": 40})
    try:
        for alpha in (1, 2, 3, 8):
            circles = (
                f'<circle cx="20" cy="20" r="3" fill="white" fill-opacity="{alpha / 255}"/>'
                * 1000
            )
            page.set_content(
                "<style>body{margin:0;background:#000}</style>"
                f'<svg width="40" height="40">{circles}</svg>'
            )
            native = (
                Image.open(io.BytesIO(page.screenshot()))
                .convert("RGB")
                .getpixel((20, 20))
            )
            page.add_script_tag(path=adapter)
            observed = page.evaluate(
                """alpha => {
              const count = 1000;
              const data = new Uint8ClampedArray(4);
              window.StarplotScene._denseAtlasCompose({rows: Array.from({length: count}, (_, i) => i),
                x: new Float64Array(count), y: new Float64Array(count)},
                {phases: 1, dpr: 1, source: new Uint8ClampedArray([alpha, alpha, alpha, alpha]),
                  width: 1, bins: new Uint8Array(count), styles: [{tile: 1, offset: 0, pad: 0}]},
                {width: 1, height: 1, data}, {a: 1, d: 1, e: 0, f: 0}, 0, 0);
              return Math.round(data[0] * data[3] / 255);
            }""",
                alpha,
            )
            assert abs(observed - native[0]) <= 1, (alpha, observed, native)
    finally:
        page.close()
