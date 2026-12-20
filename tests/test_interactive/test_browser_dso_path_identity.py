"""Real-browser identity checks for public true-size DSO path output."""

import base64
import json
import shutil
import threading
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="playwright not installed")


def _chrome_path():
    for candidate in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ):
        if candidate and Path(candidate).exists():
            return candidate
    return None


@pytest.mark.parametrize("dpr", [1, 2])
def test_public_true_size_dso_paths_dispatch_exact_identity_over_http(
    tmp_path, monkeypatch, dpr,
):
    """The actual Plotly emitter sees path hits before its consumers."""
    from playwright.sync_api import sync_playwright
    from shapely import MultiPolygon, Polygon

    from starplot import Miller
    from starplot.cli import create_server
    from starplot.interactive import InteractiveMapPlot
    from starplot.interactive.web_export import export_scene_html
    from starplot.plotters import dsos as dsos_module
    from tests.test_interactive.test_plots import _DsoResults, _true_size_dso_row

    shapes = MultiPolygon([
        Polygon([(43, 3), (47, 3), (47, 7), (43, 7)]),
        Polygon([(52, 3), (58, 4), (54, 10)]),
        # Cross the viewport's left clip so the path API can report a fill
        # hit where the independently clipped scene must still stay silent.
        Polygon([(25, 3), (35, 3), (35, 8), (25, 8)]),
    ])
    monkeypatch.setattr(
        dsos_module, "load",
        lambda **kwargs: _DsoResults([_true_size_dso_row(shapes)]),
    )
    plot = InteractiveMapPlot(
        projection=Miller(), ra_min=30, ra_max=70, dec_min=-10, dec_max=20,
        resolution=500,
    )
    plot.dsos(where_labels=False, legend_labels=None)
    output = tmp_path / f"true-size-dso-dpr-{dpr}.html"
    scene = plot.compile_scene()
    export_scene_html(scene, output, data_mode="inline")
    replacement_row = _true_size_dso_row(shapes)
    replacement_row.update(pk=18, m="18", name="Replacement Identity DSO")
    monkeypatch.setattr(dsos_module, "load", lambda **kwargs: _DsoResults([replacement_row]))
    replacement_plot = InteractiveMapPlot(
        projection=Miller(), ra_min=30, ra_max=70, dec_min=-10, dec_max=20,
        resolution=500,
    )
    replacement_plot.dsos(where_labels=False, legend_labels=None)
    replacement_export = export_scene_html(
        replacement_plot.compile_scene(), tmp_path / f"replacement-dso-dpr-{dpr}.html",
        data_mode="inline",
    )
    replacement_source = {
        "manifestJson": replacement_export.manifest_bytes.decode("utf-8"),
        "layers": {key: base64.b64encode(value).decode("ascii")
                   for key, value in replacement_export.layer_bytes.items()},
    }
    server = create_server(tmp_path, host="127.0.0.1", port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()

    try:
        with sync_playwright() as playwright:
            executable = _chrome_path()
            browser = playwright.chromium.launch(
                **({"executable_path": executable} if executable else {}),
                headless=True,
            )
            try:
                page = browser.new_page(
                    viewport={"width": 1100, "height": 850},
                    device_scale_factor=dpr,
                )
                page_errors = []
                console_errors = []
                page.on("pageerror", lambda error: page_errors.append(error.stack or str(error)))
                page.on("console", lambda message: console_errors.append(message.text)
                        if message.type == "error" else None)
                page.goto(
                    f"http://127.0.0.1:{server.server_address[1]}/{output.name}",
                    wait_until="load", timeout=120_000,
                )
                page.wait_for_function(
                    "document.body.dataset.starplotRendered === 'true' "
                    "|| document.body.dataset.starplotError !== undefined",
                    timeout=30_000,
                )
                assert page.locator("body").get_attribute("data-starplot-error") is None
                page.evaluate(r"""() => {
                  const gd = document.querySelector('#starplot-chart');
                  const entries = gd._starplotGridPick.entries.pathIndex.entries;
                  const leaves = entries.map(entry => entry.leaf);
                  const paths = entries.map(entry => entry.leaf.pathElement);
                      window.__dsoPath = {gd, entries, leaves, paths, events: [], hovers: [], navigation: [], domClicks: 0};
                  gd.addEventListener('click', () => { __dsoPath.domClicks += 1; }, true);
                  window.__dsoDocClicks = 0;
                  document.addEventListener('click', event => {
                    window.__dsoDocClicks += 1;
                    window.__dsoLastClick = {target:event.target?.tagName || null,
                      className:String(event.target?.getAttribute?.('class') || ''),
                      inGraph:gd.contains(event.target),
                      composedPath:event.composedPath().slice(0,8).map(node =>
                        ({tag:node.tagName || null, className:String(node.getAttribute?.('class') || '')}))};
                  }, true);
                  gd.on('plotly_click', event => {
                    if (!event) return;
                    const point = event.points?.[0];
                    const fields = __dsoPath.entries[0].names;
                    window.__dsoPath.events.push({
                      curveNumber: point?.curveNumber,
                      pointIndex: point?.pointIndex,
                      objectId: point?.customdata?.[fields.indexOf('object_id')],
                      customdata: point?.customdata,
                      fields,
                      dataType: point?.data?.type,
                      fullDataType: point?.fullData?.type,
                      originGeneration: event._starplotOriginGeneration !== undefined,
                    });
                  });
                  gd.on('plotly_hover', event => {
                    if (!event) return;
                    const point = event.points?.[0];
                    const fields = __dsoPath.entries[0].names;
                    __dsoPath.hovers.push({
                      objectId:point?.customdata?.[fields.indexOf('object_id')],
                      dataType:point?.data?.type, curveNumber:point?.curveNumber,
                      customdata:point?.customdata, fields,
                    });
                  });
                  gd.on('plotly_doubleclick', event => {
                    __dsoPath.navigation.push({kind:'doubleclick', event:event?.event?.type || null});
                  });
                  gd.on('plotly_relayout', event => {
                    __dsoPath.navigation.push({kind:'relayout', keys:event ? Object.keys(event) : []});
                  });
                  window.__dsoPath.screen = (path, x, y) => {
                    const p = new DOMPoint(x, y).matrixTransform(path.getScreenCTM());
                    return {x:p.x, y:p.y};
                  };
                  return {count: paths.length, connected: paths.every(p => p.isConnected)};
                }""")
                path_facts = page.evaluate("() => ({count:__dsoPath.paths.length, "
                        "index:{leafCount:__dsoPath.gd._starplotGridPick.entries.pathIndex.entries.length, "
                        "nodeCount:__dsoPath.gd._starplotGridPick.entries.pathIndex.nodeCount, "
                        "capacity:__dsoPath.gd._starplotGridPick.entries.pathIndex.bounds.length/4, "
                        "maxStrokeExtentPx:__dsoPath.gd._starplotGridPick.entries.pathIndex.maxStrokeExtentPx, "
                        "leaves:__dsoPath.entries.map(e=>({paintOrder:e.paintOrder,bounds:e.bounds,"
                        "strokeExtentPx:e.strokeExtentPx,vertexRows:e.leaf.spec.paths.reduce("
                        "(n,p)=>n+p.points.length,0)}))}, "
                    "names:__dsoPath.entries.map(entry=>entry.names), "
                    "rows:__dsoPath.entries.map(entry=>Object.fromEntries(entry.names.map("
                    "(name,i)=>[name,entry.fieldColumns[i][entry.row]]))), "
                    "styles:__dsoPath.paths.map(p=>({fill:getComputedStyle(p).fill, "
                    "stroke:getComputedStyle(p).stroke, d:p.getAttribute('d')}))})")
                assert path_facts["count"] == 3, path_facts
                assert [row["object_id"] for row in path_facts["rows"]] == [
                    "m:17", "m:17", "m:17",
                ], path_facts

                # Pick visible interior points using the actual emitted path
                # predicate; then drive real browser mouse events in CSS px.
                points = page.evaluate(r"""() => __dsoPath.paths.map(path => {
                  const gd=__dsoPath.gd, state=gd._starplotGridPick, geo=state.geometryFn();
                  const rect=gd.getBoundingClientRect();
                  const inside=(x,y,poly) => {
                    let hit=false;
                    for(let i=0,j=poly.length-1;i<poly.length;j=i++) {
                      const [xi,yi]=poly[i], [xj,yj]=poly[j];
                      if(((yi>y)!==(yj>y)) && x<(xj-xi)*(y-yi)/(yj-yi)+xi) hit=!hit;
                    }
                    return hit;
                  };
                  const box = path.getBBox(), ctm = path.getScreenCTM();
                  const candidates = [];
                  for (let iy=1; iy<10; iy++) for (let ix=1; ix<10; ix++) {
                    const x=box.x+box.width*ix/10, y=box.y+box.height*iy/10;
                    const p=new DOMPoint(x,y);
                    if (path.isPointInFill(p)) {
                      const screen=p.matrixTransform(ctm);
                      if (!inside(screen.x-rect.left-geo.xaxis._offset,
                          screen.y-rect.top-geo.yaxis._offset,geo.clipPoints)) continue;
                      candidates.push({x:screen.x,y:screen.y,localX:x,localY:y});
                    }
                  }
                  return candidates[0] || null;
                })""")
                assert sum(point is not None for point in points) >= 2, (path_facts, points)
                for point in points:
                    hover_before = page.evaluate("() => __dsoPath.hovers.length")
                    page.mouse.move(point["x"], point["y"])
                    page.wait_for_function(
                        "count => __dsoPath.hovers.length === count + 1", arg=hover_before,
                        timeout=5_000,
                    )
                    hover = page.evaluate("() => structuredClone(__dsoPath.hovers.slice(-1)[0])")
                    assert hover["objectId"] == "m:17", hover
                    assert hover["dataType"] == "starplot-native-path", hover
                    assert hover["curveNumber"] == -1, hover
                    before = page.evaluate("() => __dsoPath.events.length")
                    dom_before = page.evaluate("() => __dsoPath.domClicks")
                    page.mouse.click(point["x"], point["y"])
                    try:
                        page.wait_for_function(
                            "count => __dsoPath.domClicks === count + 1", arg=dom_before,
                            timeout=5_000,
                        )
                    except Exception as error:
                        diagnostic = page.evaluate("([cx,cy]) => {const gd=__dsoPath.gd, s=gd._starplotGridPick, "
                            "geo=s.geometryFn(), rect=gd.getBoundingClientRect(), px=cx-rect.left-geo.xaxis._offset, "
                            "py=cy-rect.top-geo.yaxis._offset; return {docClicks:window.__dsoDocClicks, "
                            "lastClick:window.__dsoLastClick, graphClicks:__dsoPath.domClicks, "
                            "targetCapture:s.clickCapture, physical:s.physicalClick, retired:s.retiredPhysicalClick, "
                            "wrapperInstalled:gd.emit===s.emitWrapper, emitIsWrapper:gd.emit.toString().slice(0,80), "
                            "exactHit:(()=>{const h=window.StarplotScene._gridPickHit("
                            "s.entries,geo.xaxis,geo.yaxis,geo.clipPoints,px,py,cx,cy);return h&&{kind:h.entry.kind, "
                            "layerId:h.entry.layerId,index:h.index,x:h.x,y:h.y}})(), "
                            "target:document.elementFromPoint(cx,cy)?.outerHTML?.slice(0,300), "
                            "pathCTMs:__dsoPath.paths.map(p=>({connected:p.isConnected,ctm:p.getScreenCTM()?.toString()}))}}",
                            [point["x"], point["y"]])
                        raw_path = tmp_path / f"dso-path-dpr{dpr}-failure.json"
                        raw_path.write_text(json.dumps({"point": point,
                            "diagnostic": diagnostic, "pageErrors": page_errors,
                            "consoleErrors": console_errors}, indent=2), encoding="utf-8")
                        raise AssertionError(f"click propagation failure {diagnostic}; raw={raw_path}") from error
                    page.wait_for_function(
                        "count => __dsoPath.events.length === count + 1", arg=before,
                        timeout=5_000,
                    )
                    observed = page.evaluate(
                        "() => structuredClone(__dsoPath.events.slice(-1)[0])"
                    )
                    assert observed["objectId"] == "m:17", observed
                    assert observed["curveNumber"] == -1, observed
                    assert observed["pointIndex"] == -1, observed
                    assert observed["dataType"] == "starplot-native-path", observed
                    assert observed["fullDataType"] == "starplot-native-path", observed
                    assert observed["originGeneration"], observed
                    assert len(observed["customdata"]) == len(observed["fields"]), observed
                    assert observed["customdata"][observed["fields"].index("name")] == (
                        "Identity Test DSO"
                    ), observed
                assert page.evaluate("() => __dsoPath.events.length") == sum(
                    point is not None for point in points
                )

                # A point on the real SVG stroke, but outside its fill, is an
                # exact hit too; the browser predicate (not expanded bounds)
                # decides the result.
                stroke_point = page.evaluate(r"""() => {
                  const path=__dsoPath.paths[0], box=path.getBBox(), ctm=path.getScreenCTM();
                  const pad=Math.max(1,Number.parseFloat(getComputedStyle(path).strokeWidth)||1);
                  for(let iy=-8;iy<=8;iy++) for(let ix=-8;ix<=8;ix++) {
                    const x=box.x+box.width*ix/8, y=box.y+box.height*iy/8;
                    for(const [dx,dy] of [[-pad/2,0],[pad/2,0],[0,-pad/2],[0,pad/2]]) {
                      const p=new DOMPoint(x+dx,y+dy);
                      if(path.isPointInStroke(p)&&!path.isPointInFill(p)) {
                        const q=p.matrixTransform(ctm);return {x:q.x,y:q.y,localX:p.x,localY:p.y};
                      }
                    }
                  }
                  return null;
                }""")
                assert stroke_point is not None, path_facts
                before = page.evaluate("() => __dsoPath.events.length")
                page.mouse.click(stroke_point["x"], stroke_point["y"])
                page.wait_for_function(
                    "count => __dsoPath.events.length === count + 1", arg=before,
                    timeout=5_000,
                )
                assert page.evaluate("() => __dsoPath.events.slice(-1)[0].objectId") == "m:17"

                # The third emitted shape crosses the viewport clip. The DOM
                # fill API sees its underlying geometry, but a pointer hit
                # outside the clip must not reach event consumers.
                clip_miss = page.evaluate(r"""() => {
                  const gd=__dsoPath.gd, state=gd._starplotGridPick, geo=state.geometryFn();
                  const rect=gd.getBoundingClientRect(), path=__dsoPath.paths[2];
                  const inside=(x,y,poly) => {
                    let hit=false;
                    for(let i=0,j=poly.length-1;i<poly.length;j=i++) {
                      const [xi,yi]=poly[i], [xj,yj]=poly[j];
                      if(((yi>y)!==(yj>y)) && x<(xj-xi)*(y-yi)/(yj-yi)+xi) hit=!hit;
                    }
                    return hit;
                  };
                  const box=path.getBBox(), ctm=path.getScreenCTM();
                  for(let iy=1;iy<20;iy++) for(let ix=1;ix<20;ix++) {
                    const p=new DOMPoint(box.x+box.width*ix/20,box.y+box.height*iy/20);
                    if(!path.isPointInFill(p)) continue;
                    const screen=p.matrixTransform(ctm), px=screen.x-rect.left-geo.xaxis._offset,
                      py=screen.y-rect.top-geo.yaxis._offset;
                    if(!inside(px,py,geo.clipPoints) && screen.x>=rect.left && screen.x<=rect.right
                        && screen.y>=rect.top && screen.y<=rect.bottom) {
                      return {x:screen.x,y:screen.y,localX:p.x,localY:p.y,px,py};
                    }
                  }
                  return null;
                }""")
                assert clip_miss is not None, path_facts
                before = page.evaluate("() => __dsoPath.events.length")
                dom_before = page.evaluate("() => __dsoPath.domClicks")
                page.mouse.click(clip_miss["x"], clip_miss["y"])
                page.wait_for_function(
                    "count => __dsoPath.domClicks === count + 1", arg=dom_before,
                    timeout=5_000,
                )
                assert page.evaluate("count => __dsoPath.events.length === count", before)

                # Exercise live Plotly transforms against the same emitted
                # path rather than cached export geometry: zoom, pan, reversed
                # anisotropic axes, and an actual viewport resize.
                axes = page.evaluate(r"""() => {
                  const gd=__dsoPath.gd;
                  const xr=gd._fullLayout.xaxis.range, yr=gd._fullLayout.yaxis.range;
                  return {x:(xr[0]+xr[1])/2,y:(yr[0]+yr[1])/2,
                    xSpan:Math.abs(xr[1]-xr[0]),ySpan:Math.abs(yr[1]-yr[0]),
                    xRange:xr,yRange:yr,width:gd._fullLayout._size.w};
                }""")

                def hover_visible_path(phase="current", expected_id="m:17"):
                    point = page.evaluate(r"""() => {
                      const path=__dsoPath.paths[0], box=path.getBBox(), ctm=path.getScreenCTM();
                      const gd=__dsoPath.gd, geo=gd._starplotGridPick.geometryFn(), rect=gd.getBoundingClientRect();
                      const inside=(x,y,poly) => {
                        let hit=false;
                        for(let i=0,j=poly.length-1;i<poly.length;j=i++) {
                          const [xi,yi]=poly[i], [xj,yj]=poly[j];
                          if(((yi>y)!==(yj>y)) && x<(xj-xi)*(y-yi)/(yj-yi)+xi) hit=!hit;
                        }
                        return hit;
                      };
                      for(let iy=1;iy<10;iy++) for(let ix=1;ix<10;ix++) {
                        const p=new DOMPoint(box.x+box.width*ix/10,box.y+box.height*iy/10);
                        if(!path.isPointInFill(p)) continue;
                        const screen=p.matrixTransform(ctm);
                        if(inside(screen.x-rect.left-geo.xaxis._offset,
                            screen.y-rect.top-geo.yaxis._offset,geo.clipPoints)) return {x:screen.x,y:screen.y};
                      }
                      return null;
                    }""")
                    if point is None:
                        diagnostic = page.evaluate(r"""() => {
                          const gd=__dsoPath.gd,state=gd._starplotGridPick,
                            geo=state.geometryFn(),rect=gd.getBoundingClientRect();
                          return {range:{x:gd._fullLayout.xaxis.range,y:gd._fullLayout.yaxis.range},
                            rect:{left:rect.left,top:rect.top,right:rect.right,bottom:rect.bottom},
                            clip:geo.clipPoints,entries:state.entries.pathIndex.entries.map(entry=>({
                              kind:entry.kind,bounds:entry.bounds,pathConnected:entry.leaf.pathElement?.isConnected,
                              bbox:(()=>{const b=entry.leaf.pathElement?.getBBox();return b&&{x:b.x,y:b.y,width:b.width,height:b.height}})(),
                              ctm:(()=>{const m=entry.leaf.pathElement?.getScreenCTM();return m&&{a:m.a,b:m.b,c:m.c,d:m.d,e:m.e,f:m.f}})(),
                              fill:entry.leaf.pathElement&&getComputedStyle(entry.leaf.pathElement).fill,
                              apiCenter:(()=>{const p=entry.leaf.pathElement,b=p?.getBBox();return p&&b&&p.isPointInFill(
                                new DOMPoint(b.x+b.width/2,b.y+b.height/2))})()}))};
                        }""")
                        raw_path = tmp_path / f"dso-path-dpr{dpr}-hover-{phase}-failure.json"
                        raw_path.write_text(json.dumps({"diagnostic":diagnostic,
                            "pageErrors":page_errors},indent=2),encoding="utf-8")
                        page.screenshot(path=str(tmp_path / f"dso-path-dpr{dpr}-hover-{phase}-failure.png"))
                        raise AssertionError(f"no exact visible path point after {phase}: {diagnostic}; raw={raw_path}")
                    before = page.evaluate("() => __dsoPath.hovers.length")
                    page.mouse.move(0, 0)
                    page.mouse.move(point["x"], point["y"])
                    try:
                        page.wait_for_function(
                            "count => __dsoPath.hovers.length === count + 1", arg=before,
                            timeout=5_000,
                        )
                    except Exception as error:
                        diagnostic = page.evaluate(r"""({x,y}) => {
                          const gd=__dsoPath.gd, state=gd._starplotGridPick,
                            geo=state.geometryFn(), rect=gd.getBoundingClientRect();
                          const px=x-rect.left-geo.xaxis._offset, py=y-rect.top-geo.yaxis._offset;
                          const hit=window.StarplotScene._gridPickHit(state.entries,
                            geo.xaxis,geo.yaxis,geo.clipPoints,px,py,x,y);
                          return {range:{x:gd._fullLayout.xaxis.range,y:gd._fullLayout.yaxis.range},
                            hovers:__dsoPath.hovers.length,point:{x,y},viewport:{w:innerWidth,h:innerHeight},
                            rect:{left:rect.left,top:rect.top,right:rect.right,bottom:rect.bottom},
                            target:document.elementFromPoint(x,y)?.outerHTML?.slice(0,200),
                            hit:hit&&{kind:hit.entry.kind,layerId:hit.entry.layerId,index:hit.index},
                            paths:__dsoPath.paths.map(p=>({bbox:p.getBBox().toJSON(),ctm:p.getScreenCTM()?.toString()}))};
                        }""", point)
                        raw_path = tmp_path / f"dso-path-dpr{dpr}-lifecycle-failure.json"
                        raw_path.write_text(json.dumps({"diagnostic":diagnostic,
                            "navigation":page.evaluate("() => structuredClone(__dsoPath.navigation)"),
                            "pageErrors":page_errors},indent=2),encoding="utf-8")
                        page.screenshot(path=str(tmp_path / f"dso-path-dpr{dpr}-lifecycle-failure.png"))
                        raise AssertionError(f"post-navigation hover failure {diagnostic}; raw={raw_path}") from error
                    assert page.evaluate(
                        "() => __dsoPath.hovers.slice(-1)[0].objectId"
                    ) == expected_id
                    return point

                def stroke_only_hit(label, click=False):
                    stroke = page.evaluate(r"""() => {
                      const gd=__dsoPath.gd, state=gd._starplotGridPick,
                        geo=state.geometryFn(), rect=gd.getBoundingClientRect(),
                        path=__dsoPath.paths[0], box=path.getBBox(), ctm=path.getScreenCTM();
                      const inside=(x,y,poly) => {
                        let hit=false;
                        for(let i=0,j=poly.length-1;i<poly.length;j=i++) {
                          const [xi,yi]=poly[i], [xj,yj]=poly[j];
                          if(((yi>y)!==(yj>y)) && x<(xj-xi)*(y-yi)/(yj-yi)+xi) hit=!hit;
                        }
                        return hit;
                      };
                          const pad=Math.max(1,Number.parseFloat(getComputedStyle(path).strokeWidth)||1),
                            inverse=ctm.inverse(), total=path.getTotalLength();
                          for(let i=2;i<500;i++) {
                            const t=total*i/500, before=path.getPointAtLength(Math.max(0,t-.1)),
                              at=path.getPointAtLength(t), after=path.getPointAtLength(Math.min(total,t+.1)),
                              a=new DOMPoint(before.x,before.y).matrixTransform(ctm),
                              b=new DOMPoint(after.x,after.y).matrixTransform(ctm),
                              dx=b.x-a.x, dy=b.y-a.y, magnitude=Math.hypot(dx,dy);
                            if(!magnitude) continue;
                            for(const sign of [-1,1]) for(const offset of [.1,.25,.4]) {
                              const screen={x:new DOMPoint(at.x,at.y).matrixTransform(ctm).x
                                  +sign*(-dy/magnitude)*offset,
                                y:new DOMPoint(at.x,at.y).matrixTransform(ctm).y
                                  +sign*(dx/magnitude)*offset};
                              const local=new DOMPoint(screen.x,screen.y).matrixTransform(inverse);
                              if(!path.isPointInStroke(local)||path.isPointInFill(local)) continue;
                              const px=screen.x-rect.left-geo.xaxis._offset,
                                py=screen.y-rect.top-geo.yaxis._offset;
                              if(!inside(px,py,geo.clipPoints)) continue;
                              const hit=window.StarplotScene._gridPickHit(state.entries,
                                geo.xaxis,geo.yaxis,geo.clipPoints,px,py,screen.x,screen.y);
                              return {x:screen.x,y:screen.y,localX:local.x,localY:local.y,px,py,
                                apiFill:path.isPointInFill(local),apiStroke:path.isPointInStroke(local),
                                clipInside:true,hit:hit&&{kind:hit.entry.kind,layerId:hit.entry.layerId,index:hit.index},
                                bounds:state.entries.pathIndex.entries.map(entry=>entry.bounds),
                                range:{x:gd._fullLayout.xaxis.range,y:gd._fullLayout.yaxis.range},
                                strokeWidth:getComputedStyle(path).strokeWidth,
                                ctm:{a:ctm.a,b:ctm.b,c:ctm.c,d:ctm.d,e:ctm.e,f:ctm.f}};
                            }
                          }
                          return {candidate:false,strokeWidth:getComputedStyle(path).strokeWidth,
                            total:path.getTotalLength(),bbox:{x:box.x,y:box.y,width:box.width,height:box.height},
                            ctm:{a:ctm.a,b:ctm.b,c:ctm.c,d:ctm.d,e:ctm.e,f:ctm.f},
                            range:{x:gd._fullLayout.xaxis.range,y:gd._fullLayout.yaxis.range}};
                    }""")
                    if stroke is None or stroke.get("candidate") is False:
                        failure = {"phase": label, "strokeProbe": stroke,
                            "pageErrors": page_errors,
                            "navigation": page.evaluate("() => structuredClone(__dsoPath.navigation)")}
                        failure_path = tmp_path / f"dso-path-dpr{dpr}-stroke-{label}-failure.json"
                        failure_path.write_text(json.dumps(failure, indent=2), encoding="utf-8")
                        page.screenshot(path=str(tmp_path / f"dso-path-dpr{dpr}-stroke-{label}-failure.png"))
                        raise AssertionError(f"no stroke-only API candidate: {failure}; raw={failure_path}")
                    assert stroke["apiStroke"] and not stroke["apiFill"] and stroke["clipInside"], stroke
                    assert stroke["hit"] and stroke["hit"]["kind"] == "path", {
                        "phase": label, "stroke": stroke,
                    }
                    if click:
                        before = page.evaluate("() => __dsoPath.events.length")
                        page.mouse.click(stroke["x"], stroke["y"])
                        page.wait_for_function(
                            "count => __dsoPath.events.length === count + 1", arg=before,
                            timeout=5_000,
                        )
                        event = page.evaluate("() => structuredClone(__dsoPath.events.slice(-1)[0])")
                        assert event["objectId"] == "m:17", {"phase": label, "stroke": stroke, "event": event}
                    return {"phase": label, **stroke}

                center_x, center_y = axes["x"], axes["y"]
                xs, ys = axes["xSpan"], axes["ySpan"]
                post_navigation_strokes = []
                for label, ranges in (
                    ("zoom", {"xaxis.range": [center_x - xs / 3, center_x + xs / 3],
                              "yaxis.range": [center_y - ys / 3, center_y + ys / 3]}),
                    ("pan", {"xaxis.range": [center_x - xs / 2, center_x + xs / 4],
                             "yaxis.range": [center_y - ys / 2, center_y + ys / 4]}),
                    ("reverse-anisotropic", {
                        "xaxis.range": [center_x + xs / 3, center_x - xs / 3],
                        "yaxis.range": [center_y - ys / 5, center_y + ys / 5],
                    }),
                ):
                    page.evaluate(
                        "ranges => window.Plotly.relayout(__dsoPath.gd, ranges)", ranges
                    )
                    hover_visible_path()
                    post_navigation_strokes.append(stroke_only_hit(label))
                    page.evaluate("label => __dsoPath.navigation.push({kind:label})", label)

                previous_width = axes["width"]
                page.evaluate(
                    "width => window.Plotly.relayout(__dsoPath.gd, {width, height:600})",
                    previous_width + 100,
                )
                page.wait_for_function(
                    "width => __dsoPath.gd._fullLayout._size.w !== width",
                    arg=previous_width, timeout=5_000,
                )
                hover_visible_path()
                post_navigation_strokes.append(stroke_only_hit("resize", click=True))
                page.evaluate("() => __dsoPath.navigation.push({kind:'resize'})")

                # Exercise an explicit live axes reset separately from the
                # naturally occurring Plotly doubleclick reset observations.
                page.evaluate(r"""({xRange,yRange}) => window.Plotly.relayout(
                  __dsoPath.gd, {'xaxis.range':xRange,'yaxis.range':yRange})""",
                  {"xRange": axes["xRange"], "yRange": axes["yRange"]})
                hover_visible_path()
                post_navigation_strokes.append(stroke_only_hit("reset"))
                page.evaluate("() => __dsoPath.navigation.push({kind:'explicit-reset'})")

                # Re-render the same public inline Scene through the actual
                # adapter entry point; its one existing pick service must
                # update generation/entries without nesting handlers.
                react_facts = page.evaluate(r"""async () => {
                  const gd=__dsoPath.gd, state=gd._starplotGridPick,
                    before={generation:state.generation,clickHandler:state.clickHandler,
                      emitWrapper:state.emitWrapper,tooltip:state.tooltip,clickCapture:state.clickCapture};
                  const bytes=Uint8Array.from(atob(document.getElementById('starplot-manifest').textContent),
                    value=>value.charCodeAt(0));
                  const manifestJson=new TextDecoder('utf-8',{fatal:true}).decode(bytes),
                    manifest=JSON.parse(manifestJson), layers={};
                  for(const [index,layer] of manifest.layers.entries())
                    layers[layer.id]=document.getElementById(`starplot-layer-${index}`).textContent;
                  const source=new StarplotScene.InlineSceneSource({manifest,manifestJson,layers});
                  await StarplotScene.renderScene(gd,source);
                  const current=gd._starplotGridPick;
                  __dsoPath.entries=current.entries.pathIndex.entries;
                  __dsoPath.leaves=__dsoPath.entries.map(entry=>entry.leaf);
                  __dsoPath.paths=__dsoPath.leaves.map(leaf=>leaf.pathElement);
                  return {generationChanged:current.generation!==before.generation,
                    sameClickHandler:current.clickHandler===before.clickHandler,
                    sameWrapper:current.emitWrapper===before.emitWrapper && gd.emit===before.emitWrapper,
                    sameTooltip:current.tooltip===before.tooltip,
                    clickCapture:current.clickCapture,installed:current.installed,
                    pathLeaves:current.entries.pathIndex.entries.length};
                }""")
                assert react_facts == {"generationChanged": True, "sameClickHandler": True,
                    "sameWrapper": True, "sameTooltip": True, "clickCapture": True,
                    "installed": True, "pathLeaves": 3}, react_facts
                react_point = hover_visible_path("react-render")
                before = page.evaluate("() => __dsoPath.events.length")
                page.mouse.click(react_point["x"], react_point["y"])
                page.wait_for_function(
                    "count => __dsoPath.events.length === count + 1", arg=before,
                    timeout=5_000,
                )
                assert page.evaluate(
                    "() => __dsoPath.events.slice(-1)[0].objectId"
                ) == "m:17"
                page.evaluate("() => __dsoPath.navigation.push({kind:'react-render'})")

                replacement_facts = page.evaluate(r"""async ({manifestJson,layers}) => {
                  const gd=__dsoPath.gd,state=gd._starplotGridPick,
                    old={generation:state.generation,clickHandler:state.clickHandler,
                      emitWrapper:state.emitWrapper,tooltip:state.tooltip,paths:__dsoPath.paths};
                  const manifest=JSON.parse(manifestJson),
                    source=new StarplotScene.InlineSceneSource({manifest,manifestJson,layers});
                  await StarplotScene.renderScene(gd,source);
                  const current=gd._starplotGridPick;
                  __dsoPath.entries=current.entries.pathIndex.entries;
                  __dsoPath.leaves=__dsoPath.entries.map(entry=>entry.leaf);
                  __dsoPath.paths=__dsoPath.leaves.map(leaf=>leaf.pathElement);
                  const objectIds=__dsoPath.entries.map(entry=>
                    entry.fieldColumns[entry.names.indexOf('object_id')][entry.row]);
                  return {generationChanged:current.generation!==old.generation,
                    sameClickHandler:current.clickHandler===old.clickHandler,
                    sameWrapper:current.emitWrapper===old.emitWrapper && gd.emit===old.emitWrapper,
                    sameTooltip:current.tooltip===old.tooltip,
                    clickCapture:current.clickCapture,installed:current.installed,
                    pathLeaves:current.entries.pathIndex.entries.length,objectIds,
                    retiredPathsDisconnected:old.paths.every(path=>!path.isConnected)};
                }""", replacement_source)
                assert replacement_facts == {"generationChanged": True, "sameClickHandler": True,
                    "sameWrapper": True, "sameTooltip": True, "clickCapture": True,
                    "installed": True, "pathLeaves": 3,
                    "objectIds": ["m:18", "m:18", "m:18"],
                    "retiredPathsDisconnected": True}, replacement_facts
                replacement_point = hover_visible_path(
                    "different-object-scene", expected_id="m:18",
                )
                before = page.evaluate("() => __dsoPath.events.length")
                page.mouse.click(replacement_point["x"], replacement_point["y"])
                page.wait_for_function(
                    "count => __dsoPath.events.length === count + 1", arg=before,
                    timeout=5_000,
                )
                replacement_event = page.evaluate(
                    "() => structuredClone(__dsoPath.events.slice(-1)[0])")
                assert replacement_event["objectId"] == "m:18", replacement_event
                assert replacement_event["customdata"][replacement_event["fields"].index("name")] == (
                    "Replacement Identity DSO"
                ), replacement_event
                page.evaluate("() => __dsoPath.navigation.push({kind:'different-object-scene'})")

                # The triangle's AABB corner is deliberately outside both
                # painted fill and stroke; a candidate bbox is never a hit.
                corner = page.evaluate(r"""() => {
                  const path=__dsoPath.paths[1], box=path.getBBox(), ctm=path.getScreenCTM();
                  for (const f of [.05,.1,.15,.2]) {
                    const point=new DOMPoint(box.x+box.width*f,box.y+box.height*(1-f));
                    if (!path.isPointInFill(point) && !path.isPointInStroke(point)) {
                      const screen=point.matrixTransform(ctm); return {x:screen.x,y:screen.y};
                    }
                  }
                  return null;
                }""")
                assert corner is not None
                before = page.evaluate("() => __dsoPath.events.length")
                dom_before = page.evaluate("() => __dsoPath.domClicks")
                page.mouse.click(corner["x"], corner["y"])
                page.wait_for_function(
                    "count => __dsoPath.domClicks === count + 1", arg=dom_before,
                    timeout=5_000,
                )
                assert page.evaluate("count => __dsoPath.events.length === count", before)
                screenshot_path = tmp_path / f"dso-path-dpr{dpr}.png"
                page.screenshot(path=str(screenshot_path), full_page=True)
                raw = {
                    "dpr": dpr,
                    "browserVersion": browser.version,
                    "pageErrors": page_errors,
                    "consoleErrors": console_errors,
                    "scene": path_facts,
                    "visibleFillPoints": points,
                    "bboxCornerMiss": corner,
                    "clipMiss": clip_miss,
                    "initialAxes": axes,
                    "events": page.evaluate("() => structuredClone(__dsoPath.events)"),
                    "hovers": page.evaluate("() => structuredClone(__dsoPath.hovers)"),
                    "navigation": page.evaluate("() => structuredClone(__dsoPath.navigation)"),
                    "postNavigationStrokeOnly": post_navigation_strokes,
                    "reactRender": react_facts,
                    "differentObjectScene": replacement_facts,
                    "screenshot": str(screenshot_path),
                }
                raw_path = tmp_path / f"dso-path-dpr{dpr}.json"
                raw_path.write_text(
                    json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8",
                )
                assert not page_errors, f"{page_errors}; raw={raw_path}"
                assert any(item["kind"] in ("doubleclick", "relayout")
                           for item in raw["navigation"]), raw
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize(
    ("case", "expected_id"),
    [("marker-front", "marker:overlap"), ("path-front", "m:17"),
     ("batch-marker-front", "marker:overlap"), ("batch-path-front", "m:17"),
     ("equal-marker-first", "m:17"), ("equal-marker-last", "marker:overlap"),
     ("transparent-marker-last", "m:17"),
     ("scalar-gradient-visible", "marker:overlap"),
     ("scalar-gradient-hidden", "m:17"),
     ("scalar-independent-stroke", "marker:overlap"),
     ("custom-gradient-visible", "marker:overlap"),
     ("custom-gradient-hidden", "m:17"),
     ("custom-independent-stroke", "marker:overlap"),
     ("acute-miter", "m:17")],
)
def test_emitted_path_marker_arbitration_and_acute_miter_bounds(
    tmp_path, monkeypatch, case, expected_id,
):
    """Real Chrome paint arbitration and stroke bounds use emitted geometry."""
    import numpy as np
    from PIL import Image
    from playwright.sync_api import sync_playwright
    from shapely import Polygon

    from starplot import Miller
    from starplot.cli import create_server
    from starplot.interactive import InteractiveMapPlot
    from starplot.interactive.web_export import export_scene_html
    from starplot.plotters import dsos as dsos_module
    from starplot.styles import GradientStyle, MarkerStyle
    from tests.test_interactive.test_plots import _DsoResults, _true_size_dso_row

    if case == "acute-miter":
        shape = Polygon([(45, 8), (43.5, 3), (46.5, 3)])
    else:
        shape = Polygon([(43, 3), (47, 3), (47, 7), (43, 7)])
    monkeypatch.setattr(dsos_module, "load", lambda **kwargs: _DsoResults([
        _true_size_dso_row(shape),
    ]))
    plot = InteractiveMapPlot(
        projection=Miller(), ra_min=30, ra_max=60, dec_min=-10, dec_max=20,
        resolution=400,
    )
    if case == "acute-miter":
        plot.style.dso_galaxy.marker.stroke_width = 6
    else:
        plot.style.dso_galaxy.marker.fill = "#0000ff"
        path_front = case in ("path-front", "batch-path-front")
        equal_order = case.startswith("equal-") or case == "transparent-marker-last"
        marker_first = case == "equal-marker-first"
        marker_order = 0 if equal_order else (10 if path_front else 20)
        path_order = 0 if equal_order else (20 if path_front else 10)
        plot.style.dso_galaxy.marker.zorder = path_order
        marker_style = MarkerStyle(
            symbol="circle", size=20, fill="#ff0000", stroke=None,
            stroke_width=0, zorder=marker_order,
            opacity=0 if case == "transparent-marker-last" else 1,
        )
        if case.startswith(("scalar-", "custom-")):
            marker_style.symbol = "ellipse" if case.startswith("custom-") else "circle"
            if "gradient" in case:
                marker_style.fill = GradientStyle(stops=(
                    (0, "rgba(255,0,0,0)"),
                    (1, "rgba(255,0,0,0)" if case.endswith("hidden") else "red"),
                ))
            elif case.startswith("scalar-"):
                marker_style.fill = "rgba(255,0,0,0)"
            else:
                marker_style.fill = GradientStyle(stops=((0, "red"), (1, "red")))
            if case.endswith("independent-stroke"):
                marker_style.stroke = "red"
                marker_style.stroke_width = 6
        marker_metadata = {"object_id": "marker:overlap", "name": "Overlap Marker"}
        if case.startswith(("batch-", "custom-")):

            def marker():
                return plot.canvas.markers(
                    np.asarray([45.0]), np.asarray([5.0]), style=marker_style,
                    gid="overlap-marker", metadata=[marker_metadata],
                    opacity_values=[0] if case == "custom-independent-stroke" else None,
                )
        else:
            from starplot.styles import ObjectStyle


            def marker():
                return plot.marker(
                    45, 5, style=ObjectStyle(marker=marker_style),
                    metadata=marker_metadata,
                )
        if marker_first:
            marker()
            plot.dsos(where_labels=False, legend_labels=None)
        elif case in ("equal-marker-last", "transparent-marker-last") or not path_front:
            plot.dsos(where_labels=False, legend_labels=None)
            marker()
        else:
            marker()
            plot.dsos(where_labels=False, legend_labels=None)
    if case == "acute-miter":
        plot.dsos(where_labels=False, legend_labels=None)

    output = tmp_path / f"{case}.html"
    scene = plot.compile_scene()
    capture_facts = None
    if case.startswith(("scalar-", "custom-")):
        pick_node = next(node for node in scene.native_display["nodes"]
                         if node["kind"] == "markers" and node["geometry"].get("pick_only"))
        pick_layer = next(layer for layer in scene.layers if layer.id == pick_node["layer"])
        capture_facts = {
            "attrs": dict(pick_node["attrs"]), "palette": list(pick_layer.palette),
            "opacity": pick_layer.data["opacity"].tolist(),
            "objectIds": pick_layer.data["object_id"].tolist(),
        }
        assert capture_facts["objectIds"] == ["marker:overlap"]
        assert capture_facts["opacity"] == ([0] if case == "custom-independent-stroke" else [1])
        if "gradient" in case or case == "custom-independent-stroke":
            assert capture_facts["palette"][0].startswith("url(#"), capture_facts
    exported = export_scene_html(scene, output, data_mode="inline")
    server = create_server(tmp_path, host="127.0.0.1", port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    raw_path = tmp_path / f"{case}-dpr1-raw.json"
    screenshot_path = tmp_path / f"{case}-dpr1.png"

    try:
        with sync_playwright() as playwright:
            executable = _chrome_path()
            browser = playwright.chromium.launch(
                **({"executable_path": executable} if executable else {}), headless=True,
            )
            try:
                page = browser.new_page(
                    viewport={"width": 1100, "height": 850}, device_scale_factor=1,
                )
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(error.stack or str(error)))
                page.goto(f"http://127.0.0.1:{server.server_address[1]}/{output.name}",
                          wait_until="load", timeout=120_000)
                page.wait_for_function(
                    "document.body.dataset.starplotRendered === 'true' "
                    "|| document.body.dataset.starplotError !== undefined",
                    timeout=30_000,
                )
                assert page.locator("body").get_attribute("data-starplot-error") is None
                page.evaluate("caseName => {window.__case=caseName}", case)
                initial = page.evaluate(r"""() => {
                  const gd=document.querySelector('#starplot-chart'), state=gd._starplotGridPick,
                    pathEntry=state.entries.pathIndex.entries.find(entry=>
                      entry.fieldColumns[entry.names.indexOf('object_id')][entry.row]==='m:17'),
                    path=pathEntry.leaf.pathElement, box=path.getBBox(), ctm=path.getScreenCTM(),
                    geo=state.geometryFn(), rect=gd.getBoundingClientRect();
                  window.__paintProbe={gd,state,pathEntry,path,events:[],geo,rect};
                  window.__paintProbe.domClicks=[];
                  window.__paintProbe.domDowns=[];
                  const observe=(event,where)=>{
                    const r=gd.getBoundingClientRect(),g=state.geometryFn(),px=event.clientX-r.left-g.xaxis._offset,
                      py=event.clientY-r.top-g.yaxis._offset,
                      hit=window.StarplotScene._gridPickHit(state.entries,g.xaxis,g.yaxis,
                        g.clipPoints,px,py,event.clientX,event.clientY);
                    where.push({clientX:event.clientX,clientY:event.clientY,px,py,
                      target:event.target?.tagName||null,hit:hit&&{kind:hit.entry.kind,
                        paintOrder:hit.entry.paintOrder,index:hit.index,layerId:hit.entry.layerId,
                        curveNumber:hit.entry.curveNumber,traceIndex:hit.entry.trace
                          ?gd.data.indexOf(hit.entry.trace):null,
                        fullTraceIndex:hit.entry.trace&&gd._fullData
                          ?gd._fullData.indexOf(hit.entry.trace):null,
                        dataAnchor:hit.entry.trace&&gd.data[hit.entry.curveNumber]===hit.entry.trace,
                        fullDataAnchor:hit.entry.trace&&gd._fullData
                          &&gd._fullData[hit.entry.curveNumber]===hit.entry.trace},
                      clip:g.clipPoints});
                  };
                  document.addEventListener('mousedown',event=>observe(event,window.__paintProbe.domDowns),true);
                  document.addEventListener('click',event=>window.__paintProbe.domClicks.push({
                    target:event.target?.tagName||null,className:String(event.target?.getAttribute?.('class')||''),
                    clientX:event.clientX,clientY:event.clientY,inGraph:gd.contains(event.target),
                    path:event.composedPath().slice(0,6).map(node=>node.tagName||node.nodeName)}),true);
                  document.addEventListener('click',event=>observe(event,window.__paintProbe.domClicks),true);
                  gd.on('plotly_click',event=>{
                    const point=event?.points?.[0];
                    const anchor=point && state.entries.find(entry=>
                      entry.kind==='path' ? point.data?.type==='starplot-native-path'
                        && entry.names.includes('object_id')
                        : entry.trace===point.data || entry.curveNumber===point.curveNumber);
                    const fields=anchor?.names||[];
                    window.__paintProbe.events.push({id:point?.customdata?.[
                      fields.indexOf('object_id')],curveNumber:point?.curveNumber,
                      pointIndex:point?.pointIndex,dataType:point?.data?.type,
                      realTraceAnchor:point?.curveNumber>=0 && point?.data===gd.data[point.curveNumber]
                        && point?.fullData===gd._fullData[point.curveNumber],
                      customdata:point?.customdata,fields,anchorLayer:anchor?.layerId});
                  });
                  let candidate=null;
                  if(pathEntry.kind==='path'&&window.__case!=='acute-miter'){
                      const markerEntry=state.entries.find(entry=>entry.kind!=='path');
                      let px=geo.xaxis.l2p(markerEntry.x[0]),py=geo.yaxis.l2p(markerEntry.y[0]),
                        screen={x:rect.left+geo.xaxis._offset+px,y:rect.top+geo.yaxis._offset+py},
                        strokeEvidence=null;
                      if(window.__case.endsWith('independent-stroke')){
                        const glyph=[...gd.querySelectorAll('circle,ellipse')].find(element=>
                          getComputedStyle(element).stroke==='rgb(255, 0, 0)');
                        if(!glyph)throw new Error('actual stroke glyph missing');
                        const cx=glyph.cx.baseVal.value,cy=glyph.cy.baseVal.value,
                          radius=glyph.tagName==='circle'?glyph.r.baseVal.value:glyph.rx.baseVal.value,
                          point=new DOMPoint(cx+radius,cy).matrixTransform(glyph.getScreenCTM());
                        screen={x:Math.round(point.x),y:Math.round(point.y)};
                        px=screen.x-rect.left-geo.xaxis._offset;
                        py=screen.y-rect.top-geo.yaxis._offset;
                        const actual=new DOMPoint(screen.x,screen.y).matrixTransform(
                          glyph.getScreenCTM().inverse()),paint=getComputedStyle(glyph);
                        strokeEvidence={tag:glyph.tagName,stroke:glyph.isPointInStroke(actual),
                          fill:paint.fill,fillOpacity:paint.fillOpacity,
                          strokePaint:paint.stroke,strokeOpacity:paint.strokeOpacity,
                          strokeWidth:paint.strokeWidth};
                      }
                      const
                      local=new DOMPoint(screen.x,screen.y).matrixTransform(ctm.inverse()),
                      hit=window.StarplotScene._gridPickHit(state.entries,geo.xaxis,geo.yaxis,
                        geo.clipPoints,px,py,screen.x,screen.y);
                    if(hit)candidate={x:screen.x,y:screen.y,px,py,localX:local.x,localY:local.y,
                      pathHit:path.isPointInFill(local),markerPaintVisible:markerEntry.paintVisible?.[0],
                        strokeEvidence,
                      winner:hit.entry.kind==='path'?'path':'marker',
                      winnerOrder:hit.entry.paintOrder,pathOrder:pathEntry.paintOrder,
                      markerAnchor:{curveNumber:markerEntry.curveNumber,
                        traceIndex:gd.data.indexOf(markerEntry.trace),row:hit.index},
                      ctm:{a:ctm.a,b:ctm.b,c:ctm.c,d:ctm.d,e:ctm.e,f:ctm.f}};
                  }
                  const pathNumbers=(path.getAttribute('d').match(
                    /[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/g)||[]).map(Number),
                    pathVertices=[];
                  for(let i=0;i+1<pathNumbers.length;i+=2)
                    pathVertices.push({x:pathNumbers[i],y:pathNumbers[i+1]});
                  let miterGeometry=null;
                  if(pathVertices.length===3){
                    const angles=pathVertices.map((p,index)=>{
                      const a=pathVertices[(index+1)%3],b=pathVertices[(index+2)%3],
                        ax=a.x-p.x,ay=a.y-p.y,bx=b.x-p.x,by=b.y-p.y,
                        cosine=Math.max(-1,Math.min(1,(ax*bx+ay*by)/
                          (Math.hypot(ax,ay)*Math.hypot(bx,by))));
                      return Math.acos(cosine)*180/Math.PI;
                    }),angle=Math.min(...angles);
                    miterGeometry={vertices:pathVertices,minTipAngleDegrees:angle,
                      ratio:1/Math.sin(angle*Math.PI/360)};
                  }
                  return {pathCount:state.entries.pathIndex.entries.length,
                    entries:state.entries.map(entry=>({kind:entry.kind,layerId:entry.layerId,
                      paintOrder:entry.paintOrder,curveNumber:entry.curveNumber,
                      traceIndex:entry.trace?gd.data.indexOf(entry.trace):null,
                      fullTraceIndex:entry.trace&&gd._fullData?gd._fullData.indexOf(entry.trace):null,
                      dataAnchor:entry.trace&&gd.data[entry.curveNumber]===entry.trace,
                      fullDataAnchor:entry.trace&&gd._fullData
                        &&gd._fullData[entry.curveNumber]===entry.trace,
                      traceVisible:entry.trace?.visible,traceType:entry.trace?.type,
                      markerPaintVisible:entry.paintVisible?.[0],
                      names:entry.names})),candidate,
                    attrs:{stroke:path.getAttribute('stroke'),strokeWidth:getComputedStyle(path).strokeWidth,
                      linejoin:getComputedStyle(path).strokeLinejoin,
                      miterlimit:getComputedStyle(path).strokeMiterlimit,
                      miterlimitAttribute:path.getAttribute('stroke-miterlimit'),pathData:path.getAttribute('d')},
                    miterGeometry,
                    gradientEvidence:[...gd.querySelectorAll('linearGradient,radialGradient')]
                      .map(gradient=>({id:gradient.id,stops:[...gradient.querySelectorAll('stop')]
                        .map(stop=>({color:getComputedStyle(stop).stopColor,
                          opacity:getComputedStyle(stop).stopOpacity}))})),
                    clip:geo.clipPoints,bounds:pathEntry.bounds,
                    sceneHash:document.body.dataset.sceneHash||null};
                }""")
                if case == "acute-miter":
                    candidate = page.evaluate(r"""() => {
                      const {gd,state,pathEntry,path,geo,rect}=window.__paintProbe,
                        box=path.getBBox(),ctm=path.getScreenCTM(),style=getComputedStyle(path),
                        pad=Math.max(12,Number.parseFloat(style.strokeWidth)*3),
                        x0=box.x-pad,y0=box.y-pad,x1=box.x+box.width+pad,y1=box.y+box.height+pad;
                      for(let iy=0;iy<=160;iy++)for(let ix=0;ix<=160;ix++){
                        const local=new DOMPoint(x0+(x1-x0)*ix/160,y0+(y1-y0)*iy/160);
                        if(!path.isPointInStroke(local)||path.isPointInFill(local))continue;
                        const rawScreen=local.matrixTransform(ctm),screen={x:Math.round(rawScreen.x),
                          y:Math.round(rawScreen.y)},clickLocal=new DOMPoint(screen.x,screen.y)
                            .matrixTransform(ctm.inverse()),px=screen.x-rect.left-geo.xaxis._offset,
                          py=screen.y-rect.top-geo.yaxis._offset,dataX=geo.xaxis.p2c(px),
                          dataY=geo.yaxis.p2c(py),b=pathEntry.bounds;
                        if(!path.isPointInStroke(clickLocal)||path.isPointInFill(clickLocal))continue;
                        const outside=dataX<b[0]||dataX>b[2]||dataY<b[1]||dataY>b[3],
                          halfStroke=Number.parseFloat(style.strokeWidth)/2,
                          outsideMarginPx=Math.max(
                            dataX<b[0]?Math.abs(geo.xaxis.l2p(dataX)-geo.xaxis.l2p(b[0])):0,
                            dataX>b[2]?Math.abs(geo.xaxis.l2p(dataX)-geo.xaxis.l2p(b[2])):0,
                            dataY<b[1]?Math.abs(geo.yaxis.l2p(dataY)-geo.yaxis.l2p(b[1])):0,
                            dataY>b[3]?Math.abs(geo.yaxis.l2p(dataY)-geo.yaxis.l2p(b[3])):0);
                        if(!outside)continue;
                        const hit=window.StarplotScene._gridPickHit(state.entries,geo.xaxis,geo.yaxis,
                          geo.clipPoints,px,py,screen.x,screen.y);
                        let nearest=Infinity;
                        const length=path.getTotalLength();
                        for(let sample=0;sample<=512;sample++){
                          const p=path.getPointAtLength(length*sample/512);
                          nearest=Math.min(nearest,Math.hypot(clickLocal.x-p.x,clickLocal.y-p.y));
                        }
                        if(hit?.entry.kind!=='path')continue;
                        if(nearest<=halfStroke+0.1||outsideMarginPx<=halfStroke+0.1)continue;
                        const index=state.entries.pathIndex,extent=index.maxStrokeExtentPx;
                        // The fixed-glyph BVH now uses per-node pixel extent,
                        // not the legacy global stroke diagnostic. Underbound
                        // the actual traversal data for this one-path fixture.
                        if(index.nodeCount!==1||index.entries.length!==1) {
                          throw new Error("expected a single miter path in the BVH");
                        }
                        const extents=index.pixelExtent.slice();
                        index.pixelExtent.fill(halfStroke);
                        let underbound;
                        try {
                          underbound=window.StarplotScene._gridPickHit(state.entries,
                            geo.xaxis,geo.yaxis,geo.clipPoints,px,py,screen.x,screen.y);
                        } finally { index.pixelExtent.set(extents); }
                        if(underbound)continue;
                          return {x:screen.x,y:screen.y,px,py,localX:clickLocal.x,localY:clickLocal.y,
                            dataX,dataY,outside,clipInside:true,stroke:path.isPointInStroke(clickLocal),
                            fill:path.isPointInFill(clickLocal),naturalWinner:hit.entry.kind,
                          underboundWinner:underbound&&underbound.entry.kind,
                          extent,strokeWidth:style.strokeWidth,nearestPathDistance:nearest,
                          outsideMarginPx,underboundExtent:halfStroke,halfStroke,
                          paintOrder:pathEntry.paintOrder,
                          ctm:{a:ctm.a,b:ctm.b,c:ctm.c,d:ctm.d,e:ctm.e,f:ctm.f},bounds:b};
                      }
                      return null;
                    }""")
                    initial["candidate"] = candidate
                candidate = initial["candidate"]
                page.screenshot(path=str(screenshot_path), full_page=True)
                pixel_rgb = None
                if candidate is not None and case != "acute-miter":
                    pixel_rgb = list(Image.open(screenshot_path).convert("RGB").getpixel(
                        (round(candidate["x"]), round(candidate["y"]))))
                raw_path.write_text(json.dumps({
                    "phase": "pre-click", "case": case, "browserVersion": browser.version,
                    "sceneHash": exported.scene_hash, "candidate": candidate,
                    "pixelRGBAtOverlap": pixel_rgb,
                    "entries": initial["entries"], "pathCount": initial["pathCount"],
                    "bounds": initial["bounds"], "attrs": initial["attrs"],
                    "miterGeometry": initial["miterGeometry"],
                    "gradientEvidence": initial["gradientEvidence"],
                    "captureFacts": capture_facts,
                    "clip": initial["clip"], "pageErrors": page_errors,
                    "screenshot": str(screenshot_path),
                }, indent=2), encoding="utf-8")
                assert candidate is not None, {"case": case, "raw": initial}
                if case == "acute-miter":
                    assert initial["attrs"]["linejoin"] == "miter", initial["attrs"]
                    assert float(initial["attrs"]["miterlimit"]) == 4, initial["attrs"]
                    assert 1 < initial["miterGeometry"]["ratio"] < 4, initial
                    assert candidate["stroke"] and not candidate["fill"] and candidate["outside"], candidate
                    assert candidate["naturalWinner"] == "path" and candidate["underboundWinner"] is None, candidate
                else:
                    assert candidate["pathHit"], candidate
                    expected_marker_paint = (
                        case != "transparent-marker-last" and not case.endswith("gradient-hidden")
                    )
                    assert candidate["markerPaintVisible"] is expected_marker_paint, candidate
                    if "gradient" in case:
                        stops = [stop for gradient in initial["gradientEvidence"]
                                 for stop in gradient["stops"]]
                        assert stops, initial
                        assert any(float(stop["opacity"]) == 0 for stop in stops), initial
                        assert any(float(stop["opacity"]) > 0 for stop in stops) is (
                            not case.endswith("hidden")
                        ), initial
                    if case.endswith("independent-stroke"):
                        assert candidate["strokeEvidence"]["stroke"], candidate
                        assert float(candidate["strokeEvidence"]["strokeOpacity"]) == 1, candidate
                        if case.startswith("custom-"):
                            assert float(candidate["strokeEvidence"]["fillOpacity"]) == 0, candidate
                    marker_entry = next(entry for entry in initial["entries"]
                                        if entry.get("kind") != "path")
                    assert marker_entry["traceIndex"] >= 0, marker_entry
                    marker_order = marker_entry["paintOrder"]
                    if path_front:
                        assert candidate["pathOrder"] > marker_order, candidate
                    elif not equal_order:
                        assert marker_order > candidate["pathOrder"], candidate
                page.mouse.click(candidate["x"], candidate["y"])
                try:
                    page.wait_for_function("window.__paintProbe.events.length === 1", timeout=5_000)
                except Exception as error:
                    diagnostic = page.evaluate(r"""({x,y}) => {
                      const {gd,state,pathEntry,path,geo,rect}=window.__paintProbe,
                        px=x-rect.left-geo.xaxis._offset,py=y-rect.top-geo.yaxis._offset,
                        hit=window.StarplotScene._gridPickHit(state.entries,geo.xaxis,geo.yaxis,
                          geo.clipPoints,px,py,x,y);
                      return {events:window.__paintProbe.events,domClicks:window.__paintProbe.domClicks,
                        physical:state.physicalClick,retired:state.retiredPhysicalClick,
                        capture:state.clickCapture,installed:state.installed,
                        wrapper:gd.emit===state.emitWrapper,entries:state.entries.map(entry=>({kind:entry.kind,
                          layerId:entry.layerId,curveNumber:entry.curveNumber,paintOrder:entry.paintOrder,
                          traceIndex:entry.trace?gd.data.indexOf(entry.trace):null})),
                        exact:hit&&{kind:hit.entry.kind,curveNumber:hit.entry.curveNumber,
                          index:hit.index,layerId:hit.entry.layerId},point:{x,y,px,py},
                        target:document.elementFromPoint(x,y)?.outerHTML?.slice(0,400),
                        pageData:gd.data.map((trace,index)=>({index,type:trace.type,mode:trace.mode,
                          meta:trace.meta,customdata:trace.customdata?.[0],x:trace.x?.[0],y:trace.y?.[0]}))};
                    }""", candidate)
                    page.screenshot(path=str(screenshot_path), full_page=True)
                    raw_path.write_text(json.dumps({"case":case,"candidate":candidate,
                      "diagnostic":diagnostic,"pageErrors":page_errors,
                      "screenshot":str(screenshot_path)},indent=2),encoding="utf-8")
                    raise AssertionError(f"browser click did not reach normalized consumer: {diagnostic}; raw={raw_path}") from error
                event = page.evaluate("() => structuredClone(window.__paintProbe.events[0])")
                if case != "acute-miter":
                    expected_rgb = [0, 0, 255] if expected_id == "m:17" else [255, 0, 0]
                    if case.endswith("gradient-visible"):
                        assert pixel_rgb[0] > 5 and pixel_rgb[2] < 250, {
                            "actualRGB": pixel_rgb, "event": event, "raw": str(raw_path)}
                    else:
                        assert pixel_rgb == expected_rgb, {"expectedRGB": expected_rgb,
                            "actualRGB": pixel_rgb, "event": event, "raw": str(raw_path)}
                if case in ("equal-marker-first", "equal-marker-last",
                            "transparent-marker-last"):
                    raw_path.write_text(json.dumps({
                        "case": case, "dpr": 1, "browserVersion": browser.version,
                        "sceneHash": exported.scene_hash, "candidate": candidate,
                        "event": event, "pixelRGBAtOverlap": pixel_rgb,
                        "entries": initial["entries"], "bounds": initial["bounds"],
                        "clip": initial["clip"], "pageErrors": page_errors,
                        "screenshot": str(screenshot_path),
                    }, indent=2), encoding="utf-8")
                assert event["id"] == expected_id, {"case": case, "event": event, "candidate": candidate}
                if expected_id == "m:17":
                    assert event["curveNumber"] == -1 and event["pointIndex"] == -1, event
                    assert event["dataType"] == "starplot-native-path" and not event["realTraceAnchor"], event
                else:
                    assert event["curveNumber"] >= 0 and event["pointIndex"] == 0, event
                    assert event["realTraceAnchor"], event
                page.screenshot(path=str(screenshot_path), full_page=True)
                raw_path.write_text(json.dumps({
                    "case": case, "dpr": 1, "browserVersion": browser.version,
                    "sceneHash": exported.scene_hash, "candidate": candidate, "event": event,
                    "entries": initial["entries"], "pathCount": initial["pathCount"],
                    "bounds": initial["bounds"], "attrs": initial["attrs"],
                    "miterGeometry": initial["miterGeometry"],
                    "pixelRGBAtOverlap": pixel_rgb,
                    "gradientEvidence": initial["gradientEvidence"],
                    "captureFacts": capture_facts,
                    "clip": initial["clip"], "pageErrors": page_errors,
                    "screenshot": str(screenshot_path),
                }, indent=2), encoding="utf-8")
                assert not page_errors, {"pageErrors": page_errors, "raw": str(raw_path)}
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize("shape", ["rotated-ellipse", "rotated-rectangle"])
def test_rotated_true_size_dso_shapes_dispatch_browser_identity(tmp_path, monkeypatch, shape):
    """Public ellipse/rectangle DSO branches are real exact-hit SVG paths."""
    from playwright.sync_api import sync_playwright
    from shapely import Point

    from starplot import Miller
    from starplot.cli import create_server
    from starplot.interactive import InteractiveMapPlot
    from starplot.interactive.web_export import export_scene_html
    from starplot.plotters import dsos as dsos_module
    from tests.test_interactive.test_plots import _DsoResults, _true_size_dso_row

    monkeypatch.setattr(dsos_module, "load", lambda **kwargs: _DsoResults([
        _true_size_dso_row(Point(45, 5), maj_ax=12.0, min_ax=6.0, angle=37.0),
    ]))
    plot = InteractiveMapPlot(
        projection=Miller(), ra_min=30, ra_max=60, dec_min=-10, dec_max=20,
        resolution=300,
    )
    if shape == "rotated-rectangle":
        plot.style.dso_galaxy.marker.symbol = "square"
    plot.dsos(where_labels=False, legend_labels=None)
    output = tmp_path / f"{shape}.html"
    exported = export_scene_html(plot.compile_scene(), output, data_mode="inline")
    server = create_server(tmp_path, host="127.0.0.1", port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()

    try:
        with sync_playwright() as playwright:
            executable = _chrome_path()
            browser = playwright.chromium.launch(
                **({"executable_path": executable} if executable else {}), headless=True,
            )
            try:
                page = browser.new_page(viewport={"width": 1000, "height": 800},
                                        device_scale_factor=1)
                errors = []
                page.on("pageerror", lambda error: errors.append(error.stack or str(error)))
                page.goto(f"http://127.0.0.1:{server.server_address[1]}/{output.name}",
                          wait_until="load", timeout=120_000)
                page.wait_for_function(
                    "document.body.dataset.starplotRendered === 'true' "
                    "|| document.body.dataset.starplotError !== undefined",
                    timeout=30_000,
                )
                assert page.locator("body").get_attribute("data-starplot-error") is None
                point = page.evaluate(r"""() => {
                  const gd=document.querySelector('#starplot-chart'),state=gd._starplotGridPick,
                    entries=state.entries.pathIndex.entries,entry=entries[0],
                    path=entry.leaf.pathElement,box=path.getBBox(),ctm=path.getScreenCTM();
                  gd.on('plotly_click',event=>{
                    const hit=event?.points?.[0];
                    window.__shapeClick={id:hit?.customdata?.[entry.names.indexOf('object_id')],
                      customdata:hit?.customdata,fields:entry.names,curveNumber:hit?.curveNumber,
                      pointIndex:hit?.pointIndex};
                  });
                  for(let iy=1;iy<10;iy++)for(let ix=1;ix<10;ix++){
                    const local=new DOMPoint(box.x+box.width*ix/10,box.y+box.height*iy/10);
                    if(!path.isPointInFill(local))continue;
                    const screen=local.matrixTransform(ctm);
                    return {x:screen.x,y:screen.y,rows:entry.leaf.spec.paths.reduce(
                      (n,item)=>n+item.points.length,0),pathCount:entry.leaf.spec.paths.length,
                      dBytes:new TextEncoder().encode(path.getAttribute('d')).length,
                      indexLeaves:entries.length};
                  }
                  return null;
                }""")
                assert point is not None, shape
                page.mouse.click(point["x"], point["y"])
                page.wait_for_function("window.__shapeClick !== undefined", timeout=5_000)
                event = page.evaluate("() => structuredClone(window.__shapeClick)")
                assert event["id"] == "m:17", {"shape": shape, "event": event}
                assert event["curveNumber"] == -1 and event["pointIndex"] == -1, event
                raw_path = tmp_path / f"{shape}-raw.json"
                screenshot_path = tmp_path / f"{shape}.png"
                raw_path.write_text(json.dumps({
                    "shape": shape, "browserVersion": browser.version,
                    "sceneHash": exported.scene_hash, "path": point,
                    "event": event, "pageErrors": errors,
                    "screenshot": str(screenshot_path),
                }, indent=2), encoding="utf-8")
                page.screenshot(path=str(screenshot_path), full_page=True)
                assert not errors, {"pageErrors": errors, "raw": str(raw_path)}
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize(
    ("catalog_field", "catalog_id", "ra", "dec", "expected_id"),
    [
        ("ngc", "6523", 270.922, -24.3802, "m:8"),
        ("ic", "1848", 42.7941, 60.4025, "ic:1848"),
        ("ngc", "3372", 161.2855, -59.8667, "ngc:3372"),
    ],
)
def test_actual_catalog_true_size_path_index_cost_and_identity(
    tmp_path, catalog_field, catalog_id, ra, dec, expected_id,
):
    """Measure the actual cached-catalog SVG paths and indexed event path."""
    from playwright.sync_api import sync_playwright

    from starplot import Miller, _
    from starplot.cli import create_server
    from starplot.interactive import InteractiveMapPlot
    from starplot.interactive.web_export import export_scene_html

    plot = InteractiveMapPlot(
        projection=Miller(), ra_min=ra - 8, ra_max=ra + 8,
        dec_min=max(-89, dec - 8), dec_max=min(89, dec + 8), resolution=600,
    )
    plot.dsos(where=[getattr(_, catalog_field) == catalog_id],
              where_labels=False, legend_labels=None)
    output = tmp_path / f"catalog-{catalog_id}.html"
    scene = plot.compile_scene()
    # Catalog hit-testing must not depend on the availability of a public CDN.
    exported = export_scene_html(scene, output, library_mode="directory")
    server = create_server(tmp_path, host="127.0.0.1", port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    raw_path = tmp_path / f"catalog-{catalog_id}-raw.json"

    try:
        with sync_playwright() as playwright:
            executable = _chrome_path()
            browser = playwright.chromium.launch(
                **({"executable_path": executable} if executable else {}), headless=True,
            )
            try:
                page = browser.new_page(
                    viewport={"width": 1100, "height": 850}, device_scale_factor=1,
                )
                errors = []
                page.on("pageerror", lambda error: errors.append(error.stack or str(error)))
                page.goto(f"http://127.0.0.1:{server.server_address[1]}/{output.name}",
                          wait_until="load", timeout=120_000)
                page.wait_for_function(
                    "document.body.dataset.starplotRendered === 'true' "
                    "|| document.body.dataset.starplotError !== undefined",
                    timeout=30_000,
                )
                assert page.locator("body").get_attribute("data-starplot-error") is None
                page.evaluate(r"""() => {
                  const gd=document.querySelector('#starplot-chart'), state=gd._starplotGridPick,
                    entries=state.entries.pathIndex.entries;
                  window.__catalogProbe={gd,state,entries,events:[]};
                  document.addEventListener('click',()=>{window.__catalogProbe.started=performance.now()},true);
                  gd.on('plotly_click',event=>{
                    const point=event?.points?.[0];
                    window.__catalogProbe.events.push({id:point?.customdata?.[
                      window.__catalogProbe.entries[0].names.indexOf('object_id')],
                      curveNumber:point?.curveNumber,pointIndex:point?.pointIndex,
                      elapsedMs:performance.now()-window.__catalogProbe.started,
                      fields:window.__catalogProbe.entries[0].names,
                      customdata:point?.customdata});
                  });
                }""")
                result = page.evaluate(r"""() => {
                  const {gd,state,entries}=window.__catalogProbe,
                    geo=state.geometryFn(), rect=gd.getBoundingClientRect();
                  const inside=(x,y,poly)=>{
                    let hit=false;
                    for(let i=0,j=poly.length-1;i<poly.length;j=i++){
                      const [xi,yi]=poly[i],[xj,yj]=poly[j];
                      if(((yi>y)!==(yj>y))&&x<(xj-xi)*(y-yi)/(yj-yi)+xi)hit=!hit;
                    }
                    return hit;
                  };
                  let point=null;
                  for(const entry of entries){
                    const path=entry.leaf.pathElement, box=path.getBBox(), ctm=path.getScreenCTM();
                    for(let iy=1;iy<10&&!point;iy++)for(let ix=1;ix<10&&!point;ix++){
                      const local=new DOMPoint(box.x+box.width*ix/10,box.y+box.height*iy/10);
                      if(!path.isPointInFill(local))continue;
                      const screen=local.matrixTransform(ctm),px=screen.x-rect.left-geo.xaxis._offset,
                        py=screen.y-rect.top-geo.yaxis._offset;
                      if(!inside(px,py,geo.clipPoints))continue;
                      point={x:screen.x,y:screen.y,px,py,entry};
                    }
                    if(point)break;
                  }
                  const query=point&&(()=>{
                    const start=performance.now();let hits=0;
                    for(let i=0;i<1000;i++){
                      const hit=window.StarplotScene._gridPickHit(state.entries,geo.xaxis,
                        geo.yaxis,geo.clipPoints,point.px,point.py,point.x,point.y);
                      if(hit?.entry.kind==='path')hits++;
                    }
                    return {iterations:1000,hits,elapsedMs:performance.now()-start};
                  })();
                  return {point:point&&{x:point.x,y:point.y,px:point.px,py:point.py},
                    query, index:{leafCount:entries.length,nodeCount:state.entries.pathIndex.nodeCount,
                      capacity:state.entries.pathIndex.bounds.length/4,
                      boundsBytes:state.entries.pathIndex.bounds.byteLength,
                      maxStrokeExtentPx:state.entries.pathIndex.maxStrokeExtentPx,
                      leaves:entries.map(entry=>({id:entry.fieldColumns[
                        entry.names.indexOf('object_id')][entry.row],rowCount:entry.leaf.layer.row_count,
                        vertexRows:entry.leaf.spec.paths.reduce((n,p)=>n+p.points.length,0),
                        dBytes:new TextEncoder().encode(entry.leaf.pathElement.getAttribute('d')).length,
                        pathCount:entry.leaf.spec.paths.length,
                        arrowBytes:entry.leaf.layer.byte_length}))}};
                }""")
                assert result["point"] is not None, result
                assert result["query"]["hits"] == 1000, result
                assert all(item["id"] == expected_id for item in result["index"]["leaves"]), result
                page.mouse.click(result["point"]["x"], result["point"]["y"])
                page.wait_for_function("window.__catalogProbe.events.length === 1", timeout=5_000)
                events = page.evaluate("() => structuredClone(window.__catalogProbe.events)")
                assert events[0]["id"] == expected_id, events
                assert events[0]["curveNumber"] == -1 and events[0]["pointIndex"] == -1, events
                raw = {"catalogQuery": {"field": catalog_field, "id": catalog_id,
                          "expectedActualObjectId": expected_id},
                       "browserVersion": browser.version, "pageErrors": errors,
                       "index": result["index"], "query": result["query"],
                       "event": events[0], "outputHtml": str(output),
                       "sceneHash": exported.scene_hash}
                raw_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
                page.screenshot(path=str(tmp_path / f"catalog-{catalog_id}.png"), full_page=True)
                assert not errors, {"pageErrors": errors, "raw": str(raw_path)}
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
