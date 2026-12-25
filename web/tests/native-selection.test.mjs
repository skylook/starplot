import test from "node:test";
import { assert, loadRuntime } from "./test-helpers.mjs";

class Events {
  handlers = new Map();
  addEventListener(name, fn) {
    if (!this.handlers.has(name)) this.handlers.set(name, new Set());
    this.handlers.get(name).add(fn);
  }
  removeEventListener(name, fn) { this.handlers.get(name)?.delete(fn); }
  send(name, payload) {
    for (const fn of this.handlers.get(name) || []) fn(payload);
  }
}

async function fixture(count = 1, withGrid = true) {
  const api = await loadRuntime(["starplot-selection.js", "plotly-scene-adapter.js"]);
  const doc = new Events(), target = new Events();
  doc.createElementNS = () => ({
    style: {}, setAttribute() {}, appendChild(node) { this.firstChild = node; },
    remove() { target.overlay = null; },
  });
  const trace = {
    meta: { starplot_native_node: "leaf", starplot_source_rows: Uint32Array.from({ length: count }, (_, i) => i + 2) },
    x: new Float64Array(count).fill(5), y: new Float64Array(count).fill(5),
    marker: { size: new Float32Array(count).fill(2), line: { width: 0 } },
  };
  let reads = 0;
  const entry = {
    trace, rows: trace.meta.starplot_source_rows, x: trace.x, y: trace.y, paintOrder: 1,
    names: ["object_id"], fieldColumns: [new Proxy({}, { get: (_obj, key) => { reads++; return "hip:" + key; } })],
    getPaintVisible: () => new Uint8Array(count).fill(1),
    grid: withGrid ? api._gridPickIndex(trace.x, trace.y) : undefined,
  };
  const leaf = { kind: "markers", node: { id: "leaf" }, layer: { interactive: true, hover_fields: entry.names },
    gridEntry: entry, order: 1 };
  const plan = { leaves: [leaf] };
  const events = [];
  Object.assign(target, {
    ownerDocument: doc, _starplotNativePlan: plan, _starplotGridPick: { entries: [entry] },
    data: [trace], _fullData: [{ visible: false }],
    getBoundingClientRect() { return { left: 3, top: 7, width: 100, height: 100 }; },
    appendChild(node) { this.overlay = node; }, on: target.addEventListener,
    removeListener: target.removeEventListener, contains: node => node === target,
    emit: (...args) => events.push(args), setPointerCapture(id) { this.capture = id; },
    hasPointerCapture(id) { return this.capture === id; }, releasePointerCapture() { this.capture = null; },
  });
  const axis = { _offset: 4, l2p: x => 2 * x, p2c: x => x / 2 };
  const geometry = { xaxis: axis, yaxis: axis, axisScales: [2, 2], clipPoints: null };
  const helpers = { geometry: () => geometry, point: api._gridPickPoint,
    contains: (x, y, clip) => x >= clip.min && x <= clip.max,
    candidates: (_grid, _x, _y, _rx, _ry, visit) => {
      for (let i = count - 1; i >= 0; i--) visit(i);
    } };
  const install = () => api.installNativeSelection(target, plan, helpers);
  install();
  function pointer(type, x, y, extra = {}) {
    const event = { clientX: x + 7, clientY: y + 11, target, button: 0, pointerId: 4,
      shiftKey: true, altKey: false, preventDefault() { this.prevented = true; },
      stopImmediatePropagation() { this.stopped = true; }, ...extra };
    (type === "click" ? doc : target).send(type, event);
    return event;
  }
  return { trace, entry, leaf, target, doc, plan, geometry, helpers, pointer, events, install, reads: () => reads };
}

test("large grid selection resolves only requested rows and preserves source rows across react", async () => {
  const f = await fixture(100_001);
  f.pointer("pointerdown", 20, 20);
  const release = f.pointer("pointerup", 1, 1);
  const [[name, event]] = f.events;
  assert.equal(name, "plotly_selected");
  assert.equal(event.event, release);
  assert.equal(f.reads(), 0);
  assert.equal(event.points.length, 100_001);
  assert.ok(Array.isArray(event.points));
  assert.equal(event.points[0].customdata[0], "hip:2");
  assert.equal(event.points.at(-1).customdata[0], "hip:100002");
  assert.deepEqual(Array.from(event.points.slice(4095, 4097), p => p.starplotSourceRow), [4097, 4098]);
  assert.equal(f.reads(), 4);
  f.target.data = [];
  f.target._fullData = [];
  f.target._starplotSelection.destroy();
  assert.equal(event.points[45000].data, f.trace);
  assert.equal(event.points[45000].customdata[0], "hip:45002");
});

test("cold index uses current axes, source clip, visibility and occlusion in paint order", async () => {
  const f = await fixture(6, false);
  f.trace.x.set([5, 6, 7, 8, 9, 10]);
  f.geometry.clipPoints = { min: 9, max: 19 };
  f.entry.paintVisible = [true, false, true, true, true, true];
  f.target._starplotGridPick.entries.pathIndex = {};
  f.helpers.pathHit = (_index, x, _y, _sx, _sy, clientX) => {
    assert.equal(clientX, x * 2 + 7);
    return x === 5 ? { entry: { paintOrder: 0 } }
      : x === 7 ? { unresolved: true } : x === 8 ? { entry: { paintOrder: 2 } } : null;
  };
  f.pointer("pointerdown", 0, 0);
  f.pointer("pointerup", 22, 12);
  const result = f.events[0][1];
  assert.deepEqual(Array.from(result.points, p => p.customdata[0]), ["hip:2", "hip:6"]);
  assert.deepEqual(Array.from(result.range.x), [0, 11]);
  assert.deepEqual(Array.from(result.range.y), [0, 6]);
});

test("unmodified drag passes through, cancel/relayout/teardown clear overlays and listeners", async () => {
  const f = await fixture();
  assert.equal(f.pointer("pointerdown", 0, 0, { shiftKey: false }).prevented, undefined);
  assert.equal(f.pointer("pointerdown", 0, 0).stopped, true);
  f.pointer("pointercancel", 12, 12);
  assert.equal(f.target.overlay, null);
  assert.equal(f.events.length, 0);
  f.install();
  f.pointer("pointerdown", 1, 1);
  f.pointer("pointerup", 20, 20);
  assert.equal(f.pointer("click", 20, 20).prevented, true);
  assert.equal(f.pointer("click", 20, 20).prevented, undefined);
  assert.equal(f.events.length, 1);
  f.target.send("plotly_relayout", {});
  assert.equal(f.events.at(-1)[0], "plotly_deselect");
  assert.equal(f.target.overlay, null);
  f.pointer("pointerdown", 1, 1);
  f.target._starplotSelection.destroy();
  for (const el of [f.target, f.doc]) {
    for (const handlers of el.handlers.values()) assert.equal(handlers.size, 0);
  }
  assert.equal(f.target.overlay, null);
  assert.equal(f.target.capture, null);
});
