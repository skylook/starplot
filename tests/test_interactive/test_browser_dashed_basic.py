"""Small public dashed-marker HTML/control and browser identity evidence."""

import json
import logging
import shutil
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageChops

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Error as PlaywrightError

from starplot.cli import create_server
from starplot.interactive import InteractiveMapPlot
from starplot.interactive.canvas import RecordingCanvas
from starplot.interactive.web_export import DataMode, LibraryMode, export_scene_html
from starplot.projections import CoordinateReferenceSystem, Orthographic, PlateCarree
from starplot.styles import GradientStyle, MarkerStyle, ObjectStyle, PlotStyle
from starplot.svg.canvas import Canvas


def _launch(playwright):
    chrome = shutil.which("google-chrome") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    try:
        return playwright.chromium.launch(headless=True)
    except PlaywrightError:
        return playwright.chromium.launch(executable_path=chrome, headless=True)


@pytest.mark.parametrize(
    "name,symbol,stroke_width,dash,cap,position,gradient,curved_clip",
    [
        ("circle-wide-square-cap", "circle", 120, (13, 7, 3), "square", 45.0, False, False),
        ("square-fractional-round-cap", "square", 40, (0, 7), "round", 90.1, False, True),
        ("circle-asymmetric-gradient", "circle", 2, (13, 7, 3), "butt", 45.0, True, False),
    ],
)
def test_public_dashed_basic_product_browser_control(
    name, symbol, stroke_width, dash, cap, position, gradient, curved_clip
):
    from playwright.sync_api import sync_playwright

    style = MarkerStyle(
        symbol=symbol, size=40, fill="#ee4444", stroke="#2244aa",
        stroke_width=stroke_width, dash_array=dash, dash_capstyle=cap,
    )
    paint = GradientStyle(
        type="linear", stops=((0.0, "#ff0000"), (1.0, "#0000ff")),
    ) if gradient else "#ee4444"
    def draw(target, metadata=None):
        target.markers(
            np.array([position]), np.array([0.0 if curved_clip else 0.543]), style,
            gid="dashed-public", sizes=[40.0], colors=[paint],
            opacity_values=[0.7], metadata=metadata,
        )

    canvas_args = {
        "resolution": 512,
        "projection": Orthographic() if curved_clip else PlateCarree(),
        "bounds": ([0.0000001, -90, 359.999999, 90] if curved_clip
                   else [10, -40, 80, 40]),
        "style": PlotStyle(),
        "crs": CoordinateReferenceSystem.WNU,
        "logger": logging.getLogger(__name__),
    }
    native = Canvas(**canvas_args)
    captured = RecordingCanvas(**canvas_args)
    draw(native)
    draw(captured, [{"name": "tagged-basic", "object_id": "basic-0"}])
    scene = captured.compile_scene()
    source = native.render()
    root = Path("/tmp/starplot-dashed-direct-basic-product-20261011") / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "control.svg").write_text(source)
    exported = export_scene_html(
        scene, root / "scene.html", data_mode=DataMode.EXTERNAL,
        library_mode=LibraryMode.DIRECTORY,
    )
    assert exported.html_path.exists()
    server = create_server(Path(root), host="127.0.0.1", port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                facts = {"chrome": browser.version, "case": name}
                for dpr in (1, 2):
                    page = browser.new_page(viewport={"width": 900, "height": 700}, device_scale_factor=dpr)
                    page.goto(f"http://127.0.0.1:{server.server_address[1]}/scene.html", wait_until="load")
                    page.wait_for_function(
                        "() => document.body.dataset.starplotRendered === 'true'"
                        " || document.body.dataset.starplotError !== undefined",
                        timeout=120_000,
                    )
                    page.wait_for_load_state("networkidle")
                    assert page.evaluate("() => document.body.dataset.starplotError") is None
                    fact = page.evaluate("""() => {
                      const gd = document.getElementById('starplot-chart');
                      const glyph = gd.querySelector('.starplot-native-leaf circle, .starplot-native-leaf rect');
                      const pick = gd.data.find((trace) => trace.meta && trace.meta.starplot_source_rows);
                      return {
                        tag: glyph && glyph.tagName.toLowerCase(),
                        box: glyph && glyph.getBoundingClientRect().toJSON(),
                        dash: glyph && glyph.getAttribute('stroke-dasharray'),
                            fill: glyph && glyph.getAttribute('fill'),
                        cap: glyph && glyph.getAttribute('stroke-linecap'),
                        rows: pick && Array.from(pick.meta.starplot_source_rows),
                        leafCount: gd.querySelectorAll('.starplot-native-leaf').length,
                            glyphAncestors: glyph ? (() => {
                              const chain = [];
                              for (let element = glyph; element && chain.length < 6;
                                element = element.parentElement) {
                                const style = getComputedStyle(element);
                                chain.push({ tag: element.tagName, cls: element.getAttribute('class'),
                                  clip: element.getAttribute('clip-path'),
                                  transform: element.getAttribute('transform'),
                                  opacity: style.opacity, display: style.display,
                                  visibility: style.visibility, fill: style.fill,
                                  fillOpacity: style.fillOpacity });
                              }
                              return chain;
                            })() : [],
                            clipFacts: glyph?.closest('[clip-path]') ? (() => {
                              const leaf = glyph.closest('[clip-path]');
                              const clip = document.querySelector(
                                leaf.getAttribute('clip-path').slice(4, -1),
                              );
                              const path = clip?.firstElementChild;
                              const axes = gd.querySelector('.subplot.xy .xy');
                              const clipBox = path?.getBBox();
                              const leafBox = leaf.getBBox();
                              return {
                                clipId: clip?.id,
                                clipElement: path?.tagName,
                                clipBox: clipBox && { x: clipBox.x, y: clipBox.y,
                                  width: clipBox.width, height: clipBox.height },
                                leafBox: { x: leafBox.x, y: leafBox.y,
                                  width: leafBox.width, height: leafBox.height },
                                leafTransform: leaf.getAttribute('transform'),
                                axesTransform: axes?.getAttribute('transform'),
                                axesClip: axes?.getAttribute('clip-path'),
                                markerAttributes: glyph?.outerHTML,
                              };
                            })() : null,
                            definitions: [...gd.querySelectorAll('svg.main-svg defs linearGradient')]
                              .map((def) => ({ id: def.id, transform: def.getAttribute('gradientTransform'),
                                stops: def.querySelectorAll('stop').length })),
                      };
                    }""")
                    assert fact["tag"] == ("circle" if symbol == "circle" else "rect")
                    assert fact["rows"] == [0]
                    assert fact["cap"] == cap
                    if gradient:
                        assert "basic-" in fact["fill"]
                        assert len(fact["definitions"]) == 2
                        basic_def = next(item for item in fact["definitions"] if "basic-" in item["id"])
                        y_up_def = next(item for item in fact["definitions"] if "basic-" not in item["id"])
                        assert basic_def["transform"] is None
                        assert y_up_def["transform"] == "matrix(1 0 0 -1 0 1)"
                        assert basic_def["stops"] == y_up_def["stops"] == 2
                    # Capture the real grid-resolved event payloads. The paint
                    # SVG stays pointer-inert; identity must come from the
                    # retained source-row map on the shared pick trace.
                    page.evaluate("""() => {
                      const gd = document.getElementById('starplot-chart');
                      window.__dashedEvents = { hover: [], click: [] };
                      window.__dashedPointer = null;
                          window.__dashedDomEvents = [];
                          window.__dashedPlotEvents = [];
                          gd.on('plotly_relayout', event => {
                            window.__dashedPlotEvents.push({
                              type: 'relayout', event,
                              x: [...gd._fullLayout.xaxis.range],
                              y: [...gd._fullLayout.yaxis.range],
                            });
                          });
                          gd.on('plotly_doubleclick', event => {
                            window.__dashedPlotEvents.push({ type: 'doubleclick', event });
                          });
                          for (const type of ['pointerdown', 'mousedown', 'mouseup', 'click']) {
                            document.addEventListener(type, event => {
                              window.__dashedDomEvents.push({
                                type, trusted: event.isTrusted,
                                x: event.clientX, y: event.clientY,
                                target: event.target && {
                                  tag: event.target.tagName,
                                  cls: event.target.getAttribute('class'),
                                },
                              });
                              if (window.__dashedDomEvents.length > 40) {
                                window.__dashedDomEvents.shift();
                              }
                            }, true);
                          }
                      document.addEventListener('pointermove', event => {
                        window.__dashedPointer = { x: event.clientX, y: event.clientY };
                      });
                      for (const kind of ['hover', 'click']) {
                        gd.on(`plotly_${kind}`, (event) => {
                          const point = event.points && event.points[0];
                          window.__dashedEvents[kind].push(point ? {
                            customdata: point.customdata,
                            text: point.text,
                            pointIndex: point.pointIndex,
                            layer: point.data && point.data.meta.starplot_layer_id,
                          } : null);
                        });
                      }
                    }""")
                    if dpr == 1:
                        def move_and_assert_identity(phase, point_override=None, page=page):
                            box = page.locator(
                                ".starplot-native-leaf circle, .starplot-native-leaf rect"
                            ).first.bounding_box()
                            assert box is not None, f"{phase}: dashed glyph missing"
                            point = point_override or (
                                box["x"] + box["width"] / 2,
                                box["y"] + box["height"] / 2,
                            )
                            before = page.evaluate(
                                "() => window.__dashedEvents.hover.length"
                            )
                            page.mouse.move(*point)
                            try:
                                page.wait_for_function(
                                    f"() => window.__dashedEvents.hover.length > {before}",
                                    timeout=10_000,
                                )
                            except PlaywrightError as error:
                                state = page.evaluate("""() => {
                                  const gd = document.getElementById('starplot-chart');
                                  const glyph = gd.querySelector('.starplot-native-leaf circle, .starplot-native-leaf rect');
                                  return {
                                    events: window.__dashedEvents,
                                    domEvents: window.__dashedDomEvents.slice(-20),
                                    plotEvents: window.__dashedPlotEvents.slice(-20),
                                    pointer: window.__dashedPointer,
                                    glyph: glyph?.getBoundingClientRect().toJSON(),
                                    ranges: {
                                      x: [...gd._fullLayout.xaxis.range],
                                      y: [...gd._fullLayout.yaxis.range],
                                    },
                                  };
                                }""")
                                raise AssertionError(
                                    f"{phase}: hover did not arrive; current browser state: {state}"
                                ) from error
                            hover = page.evaluate(
                                "() => window.__dashedEvents.hover.at(-1)"
                            )
                            assert hover and "basic-0" in str(hover["customdata"]), (
                                f"{phase}: hover lost business identity: {hover}"
                            )
                            if phase not in {"initial", "zoom", "pan"}:
                                # Preserve the later redraw/clip gesture check;
                                # navigation clicks use the direct user gesture.
                                away = page.evaluate("""({ x, y }) => {
                                  const gd = document.getElementById('starplot-chart');
                                  const glyph = gd.querySelector(
                                    '.starplot-native-leaf circle, .starplot-native-leaf rect');
                                  const box = glyph.getBoundingClientRect();
                                  const chart = gd.getBoundingClientRect();
                                  const stroke = Number(glyph.getAttribute('stroke-width') || 0);
                                  const radius = glyph.tagName.toLowerCase() === 'circle'
                                    ? Number(glyph.getAttribute('r'))
                                    : Math.hypot(box.width / 2, box.height / 2);
                                  const squareCap = glyph.tagName.toLowerCase() === 'circle'
                                    && glyph.getAttribute('stroke-linecap') === 'square';
                                  const pickExtent = squareCap
                                    ? Math.hypot(radius + stroke / 2, stroke / 2)
                                    : radius + stroke / 2;
                                  const distance = pickExtent + 20;
                                  const candidates = [
                                    { x: x + distance, y }, { x: x - distance, y },
                                    { x, y: y + distance }, { x, y: y - distance },
                                  ];
                                  return candidates.find(candidate => candidate.x > chart.left + 4
                                    && candidate.x < chart.right - 4 && candidate.y > chart.top + 4
                                    && candidate.y < chart.bottom - 4);
                                }""", {"x": point[0], "y": point[1]})
                                assert away is not None, f"{phase}: no off-glyph point inside chart"
                                hover_count = page.evaluate(
                                    "() => window.__dashedEvents.hover.length"
                                )
                                page.mouse.move(away["x"], away["y"])
                                page.wait_for_timeout(50)
                                page.mouse.move(*point)
                                page.wait_for_function(
                                    f"() => window.__dashedEvents.hover.length > {hover_count}",
                                    timeout=10_000,
                                )
                            before = page.evaluate(
                                "() => window.__dashedEvents.click.length"
                            )
                            click_started = time.perf_counter()
                            page.mouse.click(*point)
                            try:
                                page.wait_for_function(
                                    f"() => window.__dashedEvents.click.length > {before}",
                                    timeout=10_000,
                                )
                            except PlaywrightError as error:
                                state = page.evaluate("""point => {
                                  const gd = document.getElementById('starplot-chart');
                                  const glyph = gd.querySelector('.starplot-native-leaf circle, .starplot-native-leaf rect');
                                  const atPoint = document.elementFromPoint(point.x, point.y);
                                  const picker = gd._starplotGridPick;
                                  return {
                                    events: window.__dashedEvents,
                                    pointer: window.__dashedPointer,
                                    target: atPoint && { tag: atPoint.tagName, cls: atPoint.getAttribute('class') },
                                    glyph: glyph?.getBoundingClientRect().toJSON(),
                                    ranges: {
                                      x: [...gd._fullLayout.xaxis.range],
                                      y: [...gd._fullLayout.yaxis.range],
                                    },
                                    grid: picker && {
                                      emitted: picker.emitted,
                                      nativeHover: picker.nativeHover,
                                      entries: picker.entries.map(entry => ({
                                        layerId: entry.layerId,
                                        curveNumber: entry.curveNumber,
                                        rows: entry.rows.length,
                                        warm: Boolean(entry.grid),
                                        lineWidth: entry.lineWidth,
                                        maxRadiusPx: entry.maxRadiusPx,
                                      })),
                                      warm: picker.warmedAt !== null,
                                      clickSeen: picker.clickSeen && {
                                        type: picker.clickSeen.type,
                                        x: picker.clickSeen.clientX,
                                        y: picker.clickSeen.clientY,
                                      },
                                    },
                                  };
                                }""", {"x": point[0], "y": point[1]})
                                diagnostic = {
                                    "phase": phase,
                                    "error": str(error),
                                    "elapsed_seconds": time.perf_counter() - click_started,
                                    "before_click_count": before,
                                    "state": state,
                                }
                                (root / f"{phase}-click-timeout.json").write_text(
                                    json.dumps(diagnostic, indent=2)
                                )
                                raise AssertionError(
                                    f"{phase}: click did not arrive; saved browser state: "
                                    f"{diagnostic}"
                                ) from error
                            click = page.evaluate(
                                "() => window.__dashedEvents.click.at(-1)"
                            )
                            assert click and "basic-0" in str(click["customdata"]), (
                                f"{phase}: click lost business identity: {click}"
                            )
                            assert hover["layer"] == click["layer"]
                            return {
                                "client_point": point,
                                "hover": hover,
                                "click": click,
                                "pointer": page.evaluate("() => window.__dashedPointer"),
                                "ranges": page.evaluate("""() => {
                                  const gd = document.getElementById('starplot-chart');
                                  return {
                                    x: [...gd._fullLayout.xaxis.range],
                                    y: [...gd._fullLayout.yaxis.range],
                                  };
                                }"""),
                            }

                        if curved_clip:
                            clip_state = page.evaluate("""() => {
                              const gd = document.getElementById('starplot-chart');
                              const glyph = gd.querySelector('.starplot-native-leaf rect');
                              const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                              const rect = gd.getBoundingClientRect();
                              const center = {
                                x: rect.left + xa._offset + xa._length / 2,
                                y: rect.top + ya._offset + ya._length / 2,
                              };
                              const box = glyph.getBoundingClientRect();
                              const dx = box.x + box.width / 2 - center.x;
                              const dy = box.y + box.height / 2 - center.y;
                              const distance = Math.hypot(dx, dy);
                              const radius = Math.min(xa._length, ya._length) / 2;
                              return {
                                clipped: Boolean(glyph && glyph.closest('[clip-path]')),
                                visiblePoint: {
                                  x: center.x + dx / distance * (radius - 2),
                                  y: center.y + dy / distance * (radius - 2),
                                },
                                corner: {
                                  x: rect.left + xa._offset + 3,
                                  y: rect.top + ya._offset + 3,
                                },
                              };
                            }""")
                            assert clip_state["clipped"], "orthographic marker needs curved clip"
                            move_and_assert_identity("clipped-visible", (
                                clip_state["visiblePoint"]["x"],
                                clip_state["visiblePoint"]["y"],
                            ))
                            before = page.evaluate(
                                "() => window.__dashedEvents.hover.length"
                            )
                            page.mouse.move(clip_state["corner"]["x"], clip_state["corner"]["y"])
                            page.wait_for_timeout(400)
                            assert page.evaluate(
                                "() => window.__dashedEvents.hover.length"
                            ) == before, "pointer outside curved clip must stay silent"
                        else:
                            move_and_assert_identity("initial")
                        if symbol == "circle" and cap == "square":
                            cap_tip = page.evaluate("""() => {
                              const glyph = document.querySelector('.starplot-native-leaf circle');
                              const box = glyph.getBoundingClientRect();
                              const centerX = box.x + box.width / 2;
                              const centerY = box.y + box.height / 2;
                              const r = Number(glyph.getAttribute('r'));
                              const width = Number(glyph.getAttribute('stroke-width'));
                              const angle = 13 / r;
                              const normal = { x: Math.cos(angle), y: Math.sin(angle) };
                              const tangent = { x: -Math.sin(angle), y: Math.cos(angle) };
                              return {
                                x: centerX + r * normal.x + width / 2 * (normal.x + tangent.x),
                                y: centerY + r * normal.y + width / 2 * (normal.y + tangent.y),
                                centerX, centerY,
                              };
                            }""")
                            assert ((cap_tip["x"] - cap_tip["centerX"]) ** 2
                                    + (cap_tip["y"] - cap_tip["centerY"]) ** 2) ** 0.5 > 80
                            before = page.evaluate("() => window.__dashedEvents.hover.length")
                            page.mouse.move(cap_tip["x"], cap_tip["y"])
                            page.wait_for_function(
                                f"() => window.__dashedEvents.hover.length > {before}",
                                timeout=10_000,
                            )
                            cap_hover = page.evaluate(
                                "() => window.__dashedEvents.hover.at(-1)"
                            )
                            assert "basic-0" in str(cap_hover["customdata"]), (
                                f"square-cap tip should resolve its owner: {cap_hover}"
                            )
                        if not curved_clip:
                            initial_range = page.evaluate("""() => {
                              const gd = document.getElementById('starplot-chart');
                              return {
                                x: [...gd._fullLayout.xaxis.range],
                                y: [...gd._fullLayout.yaxis.range],
                              };
                            }""")
                            page.evaluate("""() => {
                              const gd = document.getElementById('starplot-chart');
                              const pick = gd.data.find((trace) => trace.meta && trace.meta.starplot_source_rows);
                              const x = pick.x[0], y = pick.y[0];
                              const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                              const dx = (xa.range[1] - xa.range[0]) / 8;
                              const dy = (ya.range[1] - ya.range[0]) / 8;
                              return Plotly.relayout(gd, {
                                'xaxis.range': [x - dx, x + dx],
                                'yaxis.range': [y - dy, y + dy],
                              });
                            }""")
                            page.wait_for_timeout(250)
                            zoom_identity = move_and_assert_identity("zoom")
                            page.evaluate("""() => {
                              const gd = document.getElementById('starplot-chart');
                              const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                              const dx = (xa.range[1] - xa.range[0]) / 20;
                              const dy = (ya.range[1] - ya.range[0]) / 20;
                              return Plotly.relayout(gd, {
                                'xaxis.range': [xa.range[0] + dx, xa.range[1] + dx],
                                'yaxis.range': [ya.range[0] - dy, ya.range[1] - dy],
                              });
                            }""")
                            page.wait_for_timeout(250)
                            pan_identity = move_and_assert_identity("pan")
                        # Plotly.react is the normal axis/subplot redraw path.
                        # It may retain the existing SVG subtree, but must not
                        # duplicate the native leaf, gradient refs, or handlers.
                            page.evaluate("""() => {
                              const gd = document.getElementById('starplot-chart');
                              return Plotly.react(gd, gd.data, gd.layout);
                            }""")
                            page.wait_for_timeout(250)
                            assert page.locator(
                                ".starplot-native-leaf circle, .starplot-native-leaf rect"
                            ).count() == 1
                        if gradient:
                            assert page.locator(
                                "svg.main-svg defs linearGradient"
                            ).count() == 2
                            redraw_identity = move_and_assert_identity("redraw")
                            page.evaluate("""ranges => Plotly.relayout(
                              document.getElementById('starplot-chart'), {
                                'xaxis.range': ranges.x, 'yaxis.range': ranges.y,
                              })""", initial_range)
                            page.wait_for_timeout(250)
                            move_and_assert_identity("reset")
                            page.set_viewport_size({"width": 920, "height": 720})
                            page.wait_for_timeout(250)
                            move_and_assert_identity("resize")
                            fact["navigation_identity"] = {
                                "zoom": zoom_identity,
                                "pan": pan_identity,
                                "redraw": redraw_identity,
                            }
                    if curved_clip:
                        fact["clip_interior_sample"] = page.evaluate("""() => {
                          const gd = document.getElementById('starplot-chart');
                          const glyph = gd.querySelector('.starplot-native-leaf rect');
                          const box = glyph.getBoundingClientRect();
                          const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                          const rect = gd.getBoundingClientRect();
                          const center = {
                            x: rect.left + xa._offset + xa._length / 2,
                            y: rect.top + ya._offset + ya._length / 2,
                          };
                          const dx = box.x + box.width / 2 - center.x;
                          const dy = box.y + box.height / 2 - center.y;
                          const distance = Math.hypot(dx, dy);
                          const radius = Math.min(xa._length, ya._length) / 2;
                          return {
                            x: center.x + dx / distance * (radius - 8),
                            y: center.y + dy / distance * (radius - 8),
                          };
                        }""")
                    page.screenshot(path=str(root / f"product-dpr{dpr}.png"), full_page=True)
                    control = browser.new_page(viewport={"width": 900, "height": 700}, device_scale_factor=dpr)
                    control.set_content(f"<html><body style='margin:0'>{source}</body></html>", wait_until="load")
                    control.evaluate("""target => {
                      const reference = [...document.querySelectorAll('circle, rect')]
                        .find((element) => target.gradient
                          ? element.getAttribute('fill')?.startsWith('url(')
                          : element.getAttribute('fill') === '#ee4444');
                      if (!reference) throw new Error('native scalar control glyph missing');
                      const actual = reference.getBoundingClientRect();
                      const desired = target.box;
                      const dx = desired.x + desired.width / 2 - (actual.x + actual.width / 2);
                      const dy = desired.y + desired.height / 2 - (actual.y + actual.height / 2);
                      const root = reference.ownerSVGElement;
                      root.style.position = 'absolute';
                      root.style.left = `${dx}px`;
                      root.style.top = `${dy}px`;
                    }""", {"box": fact["box"], "gradient": gradient})
                    control.screenshot(path=str(root / f"control-dpr{dpr}.png"), full_page=False)
                    fact["control_box"] = control.evaluate("""() => {
                      const glyph = [...document.querySelectorAll('circle, rect')]
                        .find((element) => element.getAttribute('fill')?.startsWith('url(')
                          || element.getAttribute('fill') === '#ee4444');
                      return glyph && glyph.getBoundingClientRect().toJSON();
                    }""")
                    with Image.open(root / f"product-dpr{dpr}.png") as product_image, Image.open(
                        root / f"control-dpr{dpr}.png"
                    ) as control_image:
                        center_x = (fact["box"]["x"] + fact["box"]["width"] / 2) * dpr
                        center_y = (fact["box"]["y"] + fact["box"]["height"] / 2) * dpr
                        left = max(0, int(center_x - 100 * dpr))
                        top = max(0, int(center_y - 110 * dpr))
                        window = (left, top, left + 200 * dpr, top + 220 * dpr)
                        # Chromium can emit RGBA for the Plotly full-page
                        # screenshot and RGB for the native SVG screenshot.
                        # Normalize modes before pixel comparison while
                        # retaining alpha as a compared channel.
                        product_crop = product_image.convert("RGBA").crop(window)
                        control_crop = control_image.convert("RGBA").crop(window)
                        difference = ImageChops.difference(product_crop, control_crop)
                        rgb_difference = ImageChops.difference(
                            product_crop.convert("RGB"), control_crop.convert("RGB")
                        )
                        alpha_difference = ImageChops.difference(
                            product_crop.getchannel("A"), control_crop.getchannel("A")
                        )
                        product_crop.save(root / f"product-crop-dpr{dpr}.png")
                        control_crop.save(root / f"control-crop-dpr{dpr}.png")
                        # RGB-only diff stays visible on white while the
                        # RGBA comparison and separate alpha mask preserve
                        # transparency mismatches in the recorded counts.
                        rgb_difference.save(root / f"difference-crop-dpr{dpr}.png")
                        alpha_difference.save(root / f"alpha-difference-crop-dpr{dpr}.png")
                        fact["changed_pixels"] = sum(1 for pixel in difference.getdata() if any(pixel))
                        fact["changed_rgb_pixels"] = sum(
                            1 for pixel in rgb_difference.getdata() if any(pixel)
                        )
                        fact["changed_alpha_pixels"] = sum(
                            1 for pixel in alpha_difference.getdata() if pixel
                        )
                        if curved_clip:
                            sample = fact["clip_interior_sample"]
                            sample_xy = (round(sample["x"] * dpr), round(sample["y"] * dpr))
                            product_rgb = product_image.convert("RGB").getpixel(sample_xy)
                            control_rgb = control_image.convert("RGB").getpixel(sample_xy)
                            fact["clip_sample_product_rgb"] = product_rgb
                            fact["clip_sample_control_rgb"] = control_rgb
                            facts[f"dpr{dpr}"] = fact
                            (root / "facts.json").write_text(json.dumps(facts, indent=2))
                            assert product_rgb[2] > product_rgb[0] + 40, (
                                f"clipped direct glyph must paint inside the curved limb: {product_rgb}"
                            )
                            assert control_rgb[2] > control_rgb[0] + 40, (
                                f"native SVG control must paint the same clipped marker: {control_rgb}"
                            )
                    facts[f"dpr{dpr}"] = fact
                    control.close()
                    page.close()
                (root / "facts.json").write_text(json.dumps(facts, indent=2))
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def test_public_stars_dashed_business_identity_survives_navigation(tmp_path):
    """Exercise actual catalog selection and star business IDs in Chromium."""
    from playwright.sync_api import sync_playwright

    from starplot import _
    from starplot.projections import PlateCarree

    selected_hips = (24436, 27989, 25336)  # Rigel, Betelgeuse, Bellatrix.
    style = ObjectStyle(marker=MarkerStyle(
        symbol="circle", size=40, fill="#ee4444", stroke="#2244aa",
        stroke_width=8, dash_array=(13, 7, 3), dash_capstyle="square",
    ))
    plot = InteractiveMapPlot(
        projection=PlateCarree(), ra_min=70, ra_max=95,
        dec_min=-15, dec_max=15, resolution=512,
    )
    plot.stars(
        where=[_.hip.isin(selected_hips)], where_labels=False,
        style=style, size_fn=None, opacity_fn=lambda _star: 0.7,
    )
    scene = plot.compile_scene()
    star_layer = next(layer for layer in scene.layers if layer.id.endswith("scatter"))
    expected_ids = {f"hip:{hip}" for hip in selected_hips}
    assert set(map(str, star_layer.data["object_id"])) == expected_ids
    assert star_layer.data.row_count == 3

    root = tmp_path / "public-stars-dashed"
    root.mkdir()
    export_scene_html(
        scene, root / "scene.html", data_mode=DataMode.INLINE,
        library_mode=LibraryMode.INLINE,
    )
    server = create_server(root, host="127.0.0.1", port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                page = browser.new_page(viewport={"width": 900, "height": 700})
                page.goto(
                    f"http://127.0.0.1:{server.server_address[1]}/scene.html",
                    wait_until="load",
                )
                page.wait_for_function(
                    "() => document.body.dataset.starplotRendered === 'true'"
                    " || document.body.dataset.starplotError !== undefined",
                    timeout=120_000,
                )
                assert page.evaluate("() => document.body.dataset.starplotError") is None
                namespaces = page.evaluate("""async () => {
                  const manifestBytes = Uint8Array.from(atob(
                    document.getElementById('starplot-manifest').textContent,
                  ), value => value.charCodeAt(0));
                  const manifestJson = new TextDecoder('utf-8', { fatal: true })
                    .decode(manifestBytes);
                  const manifest = JSON.parse(manifestJson);
                  const layers = {};
                  for (const [index, layer] of manifest.layers.entries()) {
                    layers[layer.id] = document.getElementById(
                      `starplot-layer-${index}`,
                    ).textContent;
                  }
                  const source = new StarplotScene.InlineSceneSource({
                    manifest, manifestJson, layers,
                  });
                  const second = document.createElement('div');
                  second.id = 'starplot-second-chart';
                  second.style.cssText = 'width:900px;height:700px;position:absolute;left:920px;top:0';
                  document.body.append(second);
                  await StarplotScene.renderScene(second, source);
                  const ids = target => [...target.querySelectorAll('svg.main-svg defs [id]')]
                    .map(element => element.id).sort();
                  const firstIds = ids(document.getElementById('starplot-chart'));
                  const secondIds = ids(second);
                  return {
                    firstIds, secondIds,
                    sharedIds: firstIds.filter(id => secondIds.includes(id)),
                    secondGlyphs: second.querySelectorAll(
                      '.starplot-native-leaf circle',
                    ).length,
                  };
                }""")
                assert namespaces["secondGlyphs"] == 3
                assert namespaces["sharedIds"] == []
                page.evaluate("""() => {
                  const gd = document.getElementById('starplot-chart');
                  window.__starEvents = { hover: [], click: [] };
                  for (const kind of ['hover', 'click']) {
                    gd.on(`plotly_${kind}`, event => {
                      const point = event.points && event.points[0];
                      window.__starEvents[kind].push(point ? point.customdata : null);
                    });
                  }
                }""")
                facts = []
                for phase in ("initial", "zoom", "pan", "reset", "resize", "redraw"):
                    if phase == "zoom":
                        page.evaluate("""() => {
                          const gd = document.getElementById('starplot-chart');
                          const pick = gd.data.find(t => t.meta && t.meta.starplot_source_rows);
                          const x = pick.x[0], y = pick.y[0];
                          return Plotly.relayout(gd, {
                            'xaxis.range': [x - 0.2, x + 0.2],
                            'yaxis.range': [y - 0.2, y + 0.2],
                          });
                        }""")
                    elif phase == "pan":
                        page.evaluate("""() => {
                          const gd = document.getElementById('starplot-chart');
                          const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                          const dx = (xa.range[1] - xa.range[0]) / 10;
                          const dy = (ya.range[1] - ya.range[0]) / 10;
                          return Plotly.relayout(gd, {
                            'xaxis.range': [xa.range[0] + dx, xa.range[1] + dx],
                            'yaxis.range': [ya.range[0] - dy, ya.range[1] - dy],
                          });
                        }""")
                    elif phase == "reset":
                        page.evaluate("""() => Plotly.relayout(
                          document.getElementById('starplot-chart'), {
                            'xaxis.autorange': true, 'yaxis.autorange': true,
                          })""")
                    elif phase == "resize":
                        page.set_viewport_size({"width": 920, "height": 720})
                    elif phase == "redraw":
                        page.evaluate("""() => {
                          const gd = document.getElementById('starplot-chart');
                          return Plotly.react(gd, gd.data, gd.layout);
                        }""")
                    page.wait_for_timeout(350)
                    payload = page.evaluate("""() => {
                      const gd = document.getElementById('starplot-chart');
                      const pick = gd.data.find(t => t.meta
                        && t.meta.starplot_source_rows);
                      const entry = gd._starplotGridPick.entries.find(item =>
                        item.trace && item.trace.meta
                          && item.trace.meta.starplot_layer_id
                            === pick.meta.starplot_layer_id);
                      const idIndex = entry.names.indexOf('object_id');
                      const rect = gd.getBoundingClientRect();
                      return Array.from(pick.x, (_x, index) => ({
                        index,
                        businessId: String(entry.fieldColumns[idIndex][entry.rows[index]]),
                        x: rect.left + gd._fullLayout.xaxis.l2p(pick.x[index])
                          + gd._fullLayout.xaxis._offset,
                        y: rect.top + gd._fullLayout.yaxis.l2p(pick.y[index])
                          + gd._fullLayout.yaxis._offset,
                      }));
                    }""")
                    target = next(
                        item for item in payload
                        if item["businessId"] in expected_ids
                    )
                    # Verify all selected business IDs can be resolved at the
                    # initial view, then one stable star through every redraw.
                    if phase == "initial":
                        targets = [
                            item for item in payload
                            if item["businessId"] in expected_ids
                        ]
                        assert len(targets) == 3
                    else:
                        targets = [target]
                    for item in targets:
                        before = page.evaluate(
                            "() => window.__starEvents.hover.length"
                        )
                        page.mouse.move(item["x"], item["y"])
                        page.wait_for_function(
                            f"() => window.__starEvents.hover.length > {before}",
                            timeout=10_000,
                        )
                        hover = page.evaluate("() => window.__starEvents.hover.at(-1)")
                        assert item["businessId"] in str(hover)
                        before = page.evaluate(
                            "() => window.__starEvents.click.length"
                        )
                        page.mouse.click(item["x"], item["y"])
                        page.wait_for_function(
                            f"() => window.__starEvents.click.length > {before}",
                            timeout=10_000,
                        )
                        click = page.evaluate("() => window.__starEvents.click.at(-1)")
                        assert item["businessId"] in str(click)
                    facts.append({"phase": phase, "ids": len(targets), "rows": len(payload)})
                (root / "facts.json").write_text(json.dumps({
                    "chrome": browser.version,
                    "selected_hips": list(selected_hips),
                    "expected_ids": sorted(expected_ids),
                    "phases": facts,
                    "glyphs": page.locator(".starplot-native-leaf circle").count(),
                    "namespace_isolation": namespaces,
                }, indent=2))
                page.screenshot(path=str(root / "product.png"), full_page=True)
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def test_overlapping_source_order_and_gradient_namespace_isolation(tmp_path):
    """Retain ordered translucent overlap and independent gradient defs per chart."""
    from playwright.sync_api import sync_playwright

    gradient = GradientStyle(
        type="linear", stops=((0.0, "#ff0000"), (1.0, "#0000ff")),
    )
    style = MarkerStyle(
        symbol="circle", size=40, fill="#ffffff", stroke="#2244aa",
        stroke_width=4, dash_array=(13, 7, 3), dash_capstyle="round",
    )
    colors = ("#ff0000", "#0000ff", "#ff0000", gradient)
    positions = np.asarray([45.0, 45.0, 45.0, 58.0])
    declinations = np.zeros(4)
    opacities = np.full(4, 0.5)
    canvas_args = {
        "resolution": 512, "projection": PlateCarree(),
        "bounds": ([10, -40, 80, 40]), "style": PlotStyle(),
        "crs": CoordinateReferenceSystem.WNU,
        "logger": logging.getLogger(__name__),
    }
    native = Canvas(**canvas_args)
    captured = RecordingCanvas(**canvas_args)
    for target in (native, captured):
        target.markers(
            positions, declinations, style, gid="source-order",
            sizes=np.full(4, 40.0), colors=colors,
            opacity_values=opacities,
            metadata=[{"object_id": f"order-{index}"} for index in range(4)],
        )
    source = native.render()
    scene = captured.compile_scene()
    root = tmp_path / "source-order-gradient"
    root.mkdir()
    (root / "control.svg").write_text(source)
    export_scene_html(
        scene, root / "scene.html", data_mode=DataMode.INLINE,
        library_mode=LibraryMode.INLINE,
    )
    server = create_server(root, host="127.0.0.1", port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                page = browser.new_page(viewport={"width": 900, "height": 700}, device_scale_factor=1)
                page.goto(
                    f"http://127.0.0.1:{server.server_address[1]}/scene.html",
                    wait_until="load",
                )
                page.wait_for_function(
                    "() => document.body.dataset.starplotRendered === 'true'"
                    " || document.body.dataset.starplotError !== undefined",
                    timeout=120_000,
                )
                assert page.evaluate("() => document.body.dataset.starplotError") is None
                facts = page.evaluate("""async () => {
                  const manifestBytes = Uint8Array.from(atob(
                    document.getElementById('starplot-manifest').textContent,
                  ), value => value.charCodeAt(0));
                  const manifestJson = new TextDecoder('utf-8', { fatal: true })
                    .decode(manifestBytes);
                  const manifest = JSON.parse(manifestJson);
                  const layers = {};
                  for (const [index, layer] of manifest.layers.entries()) {
                    layers[layer.id] = document.getElementById(
                      `starplot-layer-${index}`,
                    ).textContent;
                  }
                  const source = new StarplotScene.InlineSceneSource({
                    manifest, manifestJson, layers,
                  });
                  const second = document.createElement('div');
                  second.id = 'source-order-second-chart';
                  second.style.cssText = 'width:900px;height:700px;position:absolute;left:920px;top:0';
                  document.body.append(second);
                  await StarplotScene.renderScene(second, source);
                  const summarize = target => {
                    const glyphs = [...target.querySelectorAll('.starplot-native-leaf circle')];
                    const ids = [...target.querySelectorAll('svg.main-svg defs linearGradient')]
                      .map(item => item.id).sort();
                    return {
                      colors: glyphs.map(glyph => glyph.getAttribute('fill')),
                      strokes: glyphs.map(glyph => glyph.getAttribute('stroke')),
                      gradientIds: ids,
                          gradientReferencesResolve: glyphs.flatMap(glyph =>
                            [glyph.getAttribute('fill'), glyph.getAttribute('stroke')])
                            .filter(paint => paint && paint.startsWith('url('))
                            .every(paint => {
                              const match = /^url\\(#(.+)\\)$/.exec(paint);
                              return match && target.querySelector(`#${CSS.escape(match[1])}`);
                            }),
                      box: glyphs[0]?.getBoundingClientRect().toJSON(),
                    };
                  };
                  const first = document.getElementById('starplot-chart');
                  const firstFacts = summarize(first);
                  const secondFacts = summarize(second);
                  const stableBefore = first.querySelectorAll('.starplot-native-leaf circle').length;
                  await Plotly.react(first, first.data, first.layout);
                  await new Promise(resolve => setTimeout(resolve, 250));
                  return {
                    first: firstFacts,
                    second: secondFacts,
                    sharedIds: firstFacts.gradientIds.filter(id =>
                      secondFacts.gradientIds.includes(id)),
                    stableBefore,
                    stableAfter: first.querySelectorAll('.starplot-native-leaf circle').length,
                    gradientsAfterRedraw: first.querySelectorAll(
                      'svg.main-svg defs linearGradient',
                    ).length,
                    center: {
                      x: firstFacts.box.x + firstFacts.box.width / 2,
                      y: firstFacts.box.y + firstFacts.box.height / 2,
                    },
                  };
                }""")
                assert facts["first"]["colors"][:3] == list(colors[:3])
                assert facts["second"]["colors"][:3] == list(colors[:3])
                assert facts["first"]["colors"][3].startswith("url(#")
                assert facts["second"]["colors"][3].startswith("url(#")
                assert facts["first"]["gradientReferencesResolve"]
                assert facts["second"]["gradientReferencesResolve"]
                assert facts["sharedIds"] == []
                assert facts["stableBefore"] == facts["stableAfter"] == 4
                assert facts["gradientsAfterRedraw"] == 2
                page.screenshot(path=str(root / "product-full.png"), full_page=True)

                control = browser.new_page(viewport={"width": 900, "height": 700})
                control.set_content(
                    f"<html><body style='margin:0'>{source}</body></html>",
                    wait_until="load",
                )
                control.evaluate("""desired => {
                  const glyph = [...document.querySelectorAll('circle')]
                    .find(item => item.getAttribute('fill') === '#ff0000');
                  if (!glyph) throw new Error('first native source-order glyph missing');
                  const box = glyph.getBoundingClientRect();
                  const svg = glyph.ownerSVGElement;
                  svg.style.position = 'absolute';
                  svg.style.left = `${desired.x - (box.x + box.width / 2)}px`;
                  svg.style.top = `${desired.y - (box.y + box.height / 2)}px`;
                }""", facts["center"])
                control.screenshot(path=str(root / "control-full.png"), full_page=False)
                with Image.open(root / "product-full.png") as product_image, Image.open(
                    root / "control-full.png"
                ) as control_image:
                    sample = (round(facts["center"]["x"]), round(facts["center"]["y"]))
                    product_rgb = product_image.convert("RGB").getpixel(sample)
                    control_rgb = control_image.convert("RGB").getpixel(sample)
                    facts["overlap_sample"] = {
                        "xy": sample, "product_rgb": product_rgb,
                        "control_rgb": control_rgb,
                    }
                (root / "facts.json").write_text(json.dumps(facts, indent=2))
                assert facts["overlap_sample"]["product_rgb"] == facts["overlap_sample"]["control_rgb"]
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
