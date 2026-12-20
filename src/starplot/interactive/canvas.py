"""Native display-list capture; dense symbols expand only for native export.

Scene conversion is deliberately separate from storage: native clip and symbol
semantics must not be silently approximated by the legacy Scene compiler.
"""

from contextlib import contextmanager
from copy import deepcopy
from types import MappingProxyType

import numpy as np

from starplot.interactive.scene import _freeze_value, readonly_array
from starplot.svg.canvas import Canvas, iter_marker_elements
from starplot.svg.elements import Group

# Symbols whose marker geometry maps to Plotly marker paths exactly. Every other
# symbol paints as native leaf elements; identity still needs a pick surface, so
# interactive canvases pair them with a pick-only batch instead.
INTERACTIVE_MARKER_SYMBOLS = frozenset({"circle", "square"})


def _snapshot_marker_colors(colors):
    """Keep genuine Unicode columns compact without boxing every row.

    The fallback preserves each iterable's original ``str(color)`` semantics,
    including bytes representations and overridden ndarray iteration.
    """
    if (
        type(colors) is np.ndarray
        and colors.ndim == 1
        and colors.dtype.kind == "U"
        and len(colors)
    ):
        width = 1
        for start in range(0, len(colors), 65536):
            width = max(
                width,
                int(np.char.str_len(colors[start:start + 65536]).max(initial=0)),
            )
        return readonly_array(colors.astype(f"U{width}", copy=False))
    return readonly_array([str(color) for color in colors])


class DeferredMarkerBatch(Group):
    """One ordered native node with immutable, aligned display-space columns."""

    def __init__(
        self,
        xs,
        ys,
        sizes,
        colors,
        opacity_values,
        symbol,
        *,
        gid,
        attrs,
        metadata=(),
        metadata_schema=None,
        pick_only=False,
        dense=False,
    ):
        super().__init__(id=gid, attrs=MappingProxyType(deepcopy(attrs)))
        self.x = readonly_array(xs, dtype=np.float64)
        self.y = readonly_array(ys, dtype=np.float64)
        self.sizes = readonly_array(sizes)
        self.colors = _snapshot_marker_colors(colors)
        self.opacity_values = readonly_array(opacity_values, dtype=np.float64)
        columns = (self.x, self.y, self.sizes, self.colors, self.opacity_values)
        if any(column.ndim != 1 for column in columns):
            raise ValueError("native marker columns must be one-dimensional")
        if len({len(column) for column in columns}) != 1:
            raise ValueError("native marker columns must have equal lengths")
        self.symbol = symbol
        from starplot.interactive.business_metadata import BusinessMetadataSchema

        if metadata_schema is not None and not isinstance(metadata_schema, BusinessMetadataSchema):
            raise TypeError("metadata_schema must be a BusinessMetadataSchema")
        self.metadata_schema = metadata_schema
        self.metadata = tuple(metadata) if metadata_schema is None else metadata_schema.snapshot_rows(metadata)
        if (self.metadata or metadata_schema is not None) and len(self.metadata) != self.row_count:
            raise ValueError(
                "native marker metadata must have the same row count as data"
            )
        # Pick-only batches exist purely to give painted symbol elements a
        # hover/click surface; they render nothing themselves.
        self.pick_only = bool(pick_only)
        # Dense batches paint through the leaf plane as compound bucket paths
        # regardless of row count (e.g. gradient fills a Plotly marker trace
        # cannot express); interactivity still rides a transparent pick trace.
        self.dense = bool(dense)

    @property
    def row_count(self):
        return len(self.x)

    def render(self, indent=0, text_as_path=False):
        if self.pick_only:
            # Identity carrier only; sibling symbol elements own the paint.
            return ""
        # The generator retains at most one symbol's typed geometry. The SVG
        # string itself is necessarily O(rows), but no second tree is retained.
        children = iter_marker_elements(
            self.x,
            self.y,
            self.sizes,
            self.colors,
            self.opacity_values,
            self.symbol,
        )
        return Group(
            id=self.id,
            attrs=self.attrs,
            children=children if self.row_count else [],
        ).render(indent=indent, text_as_path=text_as_path)


class RecordingCanvas(Canvas):
    """Use native geometry/regions; defer only projected batch symbol emission."""

    record_object_metadata = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Pick-only batches paint nothing. Keep one compatible contiguous run
        # per enclosing group so identity rows stay aligned with their visible
        # marker's insertion order and paint style without per-marker traces.
        self._pending_picks = {}
        self._marker_paint_depth = 0
        self._marker_display_capture = None
        # Record native symbol roots separately from the SVG tree. Keep the
        # elements alive so an id() cannot be reused for unrelated paint.
        self._fixed_glyph_roots = {}

    def _to_display(self, *args, **kwargs):
        result = super()._to_display(*args, **kwargs)
        capture = getattr(self, "_marker_display_capture", None)
        if capture is not None and capture["display"] is None:
            # Canvas.marker has already projected the visible symbol exactly
            # once. Reuse those display coordinates for its pick row.
            capture["display"] = result
        return result

    def _add_element(self, zorder, element) -> None:
        if not hasattr(self, "_pending_picks"):
            # Canvas.__init__ inserts axes elements before RecordingCanvas has
            # initialized its capture state.
            return super()._add_element(zorder, element)
        if self._marker_paint_depth:
            capture = self._marker_display_capture
            if capture is not None:
                capture["element"] = element
            return super()._add_element(zorder, element)
        frame = self._group_stack[-1] if self._group_stack else None
        self._flush_picks(id(frame))
        return super()._add_element(zorder, element)

    def compile_scene(self):
        """Snapshot the finalized typed tree; native renderers are a separate gate."""
        # Flush every pending pick, not only top-level ones: picks accumulated
        # inside a group that is still open must land inside it rather than
        # be silently dropped.
        for frame in {key[0] for key in self._pending_picks}:
            self._flush_picks(frame)
        from starplot.interactive.native_walker import compile_canvas

        # Match Canvas.render when callers change the axes style after drawing.
        self._init_axes_border()
        return compile_canvas(self)

    @contextmanager
    def group(self, *args, **kwargs):
        with super().group(*args, **kwargs):
            frame = self._group_stack[-1]
            try:
                yield
            finally:
                # Flush while the frame is still on the stack so merged pick
                # batches inherit this group's transform and paint order.
                self._flush_picks(id(frame))

    def marker(self, x, y, style, metadata=None):
        needs_anchor = style.symbol not in {"circle", "ellipse"}
        if metadata is None and not needs_anchor:
            super().marker(x, y, style, metadata=None)
            return
        pick_symbol = (
            style.symbol if style.symbol in INTERACTIVE_MARKER_SYMBOLS else "circle"
        )
        if metadata is not None:
            attrs = style.css(self.scale)
            self._prepare_pick_run(pick_symbol, style.symbol, style.zorder, attrs)
        else:
            self._flush_picks(id(self._active_frame()))
        capture = {"display": None, "element": None}
        self._marker_display_capture = capture
        self._marker_paint_depth += 1
        try:
            super().marker(x, y, style, metadata=metadata)
        finally:
            self._marker_paint_depth -= 1
            self._marker_display_capture = None
        if capture["display"] is None or capture["element"] is None:
            raise RuntimeError("interactive marker paint capture missed its native element")
        dx, dy = capture["display"]
        if needs_anchor:
            self._record_fixed_glyph(capture["element"], dx, dy)
        if metadata is None:
            return
        attrs = capture["element"].attrs
        colors = (attrs.get("fill", "none"),)
        # Scalar MarkerStyle opacity already appears in both fill-opacity and
        # stroke-opacity on the native element; the row multiplier remains 1.
        self._accumulate_pick(
            pick_symbol,
            style.symbol,
            style.zorder,
            (dx,),
            (dy,),
            (style.size * self.scale,),
            colors,
            (1.0,),
            (metadata,),
            attrs,
        )

    def _record_fixed_glyph(self, element, x, y):
        self._fixed_glyph_roots[id(element)] = (element, (float(x), float(y)))

    @staticmethod
    def _pick_style_key(symbol, zorder, attrs):
        # Fill is a row column, so rows of different colors can share a run.
        # Stroke and inherited paint attrs must match exactly.
        paint_attrs = tuple(sorted(
            (key, repr(value)) for key, value in attrs.items() if key != "fill"
        ))
        return symbol, zorder, paint_attrs

    def _active_frame(self):
        return self._group_stack[-1] if self._group_stack else None

    def _prepare_pick_run(self, symbol, paint_symbol, zorder, attrs):
        frame = self._active_frame()
        frame_id = id(frame)
        run_key = self._pick_style_key(paint_symbol, zorder, attrs)
        if any(key[0] == frame_id and key[1] != run_key
               for key in self._pending_picks):
            self._flush_picks(frame_id)
        return frame, frame_id, run_key

    def _accumulate_pick(
        self, symbol, paint_symbol, zorder, xs, ys, sizes, colors,
        opacity_values, metadata, attrs,
    ):
        frame = self._group_stack[-1] if self._group_stack else None
        frame_id = id(frame)
        run_key = self._pick_style_key(paint_symbol, zorder, attrs)
        key = (frame_id, run_key)
        pending = self._pending_picks.setdefault(
            key,
            {
                "frame": frame, "symbol": symbol, "paint_symbol": paint_symbol,
                "zorder": zorder, "attrs": deepcopy(attrs), "xs": [], "ys": [],
                "sizes": [], "colors": [], "opacity_values": [], "metadata": [],
            },
        )
        # The native paint elements are constructed now, but these carrier
        # rows may not be compiled until later. Freeze each aligned input at
        # this insertion boundary so caller mutation cannot detach identity
        # from the paint already captured by the canvas.
        pending["xs"].append(readonly_array(xs))
        pending["ys"].append(readonly_array(ys))
        pending["sizes"].append(readonly_array(sizes))
        pending["colors"].append(_snapshot_marker_colors(colors))
        pending["opacity_values"].append(readonly_array(opacity_values))
        pending["metadata"].extend(_freeze_value(tuple(metadata)))

    def _flush_picks(self, frame_id=None):
        for key in [k for k in self._pending_picks if k[0] == frame_id]:
            pending = self._pending_picks.pop(key)
            xs = np.concatenate(pending["xs"])
            batch = DeferredMarkerBatch(
                xs,
                np.concatenate(pending["ys"]),
                np.concatenate(pending["sizes"]),
                np.concatenate(pending["colors"]),
                np.concatenate(pending["opacity_values"]),
                pending["symbol"],
                gid=None,
                attrs=pending["attrs"],
                metadata=tuple(pending["metadata"]),
                pick_only=True,
            )
            # Append to the frame the picks were recorded under, not whatever
            # happens to be innermost now — a compile-time flush can race an
            # enclosing group that is still open.
            if pending["frame"] is not None:
                pending["frame"].append((pending["zorder"], batch))
            else:
                super()._add_element(pending["zorder"], batch)

    def _emit_marker_batch(
        self, xs, ys, sizes, colors, opacity_values, style, gid, metadata=None
    ):
        # Plotly marker colors must be flat paints; a gradient-filled batch
        # (url(#...) entries) stays a single node but is flagged dense so the
        # leaf plane paints it through order-exact chunks — gradient rows get
        # their own paths, preserving per-glyph objectBoundingBox bounds.
        flat = all(not str(color).startswith("url(") for color in colors)
        if style.symbol in INTERACTIVE_MARKER_SYMBOLS:
            # This native trace itself carries interaction; close any prior
            # pick-only run before inserting its visible/interactive node.
            frame = self._active_frame()
            self._flush_picks(id(frame))
            self._add_element(
                style.zorder,
                DeferredMarkerBatch(
                    xs,
                    ys,
                    sizes,
                    colors,
                    opacity_values,
                    style.symbol,
                    gid=gid,
                    attrs=style.css(self.scale),
                    metadata=metadata or (),
                    dense=not flat,
                ),
            )
            return
        # Other marker symbols have no Plotly trace equivalent, so expand to
        # native leaf elements for paint and add a pick-only batch for identity.
        needs_anchor = style.symbol != "ellipse"
        if not metadata and not needs_anchor:
            super()._emit_marker_batch(xs, ys, sizes, colors, opacity_values, style, gid)
            return
        if metadata:
            attrs = style.css(self.scale)
            self._prepare_pick_run("circle", style.symbol, style.zorder, attrs)
        else:
            self._flush_picks(id(self._active_frame()))
        capture = {"display": None, "element": None} if needs_anchor else None
        self._marker_display_capture = capture
        self._marker_paint_depth += 1
        try:
            super()._emit_marker_batch(xs, ys, sizes, colors, opacity_values, style, gid)
        finally:
            self._marker_paint_depth -= 1
            self._marker_display_capture = None
        if needs_anchor:
            group = capture["element"]
            if type(group) is not Group:
                raise RuntimeError("interactive marker batch capture missed its native group")
            for element, dx, dy in zip(group.children, xs, ys, strict=True):
                self._record_fixed_glyph(element, dx, dy)
        if not metadata:
            return
        self._accumulate_pick(
            "circle", style.symbol, style.zorder, xs, ys, sizes,
            colors, opacity_values, metadata, attrs,
        )
