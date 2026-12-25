"""H4 real-example policies for the eight-state browser matrix.

``bounded_stratified_selector`` bounds physical identity probes to a
deterministic stratified subset and ``derived_crop_boxes`` derives semantic
crop boxes from the source capture instead of the fixture's fixed fractions.
Both are pure functions of the reviewed ``SourceCapture`` plus the per-state
view, so reruns select identical probes and boxes.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np
from shapely import STRtree, box


def _anchor(node):
    call = node.source_call
    anchor = call.get("anchor") if isinstance(call, Mapping) else None
    if (
        not isinstance(anchor, (list, tuple))
        or len(anchor) != 2
        or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in anchor)
    ):
        return None
    return float(anchor[0]), float(anchor[1])


def _radius(node):
    call = node.source_call
    size = call.get("size") if isinstance(call, Mapping) else None
    return float(size) / 2 if isinstance(size, (int, float)) and size > 0 else 0.0


class _SpatialCells:
    """Index occupied cells, with one bounding box for all discs in each cell."""

    def __init__(self, points, radii, width, priority):
        cell = np.floor(points / width)
        self.width = width
        self.order = np.lexsort((priority, cell[:, 1], cell[:, 0]))
        sorted_cells = cell[self.order]
        boundaries = np.flatnonzero(
            np.any(sorted_cells[1:] != sorted_cells[:-1], axis=1)
        )
        self.starts = np.r_[0, boundaries + 1]
        self.ends = np.r_[self.starts[1:], len(points)]
        self.latest = self.order[self.ends - 1]
        self.max_radius = float(radii.max())
        centers = points[self.order]
        extents = radii[self.order, None]
        mins = np.nextafter(
            np.minimum.reduceat(centers - extents, self.starts, axis=0), -np.inf
        )
        maxs = np.nextafter(
            np.maximum.reduceat(centers + extents, self.starts, axis=0), np.inf
        )
        self.tree = STRtree(box(mins[:, 0], mins[:, 1], maxs[:, 0], maxs[:, 1]))

    def rows(self, cell):
        return self.order[self.starts[cell] : self.ends[cell]]

    def pairs(self, points, reach):
        # At most this many cell origins can intersect a candidate's search
        # rectangle, even when an exceptionally large pool disc extends its
        # own cell's bounds. Keep the returned pair arrays bounded without
        # coupling memory consumption to catalog size or sky density.
        max_reach = float(reach.max()) + self.max_radius
        span = math.ceil(2 * max_reach / self.width) + 3
        max_cells = min(span * span, len(self.starts))
        batch = max(1, min(4096, (1 << 20) // max_cells))
        for start in range(0, len(points), batch):
            stop = min(start + batch, len(points))
            centers = points[start:stop]
            radii = reach[start:stop, None]
            lo = np.nextafter(centers - radii, -np.inf)
            hi = np.nextafter(centers + radii, np.inf)
            queries = box(lo[:, 0], lo[:, 1], hi[:, 0], hi[:, 1])
            candidate, cell = self.tree.query(queries)
            yield candidate + start, cell


def _occluded_by_later(candidates, anchors, radii, pool, isolation):
    """Return candidate indices whose disc a later-painted pool disc overlaps.

    ``elementFromPoint`` returns the topmost painted element, so only a node
    painted *after* the candidate (higher ``preorder``) can steal the hit test.
    ``pool`` covers every anchored painted disc in the capture — including
    non-metadata siblings — because they occlude identically whether or not
    they carry hover metadata.  ``isolation`` widens discs so probes also avoid
    near-misses where a neighboring edge could cover the sampled ring points.
    Non-anchored painters (paths, polylines, text) cannot be disc-approximated;
    any residual occlusion by them surfaces as an explicit cell error.
    """
    if not candidates or not pool:
        return set()
    pts = np.asarray(anchors, dtype=np.float64)
    rad = np.asarray(radii, dtype=np.float64)
    p_pts = np.asarray([p[1] for p in pool], dtype=np.float64)
    p_rad = np.asarray([p[2] for p in pool], dtype=np.float64)
    p_pre = np.asarray([p[0].preorder or 0 for p in pool], dtype=np.float64)
    c_pre = np.asarray([n.preorder or 0 for n in candidates], dtype=np.float64)
    cells = _SpatialCells(p_pts, p_rad, max(1.0, isolation / 2), p_pre)
    excluded = np.zeros(len(candidates), dtype=bool)
    reach = rad + isolation
    for candidate, cell in cells.pairs(pts, reach):
        latest = cells.latest[cell]
        later = p_pre[latest] > c_pre[candidate]
        candidate, cell, latest = candidate[later], cell[later], latest[later]
        # The last-painted disc in a nearby cell is often enough to establish
        # occlusion. Check all such witnesses in one vectorized pass.
        delta = p_pts[latest] - pts[candidate]
        hit = (
            np.hypot(delta[:, 0], delta[:, 1])
            < rad[candidate] + p_rad[latest] + isolation
        )
        excluded[candidate[hit]] = True
        remaining = ~excluded[candidate] & (cells.ends[cell] - cells.starts[cell] > 1)
        for i, group in zip(candidate[remaining], cell[remaining], strict=True):
            if excluded[i]:
                continue
            rows = cells.rows(group)
            later = rows[p_pre[rows] > c_pre[i]]
            delta = p_pts[later] - pts[i]
            if np.any(
                np.hypot(delta[:, 0], delta[:, 1]) < rad[i] + p_rad[later] + isolation
            ):
                excluded[i] = True
    return set(np.flatnonzero(excluded))


def _ambiguous_hit(candidates, anchors, meta_anchors, meta_payloads, ambiguity):
    """Flag candidates whose Plotly hover could resolve a different datum.

    The reference hit test resolves the topmost painted element; the Plotly
    page resolves the *nearest datum point*. Two hoverable rows painted within
    probe-localisation error of each other (binary-star components can sit
    ~0.4px apart) can therefore return different rows for the same pixel.
    A candidate is ambiguous when another metadata-bearing anchored node whose
    metadata differs sits within ``ambiguity`` px of its anchor. Identical
    metadata rows are interchangeable — resolving either is exact.
    """
    if ambiguity is None or ambiguity <= 0 or not candidates:
        return set()
    pts = np.asarray(meta_anchors, dtype=np.float64)
    candidate_pts = np.asarray(anchors, dtype=np.float64)
    cand_meta = [n.metadata for n in candidates]

    def different(i, j):
        return cand_meta[i] is not meta_payloads[j] and cand_meta[i] != meta_payloads[j]

    cells = _SpatialCells(
        pts, np.zeros(len(pts)), ambiguity / 2, np.arange(len(pts))
    )
    ambiguous = np.zeros(len(candidates), dtype=bool)
    first = cells.order[cells.starts]
    # Keep one additional witness per heterogeneous cell. In a homogeneous
    # cell no matching-metadata row can establish ambiguity, however crowded.
    second = np.full(len(first), -1, dtype=np.int64)
    for cell in np.flatnonzero(cells.ends - cells.starts > 1):
        first_meta = meta_payloads[first[cell]]
        for row in cells.rows(cell)[1:]:
            other = meta_payloads[row]
            if other is not first_meta and other != first_meta:
                second[cell] = row
                break

    def witnesses(candidate, rows):
        delta = pts[rows] - candidate_pts[candidate]
        near = np.hypot(delta[:, 0], delta[:, 1]) < ambiguity
        return np.fromiter(
            (
                different(i, j) if close else False
                for i, j, close in zip(candidate, rows, near, strict=True)
            ),
            dtype=bool,
            count=len(candidate),
        )

    reach = np.full(len(candidates), ambiguity)
    for candidate, cell in cells.pairs(candidate_pts, reach):
        ambiguous[candidate[witnesses(candidate, first[cell])]] = True
        has_second = (second[cell] >= 0) & ~ambiguous[candidate]
        second_candidates = candidate[has_second]
        second_rows = second[cell[has_second]]
        ambiguous[second_candidates[witnesses(second_candidates, second_rows)]] = True
        remaining = ~ambiguous[candidate] & (cells.ends[cell] - cells.starts[cell] > 1)
        for i, group in zip(candidate[remaining], cell[remaining], strict=True):
            if ambiguous[i] or (second[group] < 0 and not different(i, first[group])):
                continue
            rows = cells.rows(group)
            delta = pts[rows] - candidate_pts[i]
            near = rows[np.hypot(delta[:, 0], delta[:, 1]) < ambiguity]
            if any(different(i, j) for j in near):
                ambiguous[i] = True
    return set(np.flatnonzero(ambiguous))


def _outside_axes_clip(capture, candidates, anchors):
    """Test marker centers in the axes-local coordinates of native Canvas."""
    from shapely import Polygon, contains_xy, prepare

    clips = [n for n in capture.nodes if n.kind == "clipPath" and n.source_id == "axes-clip-path"]
    if len(clips) != 1 or "transform" in clips[0].attrs:
        return set()
    children = [n for n in capture.nodes if n.route[:-1] == clips[0].route]
    if len(children) != 1 or children[0].kind != "polygon" or "transform" in children[0].attrs:
        return set()
    polygon = Polygon(children[0].properties["points"])
    prepare(polygon)
    inside = contains_xy(polygon, *np.asarray(anchors).T)
    return {
        i for i in np.flatnonzero(~inside)
        if any(url == "url(#axes-clip-path)" for _, url in candidates[i].effective_clips)
    }


def bounded_stratified_selector(
    capture,
    targets,
    *,
    per_stratum: int = 4,
    inner_margin: float = 300.0,
    isolation: float = 24.0,
    ambiguity: float | None = None,
    sparse_star_text: bool = False,
):
    """Pick a deterministic bounded probe subset (``bounded-stratified-v1``).

    Eligibility, all decided from the capture alone:
      * the node's metadata carries every key of its ``type`` stratum union
        (hover_fields are per-layer unions; rows missing a field emit ``""``
        or NaN). The v3 opt-in also admits star batches missing only name
        or bayer, recording which missing keys have same-batch witnesses;
      * its painted anchor sits inside the axes box shrunk by ``inner_margin``
        on every side, so it stays inside the view after the matrix's bounded
        pans, wheel zoom-out, and resized-figure positions;
      * no later-painted anchored disc in the whole capture overlaps its disc
        plus ``isolation`` px, so the reference-page hit test stays unambiguous
        (non-metadata siblings occlude identically);
      * when ``ambiguity`` is set, no other metadata-bearing anchored node
        with different metadata sits within ``ambiguity`` px of its anchor,
        so Plotly's nearest-datum hover cannot resolve a sibling row (e.g.
        binary-star components ~0.4px apart);

    Up to ``per_stratum`` targets are taken per ``(metadata.type, kind)``
    stratum, spread by ``metadata_ordinal``, plus ordinal boundary nodes.
    """
    axes = capture.placements["axes"]
    ix0 = float(axes["x"]) + inner_margin
    iy0 = float(axes["y"]) + inner_margin
    ix1 = float(axes["x"]) + float(axes["width"]) - inner_margin
    iy1 = float(axes["y"]) + float(axes["height"]) - inner_margin

    meta_nodes = [n for n in capture.nodes if n.metadata]
    unions: dict[object, set] = {}
    for node in meta_nodes:
        unions.setdefault(node.metadata.get("type"), set()).update(
            node.metadata.keys()
        )

    anchored = [n for n in meta_nodes if _anchor(n) is not None]
    meta_anchors = [_anchor(n) for n in anchored]
    meta_payloads = [n.metadata for n in anchored]
    batch_text: dict[int, set[str]] = {}
    if sparse_star_text:
        for node in meta_nodes:
            batch = _star_batch(node)
            if batch is not None:
                batch_text.setdefault(batch, set()).update({"name", "bayer"} & node.metadata.keys())

    def complete_enough(node):
        meta = node.metadata
        missing = unions[meta.get("type")] - meta.keys()
        return not missing or (
            sparse_star_text and _star_batch(node) is not None
            and isinstance(meta.get("object_id"), str) and bool(meta["object_id"])
            and missing <= {"name", "bayer"}
        )

    candidates = [n for n in anchored if complete_enough(n)]

    if not candidates:
        # Still record the funnel so a zero-candidate capture leaves a
        # strata/no-anchor receipt instead of an absent selector_stats.
        bounded_stratified_selector.last_stats = {
            "metadata_nodes": len(meta_nodes),
            "eligible": 0,
            "selected": 0,
            "excluded": {
                "no_anchor": len(meta_nodes) - len(anchored),
                "incomplete_keys": len(anchored),
                "overlapped_or_edge": 0,
                "ambiguous_hit": 0,
                "occluder_pool": 0,
            },
            "strata": {},
        }
        return []

    anchors = [_anchor(n) for n in candidates]
    radii = [_radius(n) for n in candidates]
    pool = [
        (n, _anchor(n), _radius(n))
        for n in capture.nodes
        if _anchor(n) is not None and _radius(n) > 0
    ]
    overlapped = _occluded_by_later(candidates, anchors, radii, pool, isolation)
    ambiguous = _ambiguous_hit(
        candidates, anchors, meta_anchors, meta_payloads, ambiguity
    )

    outside_clip = _outside_axes_clip(capture, candidates, anchors)
    isolated = [
        i
        for i, node in enumerate(candidates)
        if i not in overlapped
        and i not in outside_clip
        and i not in ambiguous
        and ix0 <= anchors[i][0] <= ix1
        and iy0 <= anchors[i][1] <= iy1
    ]

    def _sort_key(i):
        node = candidates[i]
        return (
            node.metadata_ordinal is None,
            node.metadata_ordinal or 0,
            node.row_ordinal or 0,
            tuple(node.route),
        )

    selected: dict[int, None] = {}
    strata: dict[tuple, list] = {}
    for i in isolated:
        node = candidates[i]
        strata.setdefault((node.metadata.get("type"), node.kind), []).append(i)
    for key in sorted(strata, key=lambda k: (str(k[0]), str(k[1]))):
        rows = sorted(strata[key], key=_sort_key)
        take = min(per_stratum, len(rows))
        for pos in {
            round(i * (len(rows) - 1) / max(1, take - 1)) for i in range(take)
        }:
            selected[rows[pos]] = None

    if isolated:
        ordered = sorted(isolated, key=_sort_key)
        selected[ordered[0]] = None
        selected[ordered[-1]] = None

    # Coverage receipt for the record: per-stratum candidate/eligible/selected
    # counts so a stratum with candidates but zero eligible still appears.
    all_strata: dict[tuple, int] = {}
    for node in candidates:
        key = (node.metadata.get("type"), node.kind)
        all_strata[key] = all_strata.get(key, 0) + 1
    stats = {
        "metadata_nodes": len(meta_nodes),
        "eligible": len(isolated),
        "selected": len(selected),
        "excluded": {
            "no_anchor": len(meta_nodes) - len(anchored),
            "incomplete_keys": len(anchored) - len(candidates),
            "overlapped_or_edge": len(candidates) - len(isolated) - len(ambiguous),
            "ambiguous_hit": len(ambiguous),
            "occluder_pool": len(pool),
        },
        "strata": {
            f"{key[0]}|{key[1]}": {
                "candidates": all_strata[key],
                "eligible": len(strata.get(key, ())),
                "selected": min(per_stratum, len(strata.get(key, ()))),
            }
            for key in all_strata
        },
    }
    bounded_stratified_selector.last_stats = stats

    if not selected:
        return []

    wanted = {str(tuple(candidates[i].route)): candidates[i] for i in selected}
    result = []
    for target in targets:
        node = wanted.get(target["source_route"])
        if node is None:
            continue
        optional = (
            batch_text.get(_star_batch(node), set()) - node.metadata.keys()
            if sparse_star_text else set()
        )
        result.append({**target, "source_optional_fields": sorted(optional)} if optional else target)
    return result


bounded_stratified_selector.policy_name = "bounded-stratified-v1"
bounded_stratified_selector.last_stats = None


def bounded_stratified_selector_v2(capture, targets):
    """``bounded-stratified-v2`` — v1 plus the 3px nearest-datum ambiguity rule.

    Plotly resolves the *nearest datum point* for hover, not the topmost
    painted element like the reference SVG. Rows painted within probe
    localisation error of each other (binary-star components sit ~0.4px apart)
    can therefore return a different-but-valid row. The v2 selector excludes
    any candidate with a metadata-bearing anchored node of *different*
    metadata within 3px of its anchor.
    """
    sel = bounded_stratified_selector(capture, targets, ambiguity=3.0)
    bounded_stratified_selector_v2.last_stats = (
        bounded_stratified_selector.last_stats
    )
    return sel


bounded_stratified_selector_v2.policy_name = "bounded-stratified-v2"
bounded_stratified_selector_v2.last_stats = None


def _star_batch(node):
    call = node.source_call
    if (node.metadata.get("type") == "star" and isinstance(call, Mapping)
            and call.get("method") == "_emit_marker_batch"
            and type(call.get("ordinal")) is int):
        return call["ordinal"]
    return None


def bounded_stratified_selector_v3(capture, targets):
    """Keep v2 geometry while allowing missing text in source star batches."""
    selected = bounded_stratified_selector(capture, targets, ambiguity=3.0, sparse_star_text=True)
    bounded_stratified_selector_v3.last_stats = bounded_stratified_selector.last_stats
    return selected


bounded_stratified_selector_v3.policy_name = "bounded-stratified-v3"
bounded_stratified_selector_v3.last_stats = None


def celestial_path_selector(capture, targets):
    """Add independently captured celestial disk/phase paths to v2's markers."""
    selected = bounded_stratified_selector_v2(capture, targets)
    routes = {str(tuple(node.route)) for node in capture.nodes
              if node.kind in ("polygon", "rect") and node.metadata
              and node.metadata.get("type") in ("sun", "moon", "planet")
              and float(node.attrs.get("opacity", 1)) > 0
              and (node.attrs.get("fill", "black") != "none")
              and float(node.attrs.get("fill-opacity", 1)) > 0}
    if len(routes) > 32:
        raise ValueError("celestial path probe inventory exceeds fixed coverage bound")
    marker_routes = {m["source_route"] for m in selected}
    paths = [t for t in targets if t["source_route"] in routes - marker_routes]
    celestial_path_selector.last_stats = {
        "marker_stats": bounded_stratified_selector_v2.last_stats,
        "celestial_paths": len(paths),
        "total_selected": len(selected) + len(paths),
    }
    return [*selected, *paths]


celestial_path_selector.policy_name = "celestial-path-v1"
celestial_path_selector.last_stats = None


def _source_to_screen(capture, ctx, xs, ys):
    ax_x, ax_y, ax_w, ax_h = ctx["axes_box_source_css"]
    xr0, xr1 = ctx["x_range"]
    yr0, yr1 = ctx["y_range"]
    height = float(capture.height)
    dx = (xs - xr0) / (xr1 - xr0)
    dy = ((height - ys) - yr0) / (yr1 - yr0)
    return ax_x + dx * ax_w, ax_y + (1.0 - dy) * ax_h


def source_point_from_reference(capture, cell, point):
    """Invert the independent reference's public axes mapping, never a pick."""
    ax_x, ax_y, ax_w, ax_h = cell["frame"]["axes_box_source_css"]
    xr0, xr1 = cell["observation"]["x_range"]
    yr0, yr1 = cell["observation"]["y_range"]
    x, y = point
    return [xr0 + (x - ax_x) / ax_w * (xr1 - xr0),
            float(capture.height) - (yr1 - (y - ax_y) / ax_h * (yr1 - yr0))]


def _map_source_box(capture, ctx, x0, y0, x1, y1):
    corners = [
        _source_to_screen(capture, ctx, x, y)
        for x in (x0, x1)
        for y in (y0, y1)
    ]
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    return (
        math.floor(min(xs)),
        math.floor(min(ys)),
        math.ceil(max(xs)),
        math.ceil(max(ys)),
    )


def _text_position(node):
    props = node.properties or {}
    if isinstance(props.get("x"), (int, float)) and isinstance(
        props.get("y"), (int, float)
    ):
        return float(props["x"]), float(props["y"])
    attrs = node.attrs or {}
    if isinstance(attrs.get("x"), (int, float)) and isinstance(
        attrs.get("y"), (int, float)
    ):
        return float(attrs["x"]), float(attrs["y"])
    return _anchor(node)


_DERIVED_GEOM_CACHE: dict = {}
_DERIVED_GEOM_CACHE_MAX = 4


def _derived_source_geometry(capture):
    # Source-space geometry for ``derived_crop_boxes`` — identical for every
    # state cell of one capture, so it is computed once per capture hash.  The
    # per-state view mapping stays in ``derived_crop_boxes``.
    key = capture.svg_sha256 or str(id(capture))
    cached = _DERIVED_GEOM_CACHE.pop(key, None)
    if cached is not None:
        _DERIVED_GEOM_CACHE[key] = cached
        return cached

    meta_nodes = [n for n in capture.nodes if n.metadata and _anchor(n)]
    anchors = [_anchor(n) for n in meta_nodes]
    radii = [_radius(n) for n in meta_nodes]

    axes = capture.placements["axes"]
    cx = float(axes["x"]) + float(axes["width"]) / 2
    cy = float(axes["y"]) + float(axes["height"]) / 2
    radius = float(axes["width"]) / 2

    overlap = None
    if len(meta_nodes) >= 2:
        pts = np.asarray(anchors, dtype=np.float64)
        rad = np.asarray(radii, dtype=np.float64)
        ords = np.asarray(
            [n.metadata_ordinal or 0 for n in meta_nodes], dtype=np.int64
        )
        max_r = float(rad.max())
        order = np.argsort(pts[:, 0], kind="stable")
        sx = pts[order, 0]
        sy = pts[order, 1]
        srad = rad[order]
        sord = ords[order]
        best_key = None
        best = None
        for pos in range(len(order)):
            reach = srad[pos] + max_r
            hi = int(np.searchsorted(sx, sx[pos] + reach, side="right"))
            if hi <= pos + 1:
                continue
            js = np.arange(pos + 1, hi)
            dist = np.hypot(sx[js] - sx[pos], sy[js] - sy[pos])
            depth = srad[pos] + srad[js] - dist
            keep = depth > 0
            if not keep.any():
                continue
            js = js[keep]
            d = depth[keep]
            minr = np.minimum(srad[pos], srad[js])
            negord = -np.maximum(sord[pos], sord[js])
            # lexicographic max of (depth, min_rad, neg_ord); among equal keys
            # the first encountered (smallest sorted index) wins.
            top = np.lexsort((negord, minr, d))[-1]
            triple = (float(d[top]), float(minr[top]), int(negord[top]))
            ties = (d == triple[0]) & (minr == triple[1]) & (negord == triple[2])
            j_sorted = int(js[ties].min())
            if best_key is None or triple > best_key:
                best_key = triple
                best = (int(order[pos]), int(order[j_sorted]))
        overlap = best

    clipped_best = None
    for n in meta_nodes:
        a = _anchor(n)
        r = _radius(n)
        if r <= 0:
            continue
        dist = math.hypot(a[0] - cx, a[1] - cy)
        if dist >= radius or dist + r <= radius:
            continue
        frac = (dist + r - radius) / (2 * r)
        key = (frac, r, -(n.metadata_ordinal or 0))
        if clipped_best is None or key > clipped_best[0]:
            clipped_best = (key, n)

    text_nodes = [n for n in capture.nodes if n.kind == "text"]
    positions = [pos for n in text_nodes if (pos := _text_position(n))]

    geom = {
        "meta_nodes": meta_nodes,
        "anchors": anchors,
        "radii": radii,
        "overlap": overlap,
        "clipped": clipped_best[1] if clipped_best else None,
        "text_nodes": text_nodes,
        "text_positions": positions,
    }
    _DERIVED_GEOM_CACHE[key] = geom
    while len(_DERIVED_GEOM_CACHE) > _DERIVED_GEOM_CACHE_MAX:
        # Entries hold per-capture arrays that scale with node count; bound
        # retention so a finished example's geometry is not pinned for the
        # rest of a sweep.
        _DERIVED_GEOM_CACHE.pop(next(iter(_DERIVED_GEOM_CACHE)))
    return geom


def derived_crop_boxes(capture, ctx):
    """Derive semantic crop boxes from the capture (``derived-v1``).

    ``ctx`` carries the observed per-state view so boxes track the feature
    they evidence under pan/zoom/resize.  ``ctx["selected_routes"]`` is the
    probed subset used for the full-canvas ``markers`` receipt.
    """
    geom = _derived_source_geometry(capture)
    meta_nodes = geom["meta_nodes"]
    anchors = geom["anchors"]
    radii = geom["radii"]

    crops: dict[str, tuple] = {
        "markers": (
            (0, 0, int(ctx["canvas_css"][0]), int(ctx["canvas_css"][1])),
            list(ctx.get("selected_routes") or []),
        )
    }

    if geom["overlap"] is not None:
        i, j = geom["overlap"]
        r = max(radii[i], radii[j]) + 40
        bx0 = min(anchors[i][0], anchors[j][0]) - r
        by0 = min(anchors[i][1], anchors[j][1]) - r
        bx1 = max(anchors[i][0], anchors[j][0]) + r
        by1 = max(anchors[i][1], anchors[j][1]) + r
        crops["overlap"] = (
            _map_source_box(capture, ctx, bx0, by0, bx1, by1),
            [
                str(tuple(meta_nodes[i].route)),
                str(tuple(meta_nodes[j].route)),
            ],
        )

    if geom["clipped"] is not None:
        n = geom["clipped"]
        a = _anchor(n)
        r = _radius(n) + 40
        crops["clip"] = (
            _map_source_box(capture, ctx, a[0] - r, a[1] - r, a[0] + r, a[1] + r),
            [str(tuple(n.route))],
        )

    positions = geom["text_positions"]
    if positions:
        xs = [p[0] for p in positions]
        ys = [p[1] for p in positions]
        pad = 60
        crops["text"] = (
            _map_source_box(
                capture,
                ctx,
                min(xs) - 220,
                min(ys) - pad,
                max(xs) + 220,
                max(ys) + pad,
            ),
            [str(tuple(n.route)) for n in geom["text_nodes"]],
        )

    return crops


derived_crop_boxes.policy_name = "derived-v1"


# One DPR-2 representative per Interactive* family for h5-family-v1.
H5_DPR2_REPRESENTATIVES = frozenset(
    {
        "map_orthographic",
        "galaxy",
        "horizon_gradient",
        "optic_solar_eclipse",
        "star_chart_basic",
    }
)


def h5_dprs(stem: str) -> tuple[int, ...]:
    return (1, 2) if stem in H5_DPR2_REPRESENTATIVES else (1,)


def derived_resize_targets(capture) -> tuple[tuple[int, int], tuple[int, int]]:
    """Per-capture resize targets for ``h5-family-v1`` (``derived-resize-v1``).

    Scales (0.85, 0.70)/(0.70, 0.85) so the aspect ratio provably changes and
    probes stay reachable on dense maps; then steps both ratios down by 0.95
    until ``validate_resize_target`` accepts.  Deterministic given a capture.
    """
    from tools.visual_parity.transformed_browser import (
        validate_resize_target,
    )

    raw = (float(capture.width), float(capture.height))
    fw, fh = 0.85, 0.70
    for _ in range(40):
        target = (round(raw[0] * fw), round(raw[1] * fh))
        opposite = (round(raw[0] * fh), round(raw[1] * fw))
        try:
            return validate_resize_target(raw, target), validate_resize_target(
                raw, opposite
            )
        except ValueError:
            fw *= 0.95
            fh *= 0.95
    raise ValueError(f"no valid resize target for {raw}")


derived_resize_targets.policy_name = "derived-resize-v1"
