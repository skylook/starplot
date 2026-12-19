"""Trusted box/lasso gestures on a native HTML chart and its Arrow source."""

import threading
from contextlib import contextmanager

import pytest

pytest.importorskip("playwright.sync_api")

from starplot.cli import create_server
from starplot.interactive.canvas import DeferredMarkerBatch
from starplot.interactive.native_walker import compile_composition
from starplot.interactive.web_export import export_scene_html
from starplot.svg import elements as e
from starplot.svg.layout import Composition, RegionPlacement
from tests.test_interactive.test_paint_order_parity import _client_point
from tests.test_interactive.test_paint_order_parity import (
    browser as browser,  # noqa: PLC0414
)


def _scene(dense, shield, surface):
    # Row zero is dropped by marker compaction. Row two is outside the source
    # clip, three is transparent and four sits under the optional late ground.
    stars = DeferredMarkerBatch(
        [86, 75, 12, 96, 127, 149],
        [85, 83, 75, 90, 95, 138],
        [0, 6, 6, 6, 6, 6],
        ["red"] * 6,
        [1, 1, 1, 0, 1, 1],
        "circle",
        gid="stars",
        attrs={"stroke": "none"},
        metadata=[
            {"object_id": f"hip:{i}", "name": f"Star {i}", "ra": i + 0.25}
            for i in range(6)
        ],
        dense=dense,
    )
    clip = e.ClipPath(
        id="window", children=[e.Rectangle(x=30, y=30, width=260, height=180)]
    )
    children = [stars]
    if shield:
        children.append(
            e.Rectangle(x=112, y=80, width=30, height=30, attrs={"fill": "blue"})
        )
    svg = e.SVG(
        width=320,
        height=240,
        children=[
            e.Defs(children=[clip]),
            e.Group(attrs={"clip-path": "url(#window)"}, children=children),
        ],
    )
    return compile_composition(
        Composition(
            svg,
            {"axes": RegionPlacement(30, 30, 260, 180)},
            native_paint_surface=surface,
        )
    )


@contextmanager
def _url(scene, path, mode):
    if mode == "inline":
        export_scene_html(scene, path, data_mode="inline", library_mode="inline")
        yield path.as_uri()
        return
    export_scene_html(scene, path, data_mode="external", library_mode="directory")
    server = create_server(path.parent, host="127.0.0.1", port=0)
    base = f"http://127.0.0.1:{server.server_address[1]}/"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if mode == "remote":
            export_scene_html(
                scene,
                path,
                data_mode="remote",
                library_mode="inline",
                data_url=base + "stars.scene/manifest.json",
            )
        yield base + path.name
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _drag(page, path, key):
    if key:
        page.keyboard.down(key)
    page.mouse.move(*path[0])
    page.mouse.down()
    for point in path[1:]:
        page.mouse.move(*point, steps=6)
    page.mouse.up()
    if key:
        page.keyboard.up(key)


@pytest.mark.parametrize(
    ("dense", "shield", "surface", "mode"),
    [
        (False, False, None, "inline"),
        (True, False, None, "external"),
        (False, True, None, "remote"),
        (True, True, "unified-leaf", "inline"),
    ],
)
def test_native_selection_uses_actual_source_rows(
    browser, tmp_path, dense, shield, surface, mode
):
    scene = _scene(dense, shield, surface)
    page = browser.new_page(viewport={"width": 500, "height": 400})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        with _url(scene, tmp_path / "stars.html", mode) as url:
            page.goto(url)
            page.wait_for_function(
                "document.body.dataset.starplotRendered || document.body.dataset.starplotError"
            )
            assert page.evaluate("document.body.dataset.starplotError") is None
            page.evaluate("""() => {
                const gd = window.chart = document.getElementById('starplot-chart');
                window.clicks = window.cleared = 0;
                window.received = [];
                gd.on('plotly_click', () => clicks++);
                gd.on('plotly_deselect', () => cleared++);
                gd.on('plotly_selected', event => received.push({
                    trusted: event.event.isTrusted, shape: event.range ? 'box' : 'lasso',
                    rows: event.points.map(point => [point.starplotSourceRow,
                        Object.fromEntries(point.starplotFields.map((k, i) => [k, point.customdata[i]]))]),
                }));
            }""")
            initial = _client_point(page, 75, 240 - 83)
            _drag(page, [(5, 55), (172, 161)], "Shift")
            assert not errors
            observed = page.evaluate("received")
            assert len(observed) == 1
            assert observed[0]["trusted"] and observed[0]["shape"] == "box"
            assert observed[0]["rows"] == [
                [i, {"object_id": f"hip:{i}", "name": f"Star {i}", "ra": i + 0.25}]
                for i in ([1, 5] if shield else [1, 4, 5])
            ]
            assert page.evaluate("clicks") == 0
            assert _client_point(page, 75, 240 - 83) == initial
            assert page.locator(".starplot-selection").count() == 1
            page.keyboard.press("Escape")
            assert page.locator(".starplot-selection").count() == 0
            assert page.evaluate("cleared") == 1
            _drag(page, [(175, 160), (205, 172)], None)
            page.wait_for_function("chart._fullLayout.xaxis.range[0] < 10")
            moved = _client_point(page, 75, 240 - 83)
            assert moved["x"] == pytest.approx(initial["x"] + 30, abs=1)
            # The concave selection excludes the other visible centers
            # even though their coordinates lie inside its bounding box.
            x, y = moved["x"], moved["y"]
            _drag(
                page,
                [
                    (x - 10, y - 10),
                    (x + 82, y - 10),
                    (x + 82, y + 5),
                    (x + 8, y + 5),
                    (x + 8, y + 70),
                    (x - 10, y + 70),
                    (x - 10, y - 10),
                ],
                "Alt",
            )
            assert not errors
            assert page.evaluate("received[1]") == {
                "trusted": True,
                "shape": "lasso",
                "rows": [[1, {"object_id": "hip:1", "name": "Star 1", "ra": 1.25}]],
            }
            page.mouse.move(165, 109)
            page.mouse.wheel(0, -140)
            page.wait_for_function(
                "chart._fullLayout.xaxis.range[1] - chart._fullLayout.xaxis.range[0] < 255 && cleared === 2"
            )
            page.evaluate("() => Plotly.relayout(chart, {width: 460, height: 290})")
            zoomed = _client_point(page, 149, 240 - 138)
            x, y = zoomed["x"], zoomed["y"]
            _drag(page, [(x - 6, y - 6), (x + 6, y + 6)], "Shift")
            assert page.evaluate("received[2]") == {
                "trusted": True,
                "shape": "box",
                "rows": [[5, {"object_id": "hip:5", "name": "Star 5", "ra": 5.25}]],
            }
            page.mouse.move(x - 6, y - 6)
            page.keyboard.down("Shift")
            page.mouse.down()
            page.mouse.move(x, y)
            page.keyboard.press("Escape")
            page.mouse.up()
            page.keyboard.up("Shift")
            assert page.evaluate("received.length") == 3
            assert not errors
            assert page.evaluate("clicks") == 0
    finally:
        page.close()
