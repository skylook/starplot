(function (global) {
  "use strict";

  // Materializing a million Plotly points would undo columnar transport. Keep
  // source indices in chunks and resolve large selections only as read.
  function selectedPoints(groups, length) {
    const pointAt = index => {
      let lo = 0, hi = groups.length;
      while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (index < groups[mid].end) hi = mid;
        else lo = mid + 1;
      }
      const group = groups[lo];
      return group.resolve(group.rows[index - group.start]);
    };
    if (length <= 4096) return Array.from({ length }, (_, i) => pointAt(i));
    const isIndex = key => typeof key === "string" && /^(0|[1-9][0-9]*)$/.test(key) && +key < length;
    return new Proxy(new Array(length), {
      has: (array, key) => isIndex(key) || key in array,
      get: (array, key) => isIndex(key) ? pointAt(+key) : array[key],
    });
  }

  function select(target, plan, helpers, polygon, lasso) {
    const { xaxis, yaxis, clipPoints, axisScales } = helpers.geometry();
    const rect = target.getBoundingClientRect();
    const { left, top, width, height } = rect;
    const ox = xaxis._offset, oy = yaxis._offset;
    const xs = polygon.map(p => p[0] - ox), ys = polygon.map(p => p[1] - oy);
    const min = (a, b) => Math.min(a, b), max = (a, b) => Math.max(a, b);
    const x0 = Math.max(-ox, xs.reduce(min)), x1 = Math.min(width - ox, xs.reduce(max));
    const y0 = Math.max(-oy, ys.reduce(min)), y1 = Math.min(height - oy, ys.reduce(max));
    const shape = xs.map((x, i) => [x, ys[i]]);
    const range = { x: [xaxis.p2c(x0), xaxis.p2c(x1)].sort((a, b) => a - b),
      y: [yaxis.p2c(y0), yaxis.p2c(y1)].sort((a, b) => a - b) };
    const groups = [];
    let length = 0;
    const leaves = new Map(plan.leaves.map(leaf => [leaf.node.id, leaf]));
    const pathIndex = target._starplotGridPick?.entries.pathIndex;
    target.data.forEach((trace, curveNumber) => {
      const leaf = leaves.get(trace.meta?.starplot_native_node);
      if (!leaf || leaf.kind !== "markers" || !leaf.layer.interactive || leaf.layer.interaction === "none") return;
      const entry = leaf.gridEntry;
      const fullData = target._fullData[curveNumber];
      // Grid-backed traces are intentionally invisible identity carriers. Use
      // their real leaf paint, not the carrier's transparent marker color.
      if (!fullData || (entry ? entry.trace !== trace : !trace.customdata || fullData.visible !== true)) return;
      if (leaf.ancestorOpacity === 0 || leaf.localOpacity === 0) return;
      const stroke = trace.marker.line;
      const strokeVisible = !entry && stroke.width > 0 && helpers.paint(stroke.color)?.alpha > 0;
      let visible = entry?.paintVisible;
      const resolve = i => {
        const point = entry ? helpers.point(entry, i, curveNumber, xaxis, yaxis) : {
          curveNumber, pointIndex: i, pointNumber: i, x: trace.x[i], y: trace.y[i],
          xaxis, yaxis, customdata: trace.customdata[i], text: trace.text[i],
        };
        point.data = trace;
        point.fullData = fullData;
        point.starplotSourceRow = trace.meta.starplot_source_rows[i];
        point.starplotFields = leaf.layer.hover_fields;
        return point;
      };
      function eligible(i) {
        const x = xaxis.l2p(trace.x[i]), y = yaxis.l2p(trace.y[i]);
        if (!(x >= x0 && x <= x1 && y >= y0 && y <= y1 && trace.marker.size[i] > 0)) return;
        if (lasso && !helpers.contains(x, y, shape)) return;
        if (clipPoints && !helpers.contains(x, y, clipPoints)) return;
        if (entry) {
          visible ||= entry.getPaintVisible();
          if (!visible[i]) return;
        } else if (!strokeVisible && !helpers.paint(trace.marker.color[i])?.alpha) return;
        if (pathIndex) {
          const hit = helpers.pathHit(pathIndex, trace.x[i], trace.y[i], ...axisScales,
            left + ox + x, top + oy + y);
          if (hit && (hit.unresolved || hit.entry.paintOrder > leaf.order)) return;
        }
        return true;
      }
      let group;
      function include(i) {
        if (!group || length - group.start === group.rows.length) {
          group = { start: length, rows: new Uint32Array(Math.min(trace.x.length, 4096)), resolve };
          groups.push(group);
        }
        group.rows[length - group.start] = i;
        group.end = ++length;
      }
      if (entry?.grid && helpers.candidates) {
        const [a, b] = range.x, [c, d] = range.y;
        // A warmed grid visits cells in spatial order. Preserve source order
        // across warm-up, and allow for Plotly pixel rounding at box edges.
        let found;
        helpers.candidates(entry.grid, (a + b) / 2, (c + d) / 2,
          (b - a) / 2 + 1 / axisScales[0], (d - c) / 2 + 1 / axisScales[1], i => {
            if (!eligible(i)) return;
            found ||= new Uint8Array(trace.x.length);
            found[i] = 1;
          });
        if (found) {
          for (let i = found.indexOf(1); i >= 0; i = found.indexOf(1, i + 1)) include(i);
        }
      } else {
        for (let i = 0; i < trace.x.length; ++i) if (eligible(i)) include(i);
      }
    });
    const result = { points: selectedPoints(groups, length), _starplotSelection: true };
    if (lasso) result.lassoPoints = { x: xs.map(x => xaxis.p2c(x)), y: ys.map(y => yaxis.p2c(y)) };
    else result.range = range;
    return result;
  }

  function installNativeSelection(target, plan, helpers) {
    target._starplotSelection?.destroy();
    const doc = target.ownerDocument;
    if (!doc?.createElementNS || !helpers.geometry || !target.setPointerCapture
        || !plan.leaves.some(leaf => leaf.kind === "markers" && leaf.layer.interactive)) return;
    let drag, svg, selected = false, suppressClick;
    const svgNs = "http://www.w3.org/2000/svg";
    const local = event => {
      const rect = target.getBoundingClientRect();
      return [event.clientX - rect.left, event.clientY - rect.top];
    };
    function reset(event) {
      if (drag && target.hasPointerCapture(drag.id)) target.releasePointerCapture(drag.id);
      drag = null;
      svg?.remove();
      svg = null;
      doc.removeEventListener("keydown", key, true);
      if (selected) {
        selected = false;
        if (event) target.emit("plotly_deselect", { event, _starplotSelection: true });
      }
    }
    function key(event) {
      if (event.key === "Escape") reset(event);
    }
    function click(event) {
      if (event.pointerId !== suppressClick || !target.contains(event.target)) return;
      event.stopImmediatePropagation();
      event.preventDefault();
      releaseClick();
    }
    function releaseClick() {
      doc.removeEventListener("click", click, true);
      suppressClick = null;
    }
    function start(event) {
      if (drag || event.isPrimary === false) return;
      releaseClick();
      if (event.button !== 0 || event.shiftKey === event.altKey
          || event.ctrlKey || event.metaKey || event.target.closest?.(".modebar")
          || target._starplotNativePlan !== plan || !helpers.geometry()) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      reset();
      target.setPointerCapture(event.pointerId);
      drag = { id: event.pointerId, lasso: event.altKey, points: [local(event)] };
      // Pointer capture prevents Plotly's pan, but even a cancelled drag can
      // generate a compatibility click. Intercept it before the grid listener.
      suppressClick = event.pointerId;
      doc.addEventListener("click", click, true);
      doc.addEventListener("keydown", key, true);
      svg = doc.createElementNS(svgNs, "svg");
      svg.setAttribute("class", "starplot-selection");
      svg.style.cssText = "position:absolute;inset:0;width:100%;height:100%;pointer-events:none;z-index:19";
      const path = doc.createElementNS(svgNs, "path");
      path.setAttribute("fill", "#38bdf8");
      path.setAttribute("fill-opacity", "0.16");
      path.setAttribute("stroke", "#38bdf8");
      path.setAttribute("stroke-dasharray", "5 3");
      svg.appendChild(path);
      target.appendChild(svg);
    }
    function move(event) {
      if (!drag || event.pointerId !== drag.id) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      const [x, y] = local(event), [[ax, ay]] = drag.points;
      if (drag.lasso) {
        const [bx, by] = drag.points.at(-1);
        if (Math.hypot(x - bx, y - by) >= 1) drag.points.push([x, y]);
      } else {
        drag.points = [[ax, ay], [x, ay], [x, y], [ax, y]];
      }
      svg.firstChild.setAttribute("d", "M" + drag.points.join("L") + "Z");
    }
    function finish(event) {
      if (!drag || event.pointerId !== drag.id) return;
      move(event);
      const { points, lasso } = drag;
      drag = null;
      if (points.length < 3 || (!lasso && (points[0][0] === points[2][0] || points[0][1] === points[2][1]))
          || !helpers.geometry() || target._starplotNativePlan !== plan) return reset();
      const result = select(target, plan, helpers, [...points, points[0]], lasso);
      selected = true;
      target.emit("plotly_selected", { ...result, event });
    }
    function cancel(event) {
      if (drag && drag.id === event.pointerId) reset(event);
    }
    const listeners = { pointerdown: start, pointermove: move, pointerup: finish,
      pointercancel: cancel, lostpointercapture: cancel };
    for (const [name, fn] of Object.entries(listeners)) target.addEventListener(name, fn, true);
    target.on("plotly_relayout", reset);
    target._starplotSelection = { destroy() {
      reset();
      releaseClick();
      for (const [name, fn] of Object.entries(listeners)) target.removeEventListener(name, fn, true);
      target.removeListener?.("plotly_relayout", reset);
      delete target._starplotSelection;
    } };
  }

  global.StarplotScene = Object.assign(global.StarplotScene || {}, { installNativeSelection });
})(globalThis);
