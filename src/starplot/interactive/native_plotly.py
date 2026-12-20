"""Conservative native Figure subset at its compiled, fixed viewport.

This is deliberately separate from the legacy calibration and HTML renderer.
Native clipping is fixed geometry, so navigation and responsive layout are NOT
supported. Editing ranges/dimensions on the returned Figure invalidates this
contract; export scale (DPR) does not. Unsupported paint is rejected in preflight.

P2b1b resolutions (measured with Kaleido PNG vs native CairoSVG rasters):
- text: refused. Plotly has no glyph-outline paint, so haloed labels cannot be
  expressed; plain text anchors to a box edge, not a baseline. Both are
  fail-closed here rather than approximated.
- markers 0 < size < 1 in dense (scattergl) batches: refused. GL rasterization
  drops subpixel markers entirely while native paints fractional coverage.
- Kaleido scale > 1 shrinks marker raster about 1px; marker widths are exact
  at scale == 1 in both Chrome DOM and Kaleido PNG probes.
"""

import html
import math

import numpy as np
from pydantic_extra_types.color import Color
from shapely.geometry import Polygon, box

from starplot.interactive.commands import CoordinateSpace
from starplot.interactive.native_display import REF, validate_native_display
from starplot.interactive.scene import InteractionPolicy

_ATTRS = {
    "fill",
    "stroke",
    "fill-opacity",
    "stroke-opacity",
    "stroke-width",
    "stroke-linecap",
    "stroke-linejoin",
    "opacity",
    "clip-path",
}
_SPARSE_LIMIT = 1000


def _fail(node, feature):
    raise NotImplementedError(
        f"Plotly Figure cannot represent native-display {feature} "
        f"(node={node['id']}, layer={node['layer']}, source={node['source_id']})"
    )


def _rgba(paint, alpha=1):
    if paint == "none":
        return "rgba(0,0,0,0)"
    r, g, b, a = Color(paint).as_rgb_tuple(alpha=True)
    return f"rgba({r},{g},{b},{a * alpha:g})"


def _xy(layer, axis):
    values = layer.data[axis]
    encoding = layer.coordinate_encoding.get(axis)
    return values if encoding is None else values * encoding.scale + encoding.origin


def _points(node):
    geometry = node["geometry"]
    if node["kind"] == "rect":
        x, y, w, h = (geometry[k] for k in ("x", "y", "width", "height"))
        values = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    else:
        values = geometry.get("points", [])
    _, _, _, _, tx, ty = node["matrix"]
    return [(x + tx, ty - y) for x, y in values]


def _rectangle(points, bounds):
    # Equality of the filled polygon alone accepts redundant/backtracking edges;
    # require the four actual corners, once each, in a simple ring as well.
    points = list(map(tuple, points))
    if points and points[0] == points[-1]:
        points.pop()
    x0, y0, x1, y1 = bounds
    return (
        len(points) == 4
        and set(points) == {(x0, y0), (x1, y0), (x1, y1), (x0, y1)}
        and Polygon(points).is_valid
        and Polygon(points).equals(box(*bounds))
    )


def render_native_figure(scene):
    """Preflight every node, then render without changing the native Scene."""
    if any(layer.metadata_schema is not None for layer in scene.layers):
        raise NotImplementedError("typed business metadata requires native HTML; standard Figure rendering is not supported")
    display = validate_native_display(
        scene.native_display, [s.id for s in scene.layers]
    )
    nodes = display["nodes"]
    for node in nodes:
        if node["kind"] == "image":
            _fail(node, "image overlay requires native HTML")
        if "fixed_anchor" in node["geometry"]:
            _fail(node, "fixed glyph anchor requires native HTML")
    if display.get("paint_surface") == "unified-leaf":
        _fail(nodes[0], "unified-leaf paint surface requires native HTML")
    import plotly.graph_objects as go
    for node in nodes:
        if "attachment" in node["geometry"]:
            _fail(node, "data text attachment requires native HTML")
    if not nodes:
        raise ValueError("native Figure requires a root viewport")
    root = nodes[0]
    viewport = scene.viewport
    width, height = viewport["reference_width"], viewport["reference_height"]
    b = viewport["data_bounds"]
    bounds = (b["x_min"], b["y_min"], b["x_max"], b["y_max"])
    if (
        root["kind"] != "svg"
        or root["geometry"] != {"width": width, "height": height}
        or not math.isclose(
            viewport.get("source_axes_width") or -1,
            bounds[2] - bounds[0],
            abs_tol=1e-6,
        )
        or not math.isclose(
            viewport.get("target_axes_width") or -1,
            bounds[2] - bounds[0],
            abs_tol=1e-6,
        )
    ):
        _fail(root, "rescaled/nonpixel viewport")
    layers = {layer.id: layer for layer in scene.layers}
    inherited, clips = {}, {}
    paper = axes = "rgba(0,0,0,0)"
    seen_paint = False
    seen_backgrounds = set()
    # Pass 1 — representability.  Every refusal check runs here while only
    # vectorized column work (no per-row color/hover materialization) is
    # done, so an unrepresentable node late in the plan fails in O(nodes)
    # instead of after the earlier layers' million-row payload builds.
    contexts = []
    for node in nodes:
        attrs = node["attrs"]
        if set(attrs) - _ATTRS:
            _fail(node, f"CSS attributes {sorted(set(attrs) - _ATTRS)}")
        if attrs.get("opacity", 1) != 1:
            _fail(node, "isolated opacity")
        if tuple(node["matrix"][:4]) != (1, 0, 0, -1):
            _fail(node, "scaled/rotated transform")
        effective = {
            **inherited.get(node["parent"], {}),
            **{k: v for k, v in attrs.items() if k not in {"opacity", "clip-path"}},
        }
        inherited[node["id"]] = effective
        clip = clips.get(node["parent"])
        if "clip-path" in attrs:
            ref = REF.fullmatch(attrs["clip-path"])[1]
            definition = display["definitions"][ref]
            _, _, _, _, tx, ty = node["matrix"]
            points = [(x + tx, ty - y) for x, y in definition["geometry"]["points"]]
            if not _rectangle(points, bounds):
                _fail(node, f"non-viewport clip {ref}")
            if clip is not None and clip != ref:
                _fail(node, "nested differing clips")
            clip = ref
        clips[node["id"]] = clip
        for value in effective.values():
            if isinstance(value, str) and REF.fullmatch(value):
                _fail(node, "gradient paint")
        if node["kind"] == "svg":
            _, _, _, _, tx, ty = node["matrix"]
            g = node["geometry"]
            rect = (tx, ty - g["height"], tx + g["width"], ty)
            if rect not in [(0, 0, width, height), bounds]:
                _fail(node, "nested SVG viewport")
        if node["layer"] is None:
            continue
        layer = layers[node["layer"]]
        if (
            layer.space is not CoordinateSpace.DATA
            or layer.clip_id != clip
            or dict(layer.style.get("native_attrs", {})) != effective
            or layer.style.get("source_units") != "svg_pixels"
        ):
            _fail(node, "inconsistent native layer/style/clip")
        stroke_width = effective.get("stroke-width", 1)
        if effective.get("stroke", "none") == "none":
            stroke_width = 0
        if stroke_width < 0:
            _fail(node, "negative stroke width")
        fill = _rgba(effective.get("fill", "black"), effective.get("fill-opacity", 1))
        if node["kind"] in {"rect", "polygon"} and stroke_width == 0 and not seen_paint:
            points = _points(node)
            background = (
                "paper"
                if clip is None and _rectangle(points, (0, 0, width, height))
                else (
                    "axes" if clip is not None and _rectangle(points, bounds) else None
                )
            )
            if background and background not in seen_backgrounds:
                seen_backgrounds.add(background)
                if background == "paper":
                    paper = fill
                else:
                    axes = fill
                continue
        seen_paint = True
        if clip is None:
            _fail(node, "unclipped primitive outside the proven viewport")
        context = {
            "node": node,
            "layer": layer,
            "effective": effective,
            "stroke_width": stroke_width,
        }
        if node["kind"] in {"markers", "circle"}:
            if node["geometry"].get("pick_only"):
                # Pick-only batches exist only as HTML pick surfaces; their
                # paint comes from sibling symbol elements.
                continue
            if node["geometry"].get("dense"):
                # Leaf-plane batches (e.g. gradient fills) have no Figure-path
                # equivalent; to_figure() is the fail-closed subset.
                _fail(node, "leaf-plane marker batch")
            symbol = node["geometry"].get("symbol", "circle")
            if symbol not in {"circle", "square"}:
                _fail(node, f"compound/unsupported symbol {symbol}")
            size = np.asarray(layer.data["size"], dtype=float)
            if not np.all(np.isfinite(size)) or np.any(size < 0):
                _fail(node, "invalid pixel diameter")
            x, y = _xy(layer, "x"), _xy(layer, "y")
            if node["kind"] == "markers":
                precision = node["geometry"]["precision"]
                if symbol == "circle":
                    size = 2 * np.round(size / 2, precision)
                else:
                    _, _, _, _, tx, ty = node["matrix"]
                    x = np.round(x - tx - size / 2, precision) + size / 2 + tx
                    y = ty - np.round(ty - y - size / 2, precision) - size / 2
            dense = layer.data.row_count > _SPARSE_LIMIT
            if dense and np.any((size > 0) & (size < 1)):
                _fail(node, "dense subpixel marker rasterization")
            # Zero geometry is invisible in native SVG even with a stroke.
            # Removing only zero rows also eliminates GL's phantom hover target.
            rows = np.flatnonzero(size > 0)
            if not len(rows):
                continue
            palette = layer.palette or scene.palettes[layer.style["palette_id"]]
            if any(REF.fullmatch(p) for p in palette):
                _fail(node, "gradient marker palette")
            context.update(
                kind="markers",
                x=x,
                y=y,
                size=size,
                rows=rows,
                symbol=symbol,
                dense=dense,
                palette=palette,
                fill=fill,
            )
        elif node["kind"] in {"line", "polyline", "rect", "polygon"}:
            polygon = node["kind"] in {"rect", "polygon"}
            if node["kind"] == "polyline" and effective.get("fill", "black") != "none":
                _fail(node, "filled polyline")
            if polygon and not Polygon(_points(node)).is_valid:
                _fail(node, "non-simple polygon winding")
            if stroke_width and (
                effective.get("stroke-linecap", "butt") != "round"
                or (
                    (polygon or node["kind"] == "polyline")
                    and effective.get("stroke-linejoin", "miter") != "round"
                )
            ):
                _fail(node, "line cap/join")
            if layer.interaction is not InteractionPolicy.NONE:
                _fail(node, "sparse path interaction")
            x, y = _xy(layer, "x"), _xy(layer, "y")
            if polygon:
                if (
                    len(set(layer.data["polygon_id"])) > 1
                    or len(set(layer.data["ring_id"])) > 1
                ):
                    _fail(node, "compound polygon")
                if len(x):
                    x, y = np.r_[x, x[0]], np.r_[y, y[0]]
            elif len(set(layer.data["path_id"])) > 1:
                _fail(node, "split path")
            context.update(
                kind="path",
                x=x,
                y=y,
                polygon=polygon,
                stroke=_rgba(
                    effective.get("stroke", "none"),
                    effective.get("stroke-opacity", 1),
                ),
                fill=fill,
            )
        else:
            _fail(node, f"{node['kind']} geometry/baseline")
        contexts.append(context)
    # Pass 2 — payload emission; only reached when every node is
    # representable, so per-row colors/hover text are never wasted work.
    traces = []
    for context in contexts:
        node, layer, effective = (
            context["node"],
            context["layer"],
            context["effective"],
        )
        stroke_width = context["stroke_width"]
        common = dict(
            name=layer.group_id,
            legendgroup=layer.group_id,
            showlegend=False,
            hoverinfo="skip",
            meta={"starplot_layer_id": layer.id, "starplot_native_node": node["id"]},
        )
        if context["kind"] == "markers":
            x, y, size, rows, palette = (
                context["x"],
                context["y"],
                context["size"],
                context["rows"],
                context["palette"],
            )
            opacity = layer.data["opacity"]
            stroke = _rgba(
                effective.get("stroke", "none"),
                effective.get("stroke-opacity", 1),
            )
            colors = [
                _rgba(
                    palette[int(layer.data["color_index"][i])],
                    effective.get("fill-opacity", 1) if opacity[i] == 1 else opacity[i],
                )
                for i in rows
            ]
            common["meta"]["starplot_source_rows"] = rows.tolist()
            if layer.interaction is not InteractionPolicy.NONE:
                common.update(
                    customdata=[
                        [layer.data[key][i] for key in layer.hover_fields] for i in rows
                    ]
                    if layer.hover_fields
                    else None,
                    text=[
                        "<br>".join(
                            f"{html.escape(key)}: {html.escape(str(layer.data[key][i]))}"
                            for key in layer.hover_fields
                        )
                        for i in rows
                    ],
                    hoverinfo="all",
                    hovertemplate="%{text}<extra></extra>",
                )
            traces.append(
                dict(
                    type="scattergl" if context["dense"] else "scatter",
                    x=x[rows],
                    y=y[rows],
                    mode="markers",
                    **common,
                    **(
                        {}
                        if context["dense"]
                        else {"cliponaxis": True, "zorder": len(traces)}
                    ),
                    marker=dict(
                        size=size[rows],
                        sizemode="diameter",
                        sizeref=1,
                        sizemin=0,
                        symbol=context["symbol"],
                        color=colors,
                        opacity=1,
                        line=dict(color=stroke, width=stroke_width),
                    ),
                )
            )
        else:
            traces.append(
                dict(
                    type="scatter",
                    x=context["x"],
                    y=context["y"],
                    mode="lines",
                    **common,
                    zorder=len(traces),
                    line=dict(
                        color=context["stroke"],
                        width=stroke_width,
                        simplify=False,
                    ),
                    fill="toself" if context["polygon"] else None,
                    fillcolor=context["fill"] if context["polygon"] else None,
                )
            )
    if any(t["type"] == "scattergl" for t in traces) and len(traces) > 1:
        _fail(root, "multiple paint planes/dense interleaving")
    # No Figure or partial output exists until the entire descriptor is accepted.
    figure = go.Figure(data=traces)
    figure.update_layout(
        width=width,
        height=height,
        autosize=False,
        dragmode=False,
        showlegend=False,
        paper_bgcolor=paper,
        plot_bgcolor=axes,
        margin=dict(
            l=bounds[0],
            r=width - bounds[2],
            t=height - bounds[3],
            b=bounds[1],
            autoexpand=False,
        ),
        xaxis=dict(
            range=[bounds[0], bounds[2]],
            visible=False,
            fixedrange=True,
            autorange=False,
        ),
        yaxis=dict(
            range=[bounds[1], bounds[3]],
            visible=False,
            fixedrange=True,
            autorange=False,
        ),
        meta={
            "starplot_native_limitations": {
                "navigation": "disabled",
                "resize": "unsupported; retain compiled width/height and ranges",
                "text": "unsupported; Plotly cannot express glyph baselines or "
                "stroke halo paint order",
                "subpixel_markers": "refused in dense batches; GL drops < 1px "
                "paint that native renders",
                "native_display_version": 1,
            }
        },
    )
    return figure
