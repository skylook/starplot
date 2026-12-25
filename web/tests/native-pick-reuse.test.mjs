import test from "node:test";

import { Arrow, assert, loadRuntime } from "./test-helpers.mjs";

async function runtime() {
  return loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
}

function denseLeaf(spec, symbol = "circle") {
  return {
    spec,
    node: {
      id: "dense-markers",
      matrix: [1, 0, 0, -1, 10, 90],
      geometry: { symbol, precision: 2 },
    },
    layer: {
      id: "stars",
      group_id: "stars",
      interactive: true,
      interaction: "hover",
      hover_fields: [],
    },
    effective: { stroke: "none" },
  };
}

const unusedTable = {
  getChild(name) {
    throw new Error(`dense pick unexpectedly decoded ${name}`);
  },
};

test("dense circle pick reuses complete leaf columns and source rows", async () => {
  const api = await runtime();
  const spec = {
    kind: "markers-dense",
    symbol: "circle",
    precision: 2,
    x: new Float64Array([1, 2, 3]),
    y: new Float64Array([4, 5, 6]),
    size: new Float32Array([2, 4, 6]),
    rows: new Uint32Array([0, 1, 2]),
  };
  const leaf = denseLeaf(spec);

  const pick = api.nativeDensePickTrace(leaf, unusedTable, {});

  assert.equal(pick.x, spec.x);
  assert.equal(pick.y, spec.y);
  assert.equal(pick.marker.size, spec.size);
  assert.equal(pick.meta.starplot_source_rows, spec.rows);
  assert.equal(leaf.gridEntry.rows, spec.rows);
  assert.equal(leaf.gridEntry.x, spec.x);
  assert.equal(leaf.gridEntry.y, spec.y);
  assert.equal(leaf.gridEntry.size, spec.size);
});

test("square-capped dashed circles conservatively include cap-corner extent", async () => {
  const api = await runtime();
  assert.equal(api.nativePickRadius(40, 120, false), 80);
  assert.equal(api.nativePickRadius(40, 120, true), 100);
  assert.equal(api.nativePickRadius(40, 0, true), 20);
});

test("filtered circles and squares gather by dense leaf source row", async () => {
  const api = await runtime();
  const base = {
    kind: "markers-dense",
    precision: 2,
    x: new Float64Array([11.111, Number.NaN, 33.333, 44.444]),
    y: new Float64Array([51.111, 62.222, 73.333, 84.444]),
    size: new Float32Array([2, 4, 0, 8]),
    // nativeLeafData removed the non-finite and zero-size source rows.
    rows: new Uint32Array([0, 3]),
  };

  const circleLeaf = denseLeaf({ ...base, symbol: "circle" });
  const circle = api.nativeDensePickTrace(circleLeaf, unusedTable, {});
  assert.deepEqual(Array.from(circle.x), [base.x[0], base.x[3]]);
  assert.deepEqual(Array.from(circle.y), [base.y[0], base.y[3]]);
  assert.deepEqual(Array.from(circle.marker.size), [base.size[0], base.size[3]]);
  assert.equal(circle.meta.starplot_source_rows, base.rows);

  const squareLeaf = denseLeaf({ ...base, symbol: "square" }, "square");
  const square = api.nativeDensePickTrace(squareLeaf, unusedTable, {});
  assert.deepEqual(Array.from(square.x), [11.11, 44.44]);
  assert.deepEqual(Array.from(square.y), [51.11, 84.44]);
  assert.deepEqual(Array.from(square.marker.size), [2, 8]);
  assert.equal(square.meta.starplot_source_rows, base.rows);
});

test("dense picking retains every finite source identity past 100k rows", async () => {
  const api = await runtime();
  const total = 120_004;
  const columns = {
    x: Float64Array.from({ length: total }, (_, i) => i / total),
    y: new Float64Array(total).fill(50),
    size: new Float32Array(total).fill(3),
    color_index: new Uint8Array(total),
    opacity: new Float32Array(total).fill(1),
  };
  columns.x[1] = Number.NaN;
  columns.y[50_001] = Number.POSITIVE_INFINITY;
  columns.size[100_001] = 0;
  const excluded = new Set([1, 50_001, 100_001]);
  const expected = Array.from({ length: total }, (_, i) => i)
    .filter((i) => !excluded.has(i));
  const manifest = { palettes: [{ id: "white", colors: ["#ffffff"] }] };
  const leaf = denseLeaf(null);
  leaf.kind = "markers";
  leaf.plane = "data";
  leaf.layer.style = { palette_id: "white" };
  const table = Arrow.tableFromArrays(columns);
  leaf.spec = api.nativeLeafData(leaf, table, manifest);

  const pick = api.nativeDensePickTrace(leaf, unusedTable, manifest);

  assert.ok(expected.length > 100_000);
  assert.deepEqual(Array.from(pick.meta.starplot_source_rows), expected);
  assert.equal(leaf.gridEntry.rows, leaf.spec.rows);
  for (let i = 0; i < expected.length; i += 1) {
    const sourceRow = expected[i];
    assert.equal(pick.x[i], columns.x[sourceRow]);
    assert.equal(pick.y[i], columns.y[sourceRow]);
    assert.equal(pick.marker.size[i], columns.size[sourceRow]);
  }
});

test("grid click replay correlates the physical mouse lifecycle and current traces", async () => {
  const api = await runtime();
  const axes = {
    xaxis: { _offset: 0, l2p: (value) => value - 20, p2c: (value) => value + 20 },
    yaxis: { _offset: 0, l2p: (value) => 90 - value, p2c: (value) => 90 - value },
  };
  const listeners = {};
  const handlers = {};
  const trace = { meta: { starplot_layer_id: "stars" } };
  const rendered = { meta: { starplot_layer_id: "stars", rendered: true } };
  const target = {
    ownerDocument: { createElement: () => ({ style: {}, textContent: "" }) },
    addEventListener(type, fn, capture) { (listeners[type] ||= []).push({ fn, capture }); },
    appendChild() {},
    on(name, fn) { (handlers[name] ||= []).push(fn); },
    emit(name, event) {
      for (const fn of handlers[name] || []) fn(event);
      this.emitted.push([name, event]);
    },
    getBoundingClientRect: () => ({ left: 0, top: 0 }),
    data: [trace], _fullData: [rendered], emitted: [],
    dispatch(type, event) {
      for (const { fn, capture } of listeners[type] || []) {
        if (capture) fn(event);
      }
      for (const { fn, capture } of listeners[type] || []) {
        if (!capture) fn(event);
      }
    },
  };
  const entry = {
    layerId: "stars", trace,
    x: new Float64Array([40, 60]), y: new Float64Array([50, 70]),
    size: new Float32Array([4, 4]), rows: [3, 8], names: ["object_id"],
    fieldColumns: [{ 3: "hd-3", 8: "hd-8" }],
    symbol: "circle", lineWidth: 0, grid: null, maxRadiusPx: 0,
  };
  let reinstallBeforeGridListener = false;
  target.on("plotly_click", (event) => {
    if (event._starplotGrid || !reinstallBeforeGridListener) return;
    reinstallBeforeGridListener = false;
    target.data = [{ meta: { unrelated: true } }, replacement];
    target._fullData = [{ meta: { unrelated: true } }, replacementFull];
    api._installGridPick(target, [replacementEntry], () => ({
      xaxis: axes.xaxis, yaxis: axes.yaxis, clipPoints: null,
    }));
  });
  api._installGridPick(target, [entry], () => ({
    xaxis: axes.xaxis, yaxis: axes.yaxis, clipPoints: null,
  }));

  const firstDown = { type: "mousedown", button: 0, clientX: 20, clientY: 40 };
  target.dispatch("mousedown", firstDown);
  target.emit("plotly_click", { points: [{ pointIndex: 0 }], event: firstDown });
  target.dispatch("mouseup", { type: "mouseup", button: 0 });
  target.dispatch("click", { type: "click", detail: 1, button: 0, clientX: 20, clientY: 40 });
  let clicks = target.emitted.filter(([name]) => name === "plotly_click");
  assert.equal(clicks.length, 1, "one physical click must not replay a second grid click");

  // A following physical click without a Plotly event remains eligible for
  // the grid fallback and must resolve its own, different source row.
  target.dispatch("mousedown", { type: "mousedown", button: 0, clientX: 40, clientY: 20 });
  target.dispatch("mouseup", { type: "mouseup", button: 0 });
  target.dispatch("click", { type: "click", detail: 1, button: 0, clientX: 40, clientY: 20 });
  clicks = target.emitted.filter(([name]) => name === "plotly_click");
  assert.equal(clicks.length, 2);
  assert.equal(clicks[1][1].points[0].customdata[0], "hd-8");
  assert.equal(clicks[1][1].points[0].data, trace);
  assert.equal(clicks[1][1].points[0].fullData, rendered);

  const replacement = { meta: { starplot_layer_id: "stars", rendered: true } };
  const replacementFull = { meta: { starplot_layer_id: "stars", full: true } };
  const replacementEntry = { ...entry, trace: replacement };
  replacementEntry.curveNumber = 0; // stale before its current trace moves to curve 1.
  const listenersBefore = ["mousedown", "click"].map((type) =>
    listeners[type].length);
  reinstallBeforeGridListener = true;
  const thirdDown = { type: "mousedown", button: 0, clientX: 20, clientY: 40 };
  target.dispatch("mousedown", thirdDown);
  target.emit("plotly_click", { points: [{ pointIndex: 0 }], event: thirdDown });
  target.dispatch("mouseup", { type: "mouseup", button: 0 });
  target.dispatch("click", { type: "click", detail: 1, button: 0, clientX: 20, clientY: 40 });
  clicks = target.emitted.filter(([name]) => name === "plotly_click");
  assert.equal(clicks.length, 3, "a synchronous render must not revive its retired click");
  const listenersAfter = ["mousedown", "click"].map((type) =>
    listeners[type].length);
  assert.deepEqual(listenersAfter, listenersBefore, "picker reuse must not add DOM handlers");

  target.dispatch("mousedown", { type: "mousedown", button: 0, clientX: 20, clientY: 40 });
  target.dispatch("mouseup", { type: "mouseup", button: 0 });
  target.dispatch("click", { type: "click", detail: 1, button: 0, clientX: 20, clientY: 40 });
  clicks = target.emitted.filter(([name]) => name === "plotly_click");
  assert.equal(clicks.length, 4, "the next physical click must use the new generation");
  assert.equal(clicks[3][1].points[0].data, replacement);
  assert.equal(clicks[3][1].points[0].fullData, replacementFull);
  assert.equal(clicks[3][1].points[0].curveNumber, 1);

  const replacementAfterAdapter = { meta: { starplot_layer_id: "stars", after: true } };
  const replacementAfterFull = { meta: { starplot_layer_id: "stars", full: true } };
  const replacementAfterEntry = { ...entry, trace: replacementAfterAdapter };
  let reinstallAfterGridListener = true;
  target.on("plotly_click", (event) => {
    if (event._starplotGrid || !reinstallAfterGridListener) return;
    reinstallAfterGridListener = false;
    target.data = [replacementAfterAdapter];
    target._fullData = [replacementAfterFull];
    api._installGridPick(target, [replacementAfterEntry], () => ({
      xaxis: axes.xaxis, yaxis: axes.yaxis, clipPoints: null,
    }));
  });
  const beforeAfterAdapterReplacement = clicks.length;
  const fourthDown = { type: "mousedown", button: 0, clientX: 20, clientY: 40 };
  target.dispatch("mousedown", fourthDown);
  target.emit("plotly_click", { points: [{ pointIndex: 0 }], event: fourthDown });
  target.dispatch("mouseup", { type: "mouseup", button: 0 });
  target.dispatch("click", { type: "click", detail: 1, button: 0, clientX: 20, clientY: 40 });
  clicks = target.emitted.filter(([name]) => name === "plotly_click");
  assert.equal(clicks.length, beforeAfterAdapterReplacement + 1,
    "replacement after the adapter listener must not revive the same gesture");

  target.dispatch("mousedown", { type: "mousedown", button: 0, clientX: 40, clientY: 20 });
  target.dispatch("mouseup", { type: "mouseup", button: 0 });
  target.dispatch("click", { type: "click", detail: 1, button: 0, clientX: 40, clientY: 20 });
  clicks = target.emitted.filter(([name]) => name === "plotly_click");
  assert.equal(clicks.length, beforeAfterAdapterReplacement + 2,
    "the next physical gesture remains eligible after retired-token consumption");
  assert.equal(clicks.at(-1)[1].points[0].data, replacementAfterAdapter);
  assert.equal(clicks.at(-1)[1].points[0].fullData, replacementAfterFull);

  const beforeStaleEntry = clicks.length;
  api._installGridPick(target, [entry], () => ({
    xaxis: axes.xaxis, yaxis: axes.yaxis, clipPoints: null,
  }));
  target.dispatch("mousedown", { type: "mousedown", button: 0, clientX: 20, clientY: 40 });
  target.dispatch("mouseup", { type: "mouseup", button: 0 });
  target.dispatch("click", { type: "click", detail: 1, button: 0, clientX: 20, clientY: 40 });
  assert.equal(target.emitted.filter(([name]) => name === "plotly_click").length,
    beforeStaleEntry, "a retired trace must not anchor a current unrelated curve");

  target.data = [trace];
  target._fullData = [];
  api._installGridPick(target, [entry], () => ({
    xaxis: axes.xaxis, yaxis: axes.yaxis, clipPoints: null,
  }));
  const beforeMissingFullData = target.emitted.filter(([name]) =>
    name === "plotly_click").length;
  target.dispatch("mousedown", { type: "mousedown", button: 0, clientX: 20, clientY: 40 });
  target.dispatch("mouseup", { type: "mouseup", button: 0 });
  target.dispatch("click", { type: "click", detail: 1, button: 0, clientX: 20, clientY: 40 });
  assert.equal(target.emitted.filter(([name]) => name === "plotly_click").length,
    beforeMissingFullData, "a current data trace without its fullData anchor must fail closed");
});
