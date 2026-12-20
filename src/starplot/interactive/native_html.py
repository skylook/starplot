"""Preflight gate for the browser-native Plotly renderer (P2b3b).

The standalone HTML path keeps the same security boundary as the fixed Figure
subset, then relaxes what the browser runtime can honor exactly:

* clipped paint leaves are ``circle``/``square`` marker batches (sparse Plotly
  traces or order-exact dense SVG chunks) plus ``text``, ``line``/``polyline``,
  ``polygon``/``rect``, and ``circle``/``ellipse`` glyphs injected as verbatim SVG leaves;
* unclipped leaves paint in a figure-fixed paper plane the same way;
* one shared data-bound clip polygon, opacity groups, and gradient paint
  servers are supported; transforms stay flip-only except a pure
  ``rotate(angle, x, y)`` about an element's own anchor, which folds into a
  flip*rotation matrix that text/ellipse/path/circle/group leaves still
  render exactly;
* opted-in data-plane polygon paths may carry object identity through a bounded
  browser-only exact SVG picker; other interactive non-marker leaves,
  unsupported marker symbols, nested differing clips, scaled transforms, and
  unknown CSS fail closed with
  node/layer/clip detail.

No output is produced until the whole descriptor is accepted.
"""

import bisect
import math
import numbers
import re
from itertools import pairwise

import numpy as np
from shapely import STRtree
from shapely import box as shapely_box
from shapely.geometry import Polygon

from starplot.interactive.commands import CoordinateSpace
from starplot.interactive.native_display import REF, validate_native_display
from starplot.interactive.scene import (
    CoordinateEncodingKind,
    InteractionPolicy,
)

# Above the sparse Plotly SVG trace threshold, marker batches use the
# order-exact native dense path renderer rather than dropping rows.
NATIVE_HTML_MAX_MARKER_ROWS = 1000

# Order-exact dense paint chunking emits one <path> element per chunk; a
# pathological overlap graph degenerates into per-row paths, so bound the
# element count and fail closed instead of hanging the tab.  Mirrors
# NATIVE_MAX_DENSE_PATHS in plotly-scene-adapter.js.
NATIVE_MAX_DENSE_PATHS = 65536

# Preflight level engine bounds: the cell-grid candidate enumeration
# materialises candidate pairs in row batches, so the cumulative budget
# caps peak memory before the exact test runs; past it the bucketed
# cell probe (which mirrors the browser's own probe order) takes over
# at higher CPU cost.
_DENSE_PAIR_BUDGET = 30_000_000
# Raw neighbourhood membership (pre-extent-test) above this volume goes
# to the spatial-index engine instead: the cells are sized by the
# largest extent, so a few oversized rows can inflate neighbourhoods to
# where enumerating them costs more memory than the index.
_DENSE_RAW_BUDGET = 60_000_000
_DENSE_ENUM_BATCH = 262_144


def _dense_levels_grid(x, y, rx, ry, cell, square, key_ids, gradient, flat):
    """Overlap-DAG levels via the bucketed cell probe the browser uses.

    A cell keeps its rows in per-level buckets so the overlap check can
    start at the deepest bucket and stop at the first hit, which keeps a
    coincident pile O(1) per row where a flat candidate list degrades to
    O(n^2).  Returns the levels and the populated grid so the flat-cap
    pass can reuse the same cell membership.
    """
    count = len(x)
    levels = np.ones(count, dtype=np.int64)
    grid = {}
    for r in range(count):
        xr = x[r]
        yr = y[r]
        rxr = rx[r]
        ryr = ry[r]
        best = 0
        cx0 = math.floor((xr - rxr) / cell)
        cy0 = math.floor((yr - ryr) / cell)
        cx1 = math.floor((xr + rxr) / cell)
        cy1 = math.floor((yr + ryr) / cell)
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                centry = grid.get((cx, cy))
                if centry is None or centry["keys"][-1] < best:
                    continue
                for bucket_level in reversed(centry["keys"]):
                    if bucket_level < best:
                        break
                    for m, _key, _flat in centry["by"][bucket_level]:
                        dx = xr - x[m]
                        dy = yr - y[m]
                        sxr = rxr + rx[m]
                        syr = ryr + ry[m]
                        if square:
                            hit = abs(dx) <= sxr and abs(dy) <= syr
                        else:
                            hit = (dx / sxr) ** 2 + (dy / syr) ** 2 <= 1
                        if hit:
                            best = bucket_level
                            break
        level = best + 1
        levels[r] = level
        key = -(r + 1) if gradient[r] else int(key_ids[r])
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                centry = grid.get((cx, cy))
                if centry is None:
                    centry = {"by": {}, "keys": [], "flat": False}
                    grid[(cx, cy)] = centry
                centry["flat"] = centry["flat"] or bool(flat[r])
                bucket = centry["by"].get(level)
                if bucket is None:
                    bucket = []
                    centry["by"][level] = bucket
                    bisect.insort(centry["keys"], level)
                bucket.append((r, key, bool(flat[r])))
    return levels, grid


def _dense_cap_cell(caps, lv_s, keys_s, rows_s, flat_s):
    """Apply one cell's cap contributions: each flat entry's cap is the
    smallest level strictly above its own reached by a different key, so
    same-level neighbours never cap one another.  Entries arrive sorted
    ascending by level; the pass walks them from the deepest down."""
    size = len(lv_s)
    if size < 2:
        return
    above = {}
    i = size
    while i:
        batch = lv_s[i - 1]
        j0 = i
        while j0 and lv_s[j0 - 1] == batch:
            j0 -= 1
        for k in range(j0, i):
            if not flat_s[k]:
                continue
            for ok, ol in above.items():
                if ok != keys_s[k] and ol < caps[rows_s[k]]:
                    caps[rows_s[k]] = ol
        for k in range(j0, i):
            pk = keys_s[k]
            if pk not in above or batch < above[pk]:
                above[pk] = batch
        i = j0


def _compact_cell_bounds(bounds):
    """Store already-floored comparison-only cells without losing integers.

    Packed keys and fallback extent arithmetic deliberately remain int64.
    Narrowing these bounds changes neither floating geometry nor grid phase.
    """
    low, high = bounds.min(initial=0), bounds.max(initial=0)
    for dtype in (np.int16, np.int32):
        limit = np.iinfo(dtype)
        if limit.min <= low and high <= limit.max:
            return bounds.astype(dtype)
    return bounds


def _dense_cell_bound(values, radius, cell, *, upper):
    """Build exact compact extent cells without catalog-sized scratch.

    Observe the original floored-int64 range before selecting storage, then
    recompute into one destination. Both passes release each bounded tile
    before the next expression; even a late extreme determines the dtype.
    """
    def tile_bound(start, end):
        if upper:
            return np.floor((values[start:end] + radius[start:end]) / cell).astype(
                np.int64
            )
        return np.floor((values[start:end] - radius[start:end]) / cell).astype(
            np.int64
        )

    count = len(values)
    low = high = 0
    for start in range(0, count, _DENSE_ENUM_BATCH):
        end = min(start + _DENSE_ENUM_BATCH, count)
        bounds = tile_bound(start, end)
        low = min(low, bounds.min(initial=0))
        high = max(high, bounds.max(initial=0))
        del bounds
    dtype = np.int64
    for candidate in (np.int16, np.int32):
        limit = np.iinfo(candidate)
        if limit.min <= low and high <= limit.max:
            dtype = candidate
            break
    result = np.empty(count, dtype=dtype)
    for start in range(0, count, _DENSE_ENUM_BATCH):
        end = min(start + _DENSE_ENUM_BATCH, count)
        bounds = tile_bound(start, end)
        result[start:end] = bounds
        del bounds
    return result


def _dense_flat_caps(
    caps,
    flat,
    key_ids,
    gradient,
    levels,
    x,
    y,
    rx,
    ry,
    cell,
    grid,
    centre_grid=None,
):
    """Second pass of the browser plan: cap(r) is the shallowest level
    above level(r) that any different-key row sharing an extent cell
    reaches - a superset of the painted-extent overlaps, so the window
    tightens but never breaks.  Cells without a flat row cannot cap
    anything.

    ``centre_grid`` reuses the level pass's sorted centre-cell index
    when one was built: an extent covers at most +-1 cell around its
    centre (the cell side is twice the largest extent), so rows sharing
    an extent cell have centres within +-2 cells, and a 5x5
    neighbourhood enumeration is a superset of the sharing set.  The
    exact extent-range overlap test on those candidates reproduces the
    per-cell grouping exactly; when the enumeration would exceed the
    pair budget the bounded extent expansion below takes over."""
    if grid is not None:
        for centry in grid.values():
            if not centry["flat"]:
                continue
            entries = np.asarray(
                [
                    (bucket_level, key, r, is_flat)
                    for bucket_level, bucket in centry["by"].items()
                    for r, key, is_flat in bucket
                ]
            )
            order_e = np.argsort(entries[:, 0], kind="stable")
            _dense_cap_cell(
                caps,
                entries[order_e, 0],
                entries[order_e, 1],
                entries[order_e, 2].astype(np.int64),
                entries[order_e, 3].astype(bool),
            )
        return
    flat_rows = np.flatnonzero(flat & ~gradient).astype(np.int32)
    if flat_rows.size and centre_grid is not None:
        cx, cy, key_s, order_k = centre_grid
        # Cap updates commute; reuse centre-cell order for coherent binary
        # searches without changing any row's paint level or identity.
        flat_rows = order_k[flat[order_k] & ~gradient[order_k]].astype(np.int32)
        ex0 = _dense_cell_bound(x, rx, cell, upper=False)
        ex1 = _dense_cell_bound(x, rx, cell, upper=True)
        ey0 = _dense_cell_bound(y, ry, cell, upper=False)
        ey1 = _dense_cell_bound(y, ry, cell, upper=True)
        fcx, fcy = cx[flat_rows], cy[flat_rows]
        order_k32 = order_k.astype(np.int32)
        seen = 0
        budget_exhausted = False
        n_flat = flat_rows.size
        for oy in (-2, -1, 0, 1, 2):
            if budget_exhausted:
                break
            for ox in (-2, -1, 0, 1, 2):
                for start in range(0, n_flat, _DENSE_ENUM_BATCH):
                    end = min(start + _DENSE_ENUM_BATCH, n_flat)
                    nkey = ((fcx[start:end] + ox) << 32) | (
                        (fcy[start:end] + oy) & 0xFFFFFFFF
                    )
                    lo = np.searchsorted(key_s, nkey)
                    hi = np.searchsorted(key_s, nkey, side="right")
                    seg = hi - lo
                    total = int(seg.sum())
                    if total > _DENSE_PAIR_BUDGET:
                        budget_exhausted = True
                        break
                    if total == 0:
                        continue
                    reps = np.repeat(flat_rows[start:end], seg)
                    inner = np.arange(total, dtype=np.int32)
                    inner += np.repeat(
                        lo.astype(np.int32)
                        - (np.cumsum(seg, dtype=np.int32) - seg.astype(np.int32)),
                        seg,
                    )
                    cand = order_k32[inner]
                    del inner
                    share = (
                        (ex0[reps] <= ex1[cand])
                        & (ex0[cand] <= ex1[reps])
                        & (ey0[reps] <= ey1[cand])
                        & (ey0[cand] <= ey1[reps])
                    )
                    seen += int(share.sum())
                    if seen > _DENSE_PAIR_BUDGET:
                        del reps, cand, share
                        budget_exhausted = True
                        break
                    if share.any():
                        r_idx, m_idx = reps[share], cand[share]
                        lv_m = levels[m_idx]
                        key_m = (
                            np.where(
                                gradient[m_idx],
                                -(m_idx.astype(np.int64) + 1),
                                key_ids[m_idx],
                            )
                            if gradient.any()
                            else key_ids[m_idx]
                        )
                        good = (lv_m > levels[r_idx]) & (key_m != key_ids[r_idx])
                        np.minimum.at(caps, r_idx[good], lv_m[good])
                        del r_idx, m_idx, lv_m, key_m, good
                    del reps, cand, share
                if budget_exhausted:
                    break
        if not budget_exhausted:
            return
        del ex0, ex1, ey0, ey1, fcx, fcy, order_k32
        # Partial minima are a subset of the complete fallback's candidates;
        # reducing that full set below therefore gives the same final caps.
    cx0 = np.floor((x - rx) / cell).astype(np.int64)
    cx1 = np.floor((x + rx) / cell).astype(np.int64)
    cy0 = np.floor((y - ry) / cell).astype(np.int64)
    cy1 = np.floor((y + ry) / cell).astype(np.int64)
    ncx = cx1 - cx0 + 1
    ncy = cy1 - cy0 + 1
    n_cell = (ncx * ncy).astype(np.int64)
    rows_rep = np.repeat(np.arange(len(x), dtype=np.int32), n_cell)
    first = np.repeat(np.cumsum(n_cell) - n_cell, n_cell)
    offset = np.arange(rows_rep.size) - first
    ncxr = np.repeat(ncx, n_cell)
    cxs = np.repeat(cx0, n_cell) + offset % ncxr
    cys = np.repeat(cy0, n_cell) + offset // ncxr
    order_c = np.lexsort((rows_rep, cys, cxs))
    cxs, cys, rows_rep = cxs[order_c], cys[order_c], rows_rep[order_c]
    bounds = np.flatnonzero((np.diff(cxs) != 0) | (np.diff(cys) != 0)) + 1
    splits = np.concatenate(([0], bounds, [rows_rep.size]))
    for a, b in pairwise(splits):
        members = rows_rep[a:b]
        if members.size < 2 or not flat[members].any():
            continue
        lv = levels[members]
        if lv.min() == lv.max():
            continue
        keys = np.where(
            gradient[members], -(members.astype(np.int64) + 1), key_ids[members]
        )
        order_l = np.argsort(lv, kind="stable")
        lv_s, keys_s, rows_s = lv[order_l], keys[order_l], members[order_l]
        _dense_cap_cell(caps, lv_s, keys_s, rows_s, flat[rows_s])


def _decode_axis(values, encoding):
    """Mirror ``decodeCoordinate``: stored columns become data-space
    coordinates through ``value * scale + origin``."""
    if encoding is None or encoding.kind is CoordinateEncodingKind.ABSOLUTE_F64:
        return values
    decoded = np.array(values, dtype=np.float64, copy=True)
    decoded *= encoding.scale
    decoded += encoding.origin
    return decoded


def _dense_paint_chunk_count(
    x, y, size, color_index, opacity, palette, symbol, attrs, sx, sy
):
    """Count actual SVG paths emitted by an order-exact dense marker leaf.

    Mirror of ``_denseMarkerPlan`` in ``plotly-scene-adapter.js`` at the
    initial axis scale: ``x``/``y`` are decoded data-space coordinates and
    ``sx``/``sy`` convert screen-px marker extents into those units (px per
    data unit of the axes the leaf renders against).  A compound ``<path>``
    rasterizes all subpaths in one fill pass plus one stroke pass, so rows
    may share a path only when no painted-extent overlap could expose the
    batching.  Rows are leveled by the overlap DAG - level(r) is one
    deeper than the deepest overlapping predecessor - so rows at the same
    level can never overlap.  Translucent or stroked rows chunk by
    (style key, level), keeping members pairwise disjoint for free while
    chunk order paints every overlapping predecessor strictly first.
    Flat opaque rows instead get a window [level, cap), where cap is the
    shallowest deeper different-key overlapping successor, and share
    fewest chunk positions via an interval point cover - a single flat
    key collapses to one chunk even when its rows pile up.  ``url()``
    gradient fills still never merge because ``objectBoundingBox``
    resolves against the whole path.  The browser remains authoritative
    at the live render scale; this preflight exists so pathological
    scenes fail at export, not first paint.
    """
    stroke_width = float(attrs.get("stroke-width") or 0)
    stroked = str(attrs.get("stroke") or "none") != "none" and stroke_width > 0
    stroke_opacity = attrs.get("stroke-opacity")
    stroke_opacity = float(stroke_opacity) if stroke_opacity is not None else 1.0
    stroke_alpha = _palette_alpha(attrs.get("stroke") or "none") * stroke_opacity
    visible_stroke = stroked and stroke_alpha > 0
    # Mirrors NATIVE_DENSE_PATH_CHUNK and the outline/omitFill decisions in
    # _denseBuildLeaf. These affect DOM cost, not logical paint membership.
    path_chunk = 16384
    outline_capable = (
        symbol == "circle"
        and stroked
        and attrs.get("stroke-dasharray", "none") in (None, "", "none")
    )
    paint_order = str(attrs.get("paint-order") or "normal").lower().split()
    stroke_first = "stroke" in paint_order and (
        "fill" not in paint_order
        or paint_order.index("stroke") < paint_order.index("fill")
    )
    can_omit_fill = stroke_alpha >= 1 and not stroke_first
    pad = (stroke_width / 2 if stroked else 0) + 0.5
    # ``fill-opacity=0`` is a real value, not a missing attribute - the
    # ``or`` shortcut would read it as the default 1.
    fill_opacity_attr = attrs.get("fill-opacity")
    fill_opacity = float(fill_opacity_attr) if fill_opacity_attr is not None else 1.0
    # The style columns reduce to small lookup tables: a gradient row is
    # any row whose palette entry is a url() reference.
    gradient_lut = np.fromiter(
        (str(paint).startswith("url(") for paint in palette),
        dtype=bool,
        count=len(palette),
    )
    gradient = gradient_lut[np.asarray(color_index)]

    # Rows the browser drops at spec build (non-finite coordinates never
    # paint in native output either) contribute no chunks here either.
    finite = np.isfinite(x) & np.isfinite(y)
    if not finite.all():
        x, y = x[finite], y[finite]
        size, color_index, opacity = size[finite], color_index[finite], opacity[finite]
        gradient = gradient[finite]
    count = len(x)
    if count == 0:
        return 0
    # Match the browser's finite-row spec before deriving extents. Keep the
    # cell size conservative when unpainted rows are subsequently removed.
    half_pad = np.array(size, dtype=float, copy=True)
    half_pad *= 0.5
    half_pad += pad
    if sx == 1.0:
        rx = half_pad
    else:
        rx = half_pad / sx if sx == sy else half_pad.copy() / sx
    if sx == sy:
        ry = rx
    elif sy == 1.0:
        ry = half_pad
    else:
        half_pad /= sy
        ry = half_pad
    del half_pad
    cell = max(float(rx.max()), float(ry.max())) * 2 or 1.0

    # Every style key reduces to its (color,opacity) factor, encoded as a
    # single int so membership tests stay cheap; gradient rows share
    # their factor's id but the plan keys them per row, so a
    # gradient/gradient edge is always a different-key edge.
    alpha_ids = np.unique(opacity, return_inverse=True)[1]
    key_ids = color_index.astype(np.int64) * (int(alpha_ids.max()) + 1) + alpha_ids
    del alpha_ids
    alpha = np.where(opacity == 1, float(fill_opacity), opacity)
    # The palette paint's intrinsic alpha folds into each row's effective
    # alpha the same way the browser planner does: an rgba()/alpha-hex
    # paint is never opaque, and a none/transparent paint contributes no
    # painted extents at all.
    paint_alpha = np.fromiter(
        (_palette_alpha(paint) for paint in palette),
        dtype=float,
        count=len(palette),
    )
    effective_alpha = alpha * paint_alpha[np.asarray(color_index)]
    del alpha, paint_alpha
    # Fill-opacity never suppresses the independent stroke channel. Overall
    # opacity remains on the isolated SVG group, not on each row's paint.
    # Only rows with neither visible fill nor stroke emit no chunks; they
    # still stay on the wire for picking.
    painted = (effective_alpha > 0) | visible_stroke
    if not painted.all():
        x, y, size = x[painted], y[painted], size[painted]
        color_index = color_index[painted]
        opacity = opacity[painted]
        gradient = gradient[painted]
        key_ids = key_ids[painted]
        effective_alpha = effective_alpha[painted]
        rx = rx[painted]
        ry = rx if sx == sy else ry[painted]
        count = len(x)
        if count == 0:
            return 0
    # A compound <path> shares one fill-rule across all its subpaths:
    # under evenodd, coincident glyphs would cancel to holes where the
    # native per-element output stays painted, so the opaque union merge
    # is only valid under the nonzero default.
    evenodd = str(attrs.get("fill-rule") or "nonzero") == "evenodd"
    # ``not stroked`` keeps this a bool array: ``~`` on a Python bool is
    # ``-2``, which would silently turn later boolean masks into integer
    # index arrays.
    flat = ~gradient & (not stroked) & (not evenodd) & (effective_alpha >= 1)
    # These full-row construction temporaries are not needed by either pass.
    del finite, effective_alpha, painted, color_index, opacity
    square = symbol == "square"

    # Level engine: rows are bucketed by primary cell (their centre's
    # cell), then each row's overlap candidates are the members of its
    # nine-cell neighbourhood.  The cell side is twice the largest row
    # extent, so any pair whose painted extents could overlap has centres
    # within one cell of each other - the neighbourhood enumeration is a
    # superset of the true overlap set, and the exact ellipse/box test
    # below decides membership, so the edge set is identical to a full
    # spatial query.  A coincident pile would materialise n^2 pairs, so
    # primary-cell occupancy and a cumulative volume cap both guard the
    # memory before the bucketed cell probe takes over.
    grid = None
    cx = np.floor(x / cell).astype(np.int64)
    cy = np.floor(y / cell).astype(np.int64)
    # Cells outside int32 cannot be packed into a single int64 key
    # without collision risk; treat the layer as degenerate and let the
    # exact bucketed probe handle it.  The +-1 neighbour offsets also
    # need headroom inside the int32 range.
    _CELL_PACK_LIMIT = (1 << 31) - 1
    degenerate = bool(
        count == 0
        or (np.abs(cx).max(initial=0) >= _CELL_PACK_LIMIT)
        or (np.abs(cy).max(initial=0) >= _CELL_PACK_LIMIT)
    )
    succ = pred = key_s = order_k = None
    if not degenerate:
        cell_key = (cx << 32) | (cy & 0xFFFFFFFF)
        order_k = np.argsort(cell_key, kind="stable")
        key_s = cell_key[order_k]
        bounds = np.flatnonzero(np.diff(key_s)) + 1
        occ = np.diff(np.concatenate(([0], bounds, [count])))
        degenerate = occ.size == 0 or int(occ.max()) ** 2 > _DENSE_PAIR_BUDGET
        del cell_key, bounds, occ
    if not degenerate:
        # The raw neighbourhood volume is counted up front from segment
        # sums alone - nothing is materialised yet.  The cell side is
        # twice the largest extent, so when a few oversized rows inflate
        # it the neighbourhood occupancy explodes even though true
        # extent overlaps are rare; at that point a spatial index that
        # filters on the real boxes is cheaper than materialising the
        # raw candidate set.
        est_raw = 0
        for oy in (-1, 0, 1):
            for ox in (-1, 0, 1):
                for start in range(0, count, _DENSE_ENUM_BATCH):
                    query_rows = order_k[start : start + _DENSE_ENUM_BATCH]
                    nkey = ((cx[query_rows] + ox) << 32) | (
                        (cy[query_rows] + oy) & 0xFFFFFFFF
                    )
                    lo = np.searchsorted(key_s, nkey)
                    hi = np.searchsorted(key_s, nkey, side="right")
                    est_raw += int((hi - lo).sum())
                    if est_raw > _DENSE_RAW_BUDGET:
                        break
                if est_raw > _DENSE_RAW_BUDGET:
                    break
            if est_raw > _DENSE_RAW_BUDGET:
                break
        del query_rows, nkey, lo, hi
        if est_raw <= _DENSE_RAW_BUDGET:
            # Sparse enough to enumerate directly: (offset, row-batch)
            # tiles keep the ragged arrays bounded, and only pairs
            # passing the painted-extent box test count against the
            # budget - the same set a spatial index returns for a bbox
            # query.
            seen = 0
            succ_parts, pred_parts = [], []
            order_k32 = order_k.astype(np.int32)
            query_orders = {}
            for oy in (-1, 0, 1):
                if degenerate:
                    break
                for ox in (-1, 0, 1):
                    if degenerate:
                        break
                    for start in range(0, count, _DENSE_ENUM_BATCH):
                        end = min(start + _DENSE_ENUM_BATCH, count)
                        nkey = ((cx[start:end] + ox) << 32) | (
                            (cy[start:end] + oy) & 0xFFFFFFFF
                        )
                        # Keep original row-batch budget boundaries and reuse
                        # each batch's coherent centre order across offsets.
                        if start not in query_orders:
                            source_key = (cx[start:end] << 32) | (
                                cy[start:end] & 0xFFFFFFFF
                            )
                            query_orders[start] = np.argsort(
                                source_key, kind="stable"
                            ).astype(np.int32)
                            del source_key
                        query_order = query_orders[start]
                        # Signed-y wrap can make offset queries nonmonotonic;
                        # searchsorted accepts any query order. Restore rows
                        # below, so this ordering changes locality only.
                        coherent_query = nkey[query_order]
                        lo = np.empty(end - start, dtype=np.int64)
                        hi = np.empty(end - start, dtype=np.int64)
                        lo[query_order] = np.searchsorted(key_s, coherent_query)
                        hi[query_order] = np.searchsorted(
                            key_s, coherent_query, side="right"
                        )
                        seg = hi - lo
                        total = int(seg.sum())
                        if total > _DENSE_PAIR_BUDGET:
                            degenerate = True
                            break
                        if total == 0:
                            continue
                        reps = np.repeat(np.arange(start, end, dtype=np.int32), seg)
                        inner = np.arange(total, dtype=np.int32)
                        inner += np.repeat(
                            lo.astype(np.int32)
                            - (np.cumsum(seg, dtype=np.int32) - seg.astype(np.int32)),
                            seg,
                        )
                        cand = order_k32[inner]
                        del inner
                        keep = cand < reps
                        reps, cand = reps[keep], cand[keep]
                        del keep
                        box = (np.abs(x[reps] - x[cand]) <= rx[reps] + rx[cand]) & (
                            np.abs(y[reps] - y[cand]) <= ry[reps] + ry[cand]
                        )
                        seen += int(box.sum())
                        if seen > _DENSE_PAIR_BUDGET:
                            del reps, cand, box
                            degenerate = True
                            break
                        reps, cand = reps[box], cand[box]
                        if not square and reps.size:
                            dx = x[reps] - x[cand]
                            dy = y[reps] - y[cand]
                            sxr = rx[reps] + rx[cand]
                            syr = ry[reps] + ry[cand]
                            edge = (dx / sxr) ** 2 + (dy / syr) ** 2 <= 1
                            reps, cand = reps[edge], cand[edge]
                            del dx, dy, sxr, syr, edge
                        succ_parts.append(reps)
                        pred_parts.append(cand)
                        del reps, cand, box
            del order_k32, nkey, query_order, query_orders, coherent_query, lo, hi, seg
            if not degenerate:
                succ = np.concatenate(succ_parts)
                del succ_parts
                pred = np.concatenate(pred_parts)
                del pred_parts
            else:
                del succ_parts, pred_parts
        else:
            # Dense neighbourhoods: box queries through a spatial index
            # materialise only true bbox hits, batched so peak pairs stay
            # under the same budget.
            succ_parts, pred_parts = [], []
            seen = 0
            boxes = shapely_box(x - rx, y - ry, x + rx, y + ry)
            tree = STRtree(boxes)
            for start in range(0, count, _DENSE_ENUM_BATCH):
                pairs = tree.query(boxes[start : start + _DENSE_ENUM_BATCH])
                keep = pairs[0] + start > pairs[1]
                seen += int(keep.sum())
                if seen > _DENSE_PAIR_BUDGET:
                    degenerate = True
                    break
                succ_parts.append(pairs[0][keep] + start)
                pred_parts.append(pairs[1][keep])
            if not degenerate:
                succ = np.concatenate(succ_parts)
                pred = np.concatenate(pred_parts)
            del succ_parts, pred_parts, boxes, tree, pairs, keep
            if not degenerate:
                if square:
                    dx = np.abs(x[succ] - x[pred])
                    dy = np.abs(y[succ] - y[pred])
                    edge = (dx <= rx[succ] + rx[pred]) & (dy <= ry[succ] + ry[pred])
                else:
                    dx = x[succ] - x[pred]
                    dy = y[succ] - y[pred]
                    sxr = rx[succ] + rx[pred]
                    syr = ry[succ] + ry[pred]
                    edge = (dx / sxr) ** 2 + (dy / syr) ** 2 <= 1
                succ, pred = succ[edge], pred[edge]
                del dx, dy, edge
                if not square:
                    del sxr, syr
    if degenerate:
        levels, grid = _dense_levels_grid(
            x, y, rx, ry, cell, square, key_ids, gradient, flat
        )
    else:
        order = np.argsort(succ, kind="stable")
        epred, esucc = pred[order], succ[order]
        del succ, pred, order
        levels = np.ones(count, dtype=np.int64)
        if esucc.size:
            boundary = esucc[1:] != esucc[:-1]
            ends = np.flatnonzero(boundary)
            ends += 1
            del boundary
            start = 0
            for end in ends:
                levels[esucc[start]] = levels[epred[start:end]].max() + 1
                start = end
            levels[esucc[start]] = levels[epred[start:]].max() + 1
            del ends
        del epred, esucc

    # Gradient rows are single-member chunks. Disjoint rows share per
    # (key, level): aggregate member counts and diameter extrema without
    # creating Python objects per row, then count each 16384-member slice.
    paths = int(gradient.sum())
    if outline_capable and not can_omit_fill:
        paths += int(np.count_nonzero(size[gradient] <= stroke_width))
    disjoint = ~flat & ~gradient
    if disjoint.any():
        packed = key_ids[disjoint] * (int(levels.max()) + 2) + levels[disjoint]
        if outline_capable:
            _, inverse, members = np.unique(
                packed, return_inverse=True, return_counts=True
            )
        else:
            _, members = np.unique(packed, return_counts=True)
        slices = (members + path_chunk - 1) // path_chunk
        factor = np.ones(members.size, dtype=np.int64)
        if outline_capable:
            smallest = np.full(members.size, np.inf)
            largest = np.full(members.size, -np.inf)
            np.minimum.at(smallest, inverse, size[disjoint])
            np.maximum.at(largest, inverse, size[disjoint])
            outline = smallest <= stroke_width
            omit_fill = can_omit_fill & (largest <= stroke_width)
            factor[outline & ~omit_fill] = 2
        paths += int((slices * factor).sum())
        del packed, members, slices, factor
        if outline_capable:
            del inverse, smallest, largest, outline, omit_fill
    if paths > NATIVE_MAX_DENSE_PATHS:
        return paths
    del size, disjoint

    flat_rows = np.flatnonzero(flat & ~gradient)
    # Flat windows close at the shallowest level above level(r) that any
    # different-key row sharing a cell reaches - a superset of the
    # painted-extent overlaps, so the window tightens but never breaks.
    # Cells with no flat row cannot cap anything and are skipped, so an
    # all-disjoint leaf (e.g. the stroked/translucent catalog batch) pays
    # nothing here.
    caps = np.full(count, np.inf)
    if flat_rows.size:
        centre_grid = None if grid is not None else (cx, cy, key_s, order_k)
        _dense_flat_caps(
            caps,
            flat,
            key_ids,
            gradient,
            levels,
            x,
            y,
            rx,
            ry,
            cell,
            grid,
            centre_grid=centre_grid,
        )
        del centre_grid
    del x, y, rx, ry, cx, cy, flat, gradient, key_s, order_k

    # Interval point cover per flat key: fewest positions inside every
    # member's [level, cap) window; an infinite cap needs no point below
    # any level, so a lone flat key collapses to one chunk.
    if flat_rows.size:
        order_f = np.lexsort((flat_rows, caps[flat_rows], key_ids[flat_rows]))
        rows_f = flat_rows[order_f]
        key_bound = np.flatnonzero(np.diff(key_ids[rows_f])) + 1
        for a, b in zip(
            np.concatenate(([0], key_bound)),
            np.concatenate((key_bound, [rows_f.size])),
        ):
            lv = levels[rows_f[a:b]]
            cp = caps[rows_f[a:b]]
            covered = -np.inf
            members = 0
            for i in range(lv.size):
                if lv[i] > covered:
                    covered = cp[i] - 1
                    members = 0
                if members % path_chunk == 0:
                    paths += 1
                    if paths > NATIVE_MAX_DENSE_PATHS:
                        return paths
                members += 1
    return paths


# Interactive layers keep per-row identity well past the dense-marker tiers:
# sparse layers below the per-row hover cap pick through a transparent pick
# trace; dense batches and larger layers use a bounded spatial grid to resolve
# the nearest painted row from the shared typed columns (see _installGridPick
# in the adapter). Past
# this absolute cap the identity columns themselves exceed the interactive
# memory budget, so metadata is suppressed instead of silently truncated.
# Mirrors NATIVE_MAX_IDENTITY_ROWS in plotly-scene-adapter.js.
NATIVE_MAX_IDENTITY_ROWS = 4_000_000

# One path candidate per interactive native polygon leaf; the total finalized
# vertex rows across those linked instances shares the existing identity cap.
# Mirrors NATIVE_MAX_INTERACTIVE_PATH_LEAVES in plotly-scene-adapter.js.
NATIVE_MAX_INTERACTIVE_PATH_LEAVES = 65_536


def _count_interactive_path_budget(node, layer, clip, budget):
    """Count one finalized interactive path leaf and all its source rows."""
    rows = layer.data.row_count
    if rows <= 0:
        return
    budget[0] += 1
    budget[1] += rows
    if budget[0] > NATIVE_MAX_INTERACTIVE_PATH_LEAVES:
        _fail(node, "interactive path leaf budget", clip)
    if budget[1] > NATIVE_MAX_IDENTITY_ROWS:
        _fail(node, "interactive path identity row budget", clip)

# The full presentation-attribute set the injected leaf plane carries verbatim;
# mirrors NATIVE_DISPLAY_ATTRS in plotly-scene-adapter.js.
_ATTRS = {
    "opacity",
    "fill-opacity",
    "stroke-opacity",
    "stroke-width",
    "font-size",
    "stroke-miterlimit",
    "pathLength",
    "letter-spacing",
    "fill",
    "stroke",
    "clip-path",
    "font-family",
    "font-weight",
    "font-style",
    "text-anchor",
    "dominant-baseline",
    "alignment-baseline",
    "stroke-linecap",
    "stroke-linejoin",
    "fill-rule",
    "paint-order",
    "stroke-dasharray",
}
_MARKER_SYMBOLS = {"circle", "square"}
# Kinds whose flip*rotation matrix still renders exactly: path leaves bake
# the rotation into their emitted points, text/ellipse glyphs rotate about
# their own anchor, circles are rotation invariant, and groups propagate the
# matrix to children that enforce their own rules.  Mirrors the JS gate.
_ROTATABLE_KINDS = {
    "image",
    "text",
    "ellipse",
    "circle",
    "group",
    "line",
    "polyline",
    "polygon",
    "rect",
}
_BACKGROUND_KINDS = {"rect", "polygon"}
_GRADIENT_KINDS = {"linearGradient", "radialGradient"}
_LAYER_KIND_FOR_NODE = {
    "image": "image",
    "markers": "scatter",
    "circle": "scatter",
    "ellipse": "scatter",
    "line": "line",
    "polyline": "line",
    "polygon": "polygon",
    "rect": "polygon",
    "text": "text",
}


# The bounded CSS paint set must mirror _nativePaint in plotly-scene-adapter.js
# exactly so the Python export gate and the JS render gate accept the same
# scenes.
_NAMED_RGB = {
    "black",
    "white",
    "red",
    "green",
    "blue",
    "yellow",
    "cyan",
    "magenta",
    "gray",
    "grey",
    "orange",
    "purple",
    "brown",
    "pink",
    "lime",
    "navy",
    "teal",
    "silver",
    "maroon",
    "olive",
    "aqua",
    "fuchsia",
    "rebeccapurple",
}
_HEX_PAINT = re.compile(r"#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})")
_RGB_PAINT = re.compile(
    r"rgba?\(\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*,"
    r"\s*([0-9]+(?:\.[0-9]+)?)(?:\s*,\s*([0-9]+(?:\.[0-9]+)?))?\s*\)"
)


def _bounded_paint(value):
    """True when ``value`` is a paint the JS renderer accepts verbatim."""
    if not isinstance(value, str):
        return False
    raw = value.strip().lower()
    if raw in ("none", "transparent") or raw in _NAMED_RGB:
        return True
    if _HEX_PAINT.fullmatch(raw):
        return True
    match = _RGB_PAINT.fullmatch(raw)
    # Alpha must pair with the rgba() name - the loader enforces the same
    # CSS-legacy pairing, so all three gates accept exactly the same paints.
    return bool(
        match
        and (match.group(4) is None) == raw.startswith("rgb(")
        and all(float(v) <= 255 for v in match.groups()[:3])
        and (match.group(4) is None or float(match.group(4)) <= 1)
    )


def _palette_alpha(value):
    """Intrinsic alpha of a palette paint.

    Mirrors the alpha channel of ``_nativePaint`` in
    ``plotly-scene-adapter.js``.  Palette entries are gated to the bounded
    CSS set or ``url()`` gradient references before the dense planner
    runs, so anything unparseable here is treated as opaque.
    """
    raw = str(value).strip().lower()
    if raw in ("none", "transparent"):
        return 0.0
    if raw.startswith("url("):
        return 1.0
    match = _RGB_PAINT.fullmatch(raw)
    if match is not None:
        return 1.0 if match.group(4) is None else float(match.group(4))
    if _HEX_PAINT.fullmatch(raw):
        digits = raw[1:]
        if len(digits) <= 4:
            digits = "".join(char * 2 for char in digits)
        if len(digits) == 8:
            return int(digits[6:8], 16) / 255
    return 1.0


def _fail(node, feature, clip=None):
    raise NotImplementedError(
        f"native-display {feature} cannot be rendered as Plotly HTML "
        f"(node={node['id']}, layer={node['layer']}, clip={clip}, "
        f"source={node['source_id']})"
    )


def _validate_interactive_path_identity(node, layer, clip):
    """Require one safe object mapping for every interactive SVG path leaf."""
    if layer.space is not CoordinateSpace.DATA:
        _fail(node, "interactive path requires data coordinates", clip)
    fields = tuple(layer.hover_fields or ())
    columns = layer.data.columns
    if "object_id" not in fields or "object_id" not in columns:
        _fail(node, "interactive path missing object identity", clip)
    if not fields or any(name not in columns for name in fields):
        _fail(node, "interactive path missing hover columns", clip)
    count = layer.data.row_count
    if count <= 0:
        return
    ids = np.asarray(columns["object_id"])
    if len(ids) != count or any(
        value is None
        or (isinstance(value, numbers.Real) and math.isnan(float(value)))
        for value in ids
    ):
        _fail(node, "interactive path invalid object identity", clip)
    first_id = ids[0]
    # object_id is an existing string-wire column in Arrow transport. Accept
    # only its current public wire representation; coercing numeric values
    # here would create an HTML-only identity encoding.
    valid_id = isinstance(first_id, str) and bool(first_id) and not any(
        char.isspace() for char in first_id
    )
    if not valid_id:
        _fail(node, "interactive path invalid object identity", clip)
    for value in ids[1:]:
        try:
            same_id = bool(value == first_id)
        except (TypeError, ValueError):
            same_id = False
        if not same_id:
            _fail(node, "interactive path mixes object identities", clip)
    for name in fields:
        values = np.asarray(columns[name])
        if len(values) != count:
            _fail(node, f"interactive path invalid {name} column", clip)
        first = values[0]
        for value in values[1:]:
            try:
                same = bool(value == first) or (
                    bool(np.isnan(value)) and bool(np.isnan(first))
                )
            except (TypeError, ValueError):
                same = value == first
            if not same:
                _fail(node, f"interactive path mixes {name} values", clip)


def _rectangle(points, bounds):
    points = [tuple(point) for point in points]
    if points and points[0] == points[-1]:
        points.pop()
    x0, y0, x1, y1 = bounds
    if len(points) != 4 or set(points) != {(x0, y0), (x1, y0), (x1, y1), (x0, y1)}:
        return False
    # A bowtie ordering shares the corner set; require axis-aligned edges so
    # the filled region is the proven rectangle.
    ring = points + [points[0]]
    return (
        all((a[0] == b[0]) != (a[1] == b[1]) for a, b in pairwise(ring))
        and Polygon(points).is_valid
    )


def _points(node):
    geometry = node["geometry"]
    if node["kind"] == "rect":
        x, y, w, h = (geometry[k] for k in ("x", "y", "width", "height"))
        values = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    else:
        values = geometry.get("points", [])
    _, _, _, _, tx, ty = node["matrix"]
    return [(x + tx, ty - y) for x, y in values]


def preflight_native_html(scene):
    """Validate that the browser renderer can paint ``scene`` faithfully.

    Returns ``None`` for the supported subset; raises ``NotImplementedError``
    carrying node/layer/clip context for everything else.  This runs before
    any manifest, Arrow payload, or HTML artifact is written.
    """
    display = validate_native_display(
        scene.native_display, [layer.id for layer in scene.layers]
    )
    unified = display.get("paint_surface") == "unified-leaf"
    nodes = display["nodes"]
    if not nodes:
        raise ValueError("native HTML requires a root viewport")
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
    # Refuse aggregate index overflow before identity/hover-column validation
    # can scan rows or allocate per-value strings. One leaf counts every
    # finalized row, including multipart paths and linked duplicate instances.
    interactive_path_budget = [0, 0]
    for node in nodes:
        if node["kind"] not in ("polygon", "rect") or node["layer"] is None:
            continue
        layer = layers[node["layer"]]
        if layer.interaction is InteractionPolicy.NONE:
            continue
        if layer.space is not CoordinateSpace.DATA:
            # Keep the regular contextual refusal on unsupported path planes.
            continue
        clip = (node.get("attrs") or {}).get("clip-path")
        _count_interactive_path_budget(node, layer, clip, interactive_path_budget)
    definitions = display.get("definitions") or {}
    # The axes viewport in figure pixels converts the axis data span into
    # px-per-unit scales for the dense paint plan - the same ``a`` the
    # browser reads off the axis transform at the initial zoom.
    axes_px = (width, height)
    for node in nodes:
        if node["kind"] == "svg" and node.get("source_id") == "axes":
            axes_px = (
                float(node["geometry"]["width"]),
                float(node["geometry"]["height"]),
            )
            break
    inherited, clips = {}, {}
    clip_defs = {}  # clip ref -> figure-space polygon points
    clip_ref_nodes = {}  # clip ref -> first node carrying it
    opacity_groups = {}  # node id -> nearest ancestor opacity group id
    backgrounds = set()
    seen_paint = seen_paper = False
    for node in nodes:
        attrs = node.get("attrs") or {}
        clip = clips.get(node["parent"])
        if set(attrs) - _ATTRS:
            _fail(node, f"CSS attributes {sorted(set(attrs) - _ATTRS)}", clip)
        # Group opacity isolates its subtree; marker traces cannot join an SVG
        # group element, so a clipped marker batch inside an isolated group is
        # refused rather than partially reproduced.
        if node["kind"] == "svg" and attrs.get("opacity", 1) != 1:
            _fail(node, "isolated svg opacity", clip)
        matrix = node.get("matrix") or ()
        if len(matrix) != 6 or not all(math.isfinite(v) for v in matrix):
            _fail(node, "scaled/rotated transform", clip)
        if tuple(matrix[:4]) != (1, 0, 0, -1):
            # A native rotate(angle, x, y) folds into a flip*rotation about
            # the anchor, which the wire already carries: a, d swap sign and
            # b == c for flip*R(theta) = [[c,-s],[-s,-c]].  Only the rotatable
            # kinds keep their exact paint semantics under it.
            a, b_, c, d = matrix[:4]
            flip_rotated = (
                abs(a + d) <= 1e-9
                and abs(b_ - c) <= 1e-9
                and abs(a * a + b_ * b_ - 1) <= 1e-9
            )
            symbol = (node.get("geometry") or {}).get("symbol", "circle")
            rotatable = node["kind"] in _ROTATABLE_KINDS or (
                node["kind"] == "markers" and symbol == "circle"
            )
            if not flip_rotated or not rotatable:
                _fail(node, "scaled/rotated transform", clip)
        effective = {
            **inherited.get(node["parent"], {}),
            **{k: v for k, v in attrs.items() if k not in {"opacity", "clip-path"}},
        }
        inherited[node["id"]] = effective
        resolved = clip
        if "clip-path" in attrs:
            ref_match = REF.fullmatch(attrs["clip-path"])
            definition = definitions.get(ref_match[1]) if ref_match else None
            if (
                not definition
                or definition.get("kind") != "clip"
                or not definition.get("geometry")
                or len(definition["geometry"].get("points") or ()) < 3
            ):
                _fail(node, f"invalid clip {attrs['clip-path']}", clip)
            ref = ref_match[1]
            ma, mb, mc, md, mtx, mty = node["matrix"]
            # Clip definitions are authored in the referencing node's local
            # space; fold the full node matrix (flip, translation, and the
            # rotation a text node may carry) into figure-space points.
            points = [
                (ma * x + mc * y + mtx, mb * x + md * y + mty)
                for x, y in definition["geometry"]["points"]
            ]
            prior = clip_defs.get(ref)
            if prior is not None and not (
                len(prior) == len(points)
                and all(
                    abs(px - qx) <= 1e-6 and abs(py - qy) <= 1e-6
                    for (px, py), (qx, qy) in zip(prior, points)
                )
            ):
                # The same clip id must fold to the same silhouette everywhere
                # it is referenced; a divergent transform would clip wrong.
                _fail(node, "inconsistent clip geometry", clip)
            clip_defs.setdefault(ref, points)
            clip_ref_nodes.setdefault(ref, node)
            if resolved is not None and resolved != ref:
                _fail(node, "nested differing clips", clip)
            resolved = ref
        clips[node["id"]] = resolved
        # Group opacity isolates its subtree; leaves inside join a DOM <g>.
        opacity_ancestor = opacity_groups.get(node["parent"])
        if (
            node["kind"] == "group"
            and attrs.get("opacity") is not None
            and attrs["opacity"] != 1
        ):
            opacity_ancestor = node["id"]
        opacity_groups[node["id"]] = opacity_ancestor
        # url(#...) paint is allowed only when it resolves to a native
        # gradient definition; the DOM leaf then paints it verbatim.
        for value in effective.values():
            if isinstance(value, str):
                ref = REF.fullmatch(value)
                if ref and (
                    ref[1] not in definitions
                    or definitions[ref[1]].get("kind") not in _GRADIENT_KINDS
                ):
                    _fail(node, "unresolved paint server reference", clip)
        # Leaf fill/stroke paints must stay within the bounded CSS set so the
        # export and browser gates accept the same scenes.
        for key in ("fill", "stroke"):
            value = effective.get(key)
            if (
                value is not None
                and not REF.fullmatch(str(value))
                and not _bounded_paint(str(value))
            ):
                _fail(node, f"{key} paint", clip)
        if node["kind"] == "svg":
            _, _, _, _, tx, ty = node["matrix"]
            geometry = node["geometry"]
            rect = (tx, ty - geometry["height"], tx + geometry["width"], ty)
            if rect not in [(0, 0, width, height), bounds]:
                _fail(node, "nested SVG viewport", clip)
        if node["layer"] is None:
            continue
        layer = layers[node["layer"]]
        if (
            layer.space is not CoordinateSpace.DATA
            or layer.clip_id != resolved
            or dict(layer.style.get("native_attrs", {})) != effective
            or layer.style.get("source_units") != "svg_pixels"
            or _LAYER_KIND_FOR_NODE.get(node["kind"]) != layer.kind.value
        ):
            _fail(node, "inconsistent native layer/style/clip", clip)
        fixed_glyph = "fixed_anchor" in node["geometry"]
        if fixed_glyph and resolved is None:
            _fail(node, "fixed glyph requires a clipped data glyph leaf", clip)
        if node["kind"] == "image":
            from starplot.interactive.native_image import validate_png

            try:
                validate_png(layer.data["png"])
            except (KeyError, ValueError) as exc:
                _fail(node, f"invalid PNG overlay: {exc}", clip)
        stroke_width = effective.get("stroke-width", 1)
        if effective.get("stroke", "none") == "none":
            stroke_width = 0
        if stroke_width < 0:
            _fail(node, "negative stroke width", clip)
        # Recognize the early axes backing for ordering checks only; its
        # paint remains data-bound even when the initial clip is rectangular.
        retained_axes_backing = False
        clip_is_bounds_rect = resolved is not None and _rectangle(
            clip_defs.get(resolved, []), bounds
        )
        if (
            node["kind"] in _BACKGROUND_KINDS
            and not fixed_glyph
            and layer.interaction is InteractionPolicy.NONE
            and stroke_width == 0
            and not seen_paint
            and attrs.get("opacity") is None
            and opacity_groups.get(node["id"]) is None
        ):
            points = _points(node)
            background = (
                "paper"
                if resolved is None and _rectangle(points, (0, 0, width, height))
                else "axes"
                if clip_is_bounds_rect and _rectangle(points, bounds)
                else None
            )
            # Only the first matching background per plane is consumed; a
            # duplicate falls through to the leaf path and renders verbatim.
            if background is not None and background not in backgrounds:
                if background == "paper" and "axes" in backgrounds:
                    _fail(node, "paper background after axes background", clip)
                # The plane is consumed either way: a non-flat fill (e.g. a
                # gradient) cannot fold into a Plotly background color, so it
                # paints as a verbatim leaf in order — and no later
                # same-plane background may fold beneath it.
                backgrounds.add(background)
                if _bounded_paint(effective.get("fill", "black")):
                    if background == "paper":
                        continue
                    retained_axes_backing = True
        if not retained_axes_backing:
            seen_paint = True
        plane = "data" if resolved is not None else "paper"
        if "attachment" in node["geometry"]:
            if resolved is not None or layer.interaction is not InteractionPolicy.NONE:
                _fail(node, "data text attachment requires unclipped noninteractive text", clip)
            if tuple(node["matrix"][:4]) != (1, 0, 0, -1):
                _fail(node, "data text attachment transform", clip)
            if layer.data.row_count != 1:
                _fail(node, "data text attachment requires one text row", clip)
            try:
                encoding = layer.coordinate_encoding
                coords = [_decode_axis(layer.data[axis], encoding.get(axis)) for axis in ("x", "y")]
                expected = (node["geometry"]["x"] + node["matrix"][4],
                            node["matrix"][5] - node["geometry"]["y"])
                for axis, values, origin in zip(("x", "y"), coords, expected):
                    tolerance = encoding[axis].max_error_pixels + 1e-6
                    if len(values) != 1 or not math.isfinite(values[0]) or abs(values[0] - origin) > tolerance:
                        _fail(node, "data text attachment origin mismatch", clip)
                if list(layer.data["text"]) != [node["geometry"]["text"]]:
                    _fail(node, "data text attachment content mismatch", clip)
                for field in ("rotation", "x_offset", "y_offset"):
                    values = layer.data[field]
                    if len(values) != 1 or values[0] != 0:
                        _fail(node, "data text attachment legacy offset/rotation", clip)
            except (KeyError, TypeError, IndexError):
                _fail(node, "data text attachment columns", clip)
        if not unified and plane == "data" and seen_paper:
            # The paper overlay plane always sits above the data plane in the
            # browser; a clipped leaf painted after unclipped content would
            # land in the wrong z position.
            _fail(node, "interleaved paint planes", clip)
        seen_paper = seen_paper or plane == "paper"

        def _glyph_paint(paint):
            # Leaf-plane paint supports url() gradient references; anything
            # else must be a bounded flat paint.
            paint = str(paint)
            if _bounded_paint(paint):
                return True
            ref = REF.fullmatch(paint)
            return (
                ref is not None
                and definitions.get(ref[1], {}).get("kind") in _GRADIENT_KINDS
            )

        if node["kind"] == "markers" and node["geometry"].get("pick_only"):
            # Pick-only markers emit a transparent pick trace and no paint, so
            # paint gates do not apply; paper-plane leaves stay non-interactive.
            if plane != "data" and layer.interaction is not InteractionPolicy.NONE:
                _fail(node, "interactive paper markers", clip)
        elif node["kind"] == "markers":
            symbol = node["geometry"].get("symbol", "circle")
            if symbol not in _MARKER_SYMBOLS:
                _fail(node, f"compound/unsupported symbol {symbol}", clip)
            # Plotly marker.line has no dash/join channel; the trace would
            # drop them silently.
            if stroke_width and effective.get("stroke-linejoin", "miter") != "miter":
                _fail(node, "marker stroke join", clip)
            dashed = bool(
                stroke_width
                and effective.get("stroke-dasharray") not in (None, "", "none")
            )
            basic = dashed and plane == "data" and symbol in ("circle", "square")
            if dashed and not basic:
                _fail(node, "marker stroke dash", clip)
            if basic and "pathLength" in effective:
                _fail(node, "marker pathLength", clip)
            palette = layer.palette or scene.palettes.get(
                layer.style.get("palette_id"), ()
            )
            dense = bool(node["geometry"].get("dense")) or (
                plane == "data" and layer.data.row_count > NATIVE_HTML_MAX_MARKER_ROWS
            )
            if unified and plane == "data" and not (dense or basic):
                _fail(node, "unified-leaf visible sparse marker trace", clip)
            # Only a sparse data-plane batch becomes a Plotly marker trace,
            # which needs flat colors; dense batches and paper-plane glyph
            # rows paint through the leaf plane where url() fills resolve.
            paint_ok = _bounded_paint if plane == "data" and not (dense or basic) else _glyph_paint
            if not palette or any(not paint_ok(paint) for paint in palette):
                _fail(node, "marker paint", clip)
            if stroke_width and not _bounded_paint(effective["stroke"]):
                _fail(node, "marker paint", clip)
            if plane == "data":
                try:
                    size = np.asarray(layer.data["size"])
                    color_index = np.asarray(layer.data["color_index"])
                    if size.dtype.kind not in {"i", "u", "f"}:
                        size = np.asarray(size, dtype=float)
                except (KeyError, TypeError, ValueError):
                    _fail(node, "missing marker columns", clip)
                if not np.all(np.isfinite(size)) or np.any(size < 0):
                    _fail(node, "invalid pixel diameter", clip)
                if len(color_index) and (
                    np.any(color_index < 0) or np.any(color_index >= len(palette))
                ):
                    _fail(node, "palette index out of range", clip)
                if basic:
                    try:
                        encoding = layer.coordinate_encoding or {}
                        x = _decode_axis(layer.data["x"], encoding.get("x"))
                        y = _decode_axis(layer.data["y"], encoding.get("y"))
                    except (KeyError, TypeError, ValueError):
                        _fail(node, "missing marker columns", clip)
                    visible = (size != 0) & np.isfinite(x) & np.isfinite(y)
                    # One leaf wrapper and one actual primitive per visible
                    # source row. Gradient-backed batches emit both the shared
                    # y-up definition and this mode's y-down variant; count
                    # both defs and their stops once per referenced ID.
                    refs = {
                        match[1]
                        for index in np.unique(color_index[visible])
                        if (match := REF.fullmatch(str(palette[index])))
                    }
                    overhead = 1 + sum(
                        2 * (1 + len(definitions[ref]["geometry"].get("stops", ())))
                        for ref in refs
                    )
                    if int(visible.sum()) + overhead > NATIVE_MAX_DENSE_PATHS:
                        _fail(node, "native basic glyph budget", clip)
                elif dense:
                    # Dense batches paint through order-exact chunks; the
                    # emitted element count is bounded by twice the visible rows
                    # (an overstroked circle can need fill and outline paths),
                    # so the spatial plan only has to run when a degenerate
                    # overlap graph could push it past the DOM budget.
                    try:
                        encoding = layer.coordinate_encoding or {}
                        x = _decode_axis(layer.data["x"], encoding.get("x"))
                        y = _decode_axis(layer.data["y"], encoding.get("y"))
                        opacity_values = np.asarray(layer.data["opacity"])
                        if opacity_values.dtype.kind not in {"i", "u", "f"}:
                            opacity_values = np.asarray(opacity_values, dtype=float)
                    except (KeyError, TypeError, ValueError):
                        _fail(node, "missing marker columns", clip)
                    visible = (size != 0) & np.isfinite(x) & np.isfinite(y)
                    if int(visible.sum()) * 2 > NATIVE_MAX_DENSE_PATHS:
                        # A full boolean gather copies all five columns even
                        # when no row is filtered; a slice keeps their buffers.
                        selected = slice(None) if visible.all() else visible
                        del visible
                        span_x = bounds[2] - bounds[0]
                        span_y = bounds[3] - bounds[1]
                        chunks = _dense_paint_chunk_count(
                            x[selected],
                            y[selected],
                            size[selected],
                            np.asarray(color_index)[selected],
                            opacity_values[selected],
                            palette,
                            node["geometry"].get("symbol", "circle"),
                            effective,
                            axes_px[0] / span_x if span_x else 1.0,
                            axes_px[1] / span_y if span_y else 1.0,
                        )
                        del x, y, size, color_index, opacity_values, selected
                        if chunks > NATIVE_MAX_DENSE_PATHS:
                            _fail(node, "marker paint chunks", clip)
                    else:
                        del x, y, size, color_index, opacity_values, visible
                elif opacity_groups.get(node["id"]) is not None:
                    # A sparse marker leaf is a single Plotly trace element and
                    # cannot paint inside an SVG opacity group; dense batches
                    # paint through the leaf plane which does join the group.
                    _fail(node, "markers inside an isolated opacity group", clip)
            elif layer.interaction is not InteractionPolicy.NONE:
                # Paper-plane markers render as plain SVG glyphs and cannot
                # carry interactive identity.
                _fail(node, "interactive paper markers", clip)
        elif layer.interaction is not InteractionPolicy.NONE:
            if node["kind"] not in ("polygon", "rect"):
                _fail(node, f"{node['kind']} interaction requires a trace", clip)
            if plane != "data":
                _fail(node, "interactive paper path", clip)
            _validate_interactive_path_identity(node, layer, clip)
        if node["kind"] in ("circle", "ellipse"):
            palette = layer.palette or scene.palettes.get(
                layer.style.get("palette_id"), ()
            )
            if not palette or any(not _glyph_paint(paint) for paint in palette):
                _fail(node, "glyph palette", clip)
    # A single clip id governs every clipped leaf; mixing clips would need
    # multiple pick regions.
    if len(clip_ref_nodes) > 1:
        extra = list(clip_ref_nodes.values())[1]
        _fail(
            extra,
            "multiple distinct clip regions",
            (extra.get("attrs") or {}).get("clip-path"),
        )
