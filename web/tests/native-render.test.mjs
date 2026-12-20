import test from "node:test";
import {
  Arrow,
  assert,
  bindManifestHash,
  loadRuntime,
  sha256,
  tableWithSceneMetadata,
} from "./test-helpers.mjs";

// P2b3a bounded native-HTML slice.  The fixtures below are Scene manifests with
// a native_display descriptor in the exact shape produced by the Python
// SceneCompiler: one root svg, a paper background rect, a nested axes svg, a
// clipped content group, leaf layers, and an unclipped axes border.

const NATIVE_LAYER_ATTRS = Object.freeze(Object.fromEntries(Object.entries({
  paper: { fill: "#ffffff", stroke: "#000000", "stroke-width": 0, "stroke-linecap": "round" },
  axes: { fill: "#ffffff", stroke: "#000000", "stroke-width": 0, "stroke-linecap": "round" },
  "axes-bg": { fill: "#ffffff", stroke: "#000000", "stroke-width": 0, "stroke-linecap": "round" },
  stars: { fill: "#ff0000", stroke: "#000000", "stroke-width": 1, "stroke-opacity": 1, "stroke-linecap": "square" },
  dso: { fill: "#55aaee", stroke: "#000000", "stroke-width": 1, "stroke-opacity": 1, "stroke-linejoin": "miter" },
  border: { fill: "none", stroke: "#000000", "stroke-width": 2, "stroke-opacity": 1, "stroke-linecap": "square" },
}).map(([key, value]) => [key, Object.freeze(value)])));

function nativeNodes() {
  return [
    { id: "node-0", parent: null, source_id: "figure", kind: "svg",
      matrix: [1, 0, 0, -1, 0, 100], attrs: {}, geometry: { width: 100, height: 100 }, layer: null },
    { id: "node-1", parent: "node-0", source_id: null, kind: "rect",
      matrix: [1, 0, 0, -1, 0, 100], attrs: { ...NATIVE_LAYER_ATTRS.paper },
      geometry: { x: 0, y: 0, width: 100, height: 100 }, layer: "paper" },
    { id: "node-2", parent: "node-0", source_id: "axes", kind: "svg",
      matrix: [1, 0, 0, -1, 20, 90], attrs: {}, geometry: { width: 60, height: 80 }, layer: null },
    { id: "node-3", parent: "node-2", source_id: "axes", kind: "group",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { "clip-path": "url(#axes-clip)" }, geometry: {}, layer: null },
    { id: "node-4", parent: "node-3", source_id: "axes-background", kind: "polygon",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...NATIVE_LAYER_ATTRS.axes },
      geometry: { points: [[0, 0], [60, 0], [60, 80], [0, 80], [0, 0]] }, layer: "axes-bg" },
    { id: "node-5", parent: "node-3", source_id: "markers", kind: "markers",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...NATIVE_LAYER_ATTRS.stars },
      geometry: { symbol: "circle", precision: 4 }, layer: "stars" },
    { id: "node-8", parent: "node-3", source_id: "dso", kind: "polygon",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...NATIVE_LAYER_ATTRS.dso },
      geometry: { points: [[30, 40], [50, 40], [50, 60], [30, 60], [30, 40]] }, layer: "dso" },
    { id: "node-6", parent: "node-0", source_id: null, kind: "group",
      matrix: [1, 0, 0, -1, 20, 90], attrs: {}, geometry: {}, layer: null },
    { id: "node-7", parent: "node-6", source_id: null, kind: "polyline",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...NATIVE_LAYER_ATTRS.border },
      geometry: { points: [[-1, -1], [-1, 81], [61, 81], [61, -1], [-1, -1]] }, layer: "border" },
  ];
}

function nativeDefinitions() {
  return {
    "axes-clip": {
      kind: "clip",
      geometry: { points: [[0, 0], [60, 0], [60, 80], [0, 80], [0, 0]] },
    },
  };
}

const ABSOLUTE = { kind: "absolute-f64", origin: 0, scale: 1, max_error_pixels: 0 };

async function nativeLayer(id, kind, columns, extra = {}) {
  const table = tableWithSceneMetadata(columns, {
    id, kind,
    coordinateEncoding: kind === "gradient" ? {} : { x: ABSOLUTE, y: ABSOLUTE },
  });
  const bytes = Arrow.tableToIPC(table, "stream");
  return {
    entry: {
      id, kind, group_id: id, required: true, zorder: 1, load_priority: 1,
      coordinate_space: "data", clip_id: extra.clipId ?? null,
      style_id: `style-${id}`, interactive: false, interaction: "none",
      hover_fields: [], row_count: table.numRows, byte_length: bytes.byteLength,
      content_hash: await sha256(bytes),
      coordinate_encoding: kind === "gradient" ? {} : { x: ABSOLUTE, y: ABSOLUTE },
      data_source: { format: "arrow-ipc-stream", uri: `${id}.arrow` },
      ...(extra.entry || {}),
    },
    table,
    bytes: Buffer.from(bytes).toString("base64"),
  };
}

async function nativeManifestFixture(change = () => {}, scatterRows = null, polygonColumns = null) {
  const stars = await nativeLayer("stars", "scatter", scatterRows || {
    x: new Float64Array([18.5, 40, 79, 90]),       // 18.5 partially outside, 90 fully outside
    y: new Float64Array([50, 50, 50, 50]),
    size: new Float32Array([4, 4, 4, 4]),
    color_index: new Uint8Array([0, 0, 0, 0]),
    opacity: new Float32Array([1, 1, 1, 1]),
  }, { clipId: "axes-clip" });
  const paper = await nativeLayer("paper", "polygon", {
    polygon_id: new Uint32Array([0, 0, 0, 0]), ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([0, 100, 100, 0]), y: new Float64Array([0, 0, 100, 100]),
  });
  const axesBg = await nativeLayer("axes-bg", "polygon", {
    polygon_id: new Uint32Array([0, 0, 0, 0]), ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([20, 80, 80, 20]), y: new Float64Array([10, 10, 90, 90]),
  }, { clipId: "axes-clip" });
  const border = await nativeLayer("border", "line", {
    path_id: new Uint32Array([0, 0, 0, 0, 0]), vertex_index: new Uint32Array([0, 1, 2, 3, 4]),
    x: new Float64Array([19, 19, 81, 81, 19]), y: new Float64Array([9, 91, 91, 9, 9]),
  });
  const dso = polygonColumns ? await nativeLayer("dso", "polygon", polygonColumns,
    { clipId: "axes-clip", entry: {
      interactive: true, interaction: "hover-and-detail",
      hover_fields: ["object_id", "name", "type", "magnitude", "ra", "dec", "dso_type"],
    } }) : null;
  const layers = [paper, axesBg, stars, ...(dso ? [dso] : []), border];
  const nodes = nativeNodes();
  if (!dso) nodes.splice(nodes.findIndex((node) => node.id === "node-8"), 1);
  const manifest = {
    schema_version: "1.0",
    scene_id: "native-test",
    content_hash: `sha256:${"0".repeat(64)}`,
    minimum_loader_version: "1.1",
    viewport: {
      reference_width: 100, reference_height: 100,
      data_bounds: { x_min: 20, x_max: 80, y_min: 10, y_max: 90 },
      paper_background: "#ffffff", axes_background: "#ffffff",
      source_axes_width: 60, target_axes_width: 60,
      show_legend: false, legend_labels: [], transparent: false, dpi: 100,
      margin: { l: 20, r: 20, t: 10, b: 10, autoexpand: false },
    },
    coordinate_spaces: {},
    clips: [{ id: "axes-clip", kind: "polygon", points: [[20, 90], [80, 90], [80, 10], [20, 10], [20, 90]] }],
    styles: layers.map((layer) => ({
      id: `style-${layer.entry.id}`,
      value: { source_units: "svg_pixels", native_attrs: NATIVE_LAYER_ATTRS[layer.entry.id] || {} },
    })),
    palettes: [{ id: "palette-stars", colors: ["#ff0000"] }],
    layers: layers.map((layer) => layer.entry),
    capabilities: { viewport_query: false, lod: false, magnitude_filter: false, catalog_detail: false, max_batch_rows: 250000 },
    extensions: { native_display: { version: 1, nodes, definitions: nativeDefinitions() } },
  };
  manifest.styles.find((s) => s.id === "style-stars").value.palette_id = "palette-stars";
  await change(manifest);
  const manifestJson = await bindManifestHash(manifest);
  const inlineLayers = Object.fromEntries(layers.map((layer) => [layer.entry.id, layer.bytes]));
  return { manifest, manifestJson, inlineLayers };
}

async function nativeRuntime(extras = {}) {
  return loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"], extras);
}

test("attached paper text decode is explicit and payload mismatches refuse", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeFullFixture(m => {
    m.minimum_loader_version = "1.3";
    m.extensions.native_display.version = 2;
    m.extensions.native_display.nodes.at(-1).geometry.attachment = { kind: "data", anchor: [17.5, 6.5] };
  });
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const leaf = plan.leaves.find(l => l.layer.id === "title");
  const table = tableWithSceneMetadata({ x: new Float64Array([50]), y: new Float64Array([96]),
    text: ["chart"], rotation: new Float32Array([0]), x_offset: new Float32Array([0]),
    y_offset: new Float32Array([0]), style_id: ["style-title"] }, { id: "title", kind: "text" });
  const spec = runtime.nativeLeafData(leaf, table, fixture.manifest);
  assert.deepEqual(Array.from(spec.glyphs[0].attachment.anchor), [37.5, 83.5]);
  assert.deepEqual(Array.from(spec.glyphs[0].attachment.offset), [12.5, 12.5]);
  for (const [field, value] of [["x", 51], ["y", 95], ["text", "forged"],
    ["rotation", 1], ["x_offset", 1], ["y_offset", 1]]) {
    const columns = { x: [50], y: [96], text: ["chart"], rotation: [0], x_offset: [0],
      y_offset: [0], style_id: ["style-title"], [field]: [value] };
    assert.throws(() => runtime.nativeLeafData(leaf,
      tableWithSceneMetadata(columns, { id: "title", kind: "text" }), fixture.manifest), /attachment/);
  }
  for (const change of [
    m => { m.extensions.native_display.nodes.at(-1).matrix = [0, -1, -1, 0, 20, 90]; },
    m => { m.layers.at(-1).row_count = 2; },
    m => { m.layers.at(-1).interaction = "hover"; },
    m => { m.extensions.native_display.nodes.at(-1).attrs["clip-path"] = "url(#axes-clip)"; },
  ]) {
    const bad = structuredClone(fixture.manifest);
    change(bad);
    assert.throws(() => runtime.preflightNativeManifest(bad), /native-display/);
  }
});

test("attached paper with sparse traces keeps offsets without requiring affine fields", async () => {
  const element = tag => ({ tag, attrs: {}, style: {}, children: [], isConnected: true,
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k] ?? null; }, removeAttribute(k) { delete this.attrs[k]; },
    appendChild(c) { this.children = this.children.filter(x => x !== c); this.children.push(c); },
    prepend(c) { this.children.unshift(c); }, replaceChildren(...c) { this.children = c; },
    addEventListener() {}, querySelector(s) { return this.children.find(c => c.tag === s) || null; },
    querySelectorAll() { return []; } });
  const document = { createElementNS: (_, tag) => element(tag) };
  const runtime = await nativeRuntime({ document });
  const root = element("svg"), scatter = element("g"), handlers = {};
  root.querySelector = s => s.includes("scatterlayer") ? scatter : null;
  const glyph = { tag: "text", text: "attached", x: 42.5, y: 62.5,
    attachment: { anchor: [30, 50], offset: [12.5, 12.5] } };
  const leaf = { kind: "text", plane: "paper", spec: { kind: "text", glyphs: [glyph],
    attrs: { "font-size": 14, "stroke-width": 1 } }, node: { id: "attached", layer: "text", geometry: { attachment: { kind: "data" } } },
    clip: null, localOpacity: null, opacityGroup: null, order: 0 };
  // Real sparse marker traces do not get a DOM-leaf spec. They must neither
  // crash the affine search nor make per-point/text scenes require _m/_b.
  const sparse = { kind: "markers", plane: "data", node: { id: "sparse" } };
  const plan = { leaves: [sparse, leaf], groups: [], gradients: [], clip: null, width: 100, height: 100,
    viewport: { dpi: 300 } };
  const target = { ownerDocument: document, _starplotNativePlan: plan, _starplotNativeClipId: "attachment",
    _fullLayout: { xaxis: { _offset: 7, l2p: x => x * 2 + 3 },
      yaxis: { _offset: 11, l2p: y => 200 - y * 3 }, _size: { w: 170, h: 65 } },
    children: [], appendChild(c) { this.children.push(c); }, on(e, h) { handlers[e] = h; },
    getBoundingClientRect: () => ({ left: 0, top: 0 }),
    querySelector(s) { return s === "svg.main-svg" ? root
      : this.children.find(c => c.attrs.class === "starplot-native-shield") || null; } };
  runtime._installNativeDecorations(target, plan, {});
  const check = (expectedX, expectedY) => {
    const { el } = target._starplotNativeState.leaves[0].glyphEls[0];
    const p = target._starplotNativeState.paper.attrs.transform.match(/matrix\((.*)\)/)[1].split(",").map(Number);
    const c = el.attrs.transform.match(/matrix\((.*)\)/)[1].split(",").map(Number);
    assert.ok(Math.abs(p[0] * c[0] - 1) < 1e-12);
    assert.ok(Math.abs(p[3] * c[3] - 1) < 1e-12);
    assert.ok(Math.abs(p[0] * c[4] - expectedX) < 1e-10);
    assert.ok(Math.abs(p[3] * c[5] + p[5] - expectedY) < 1e-10);
    assert.equal(el.attrs["font-size"], "14");
    assert.equal(el.attrs["stroke-width"], "1");
  };
  check(82.5, 48.5);
  target._fullLayout._size = { w: 52, h: 180 };
  target._fullLayout.xaxis.l2p = x => 4 * x - 10;
  target._fullLayout.yaxis.l2p = y => 170 - y;
  handlers.plotly_afterplot();
  check(129.5, 118.5);
  glyph.attachment.offset = [0, 0];
  handlers.plotly_afterplot();
  check(117, 131);
  const before = target._starplotNativeState.paper.attrs.transform;
  target._fullLayout._size.w = 0;
  assert.throws(() => handlers.plotly_afterplot(), /attachment live coordinates/);
  assert.equal(target._starplotNativeState.paper.attrs.transform, before);
  target._fullLayout._size.w = 52;
  target._fullLayout.xaxis.l2p = () => Infinity;
  assert.throws(() => handlers.plotly_afterplot(), /attachment live coordinates/);
  assert.equal(target._starplotNativeState.paper.attrs.transform, before);
});

// ---------------------------------------------------------------------------
// Manifest-level preflight: the supported subset passes, anything else refuses
// with node/layer/clip context before any Arrow payload is decoded.
// ---------------------------------------------------------------------------

test("native preflight accepts the bounded sparse marker scene", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture();
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  assert.equal(plan.leaves.length, 3);        // axes backing + markers + border
  assert.equal(plan.leaves[1].kind, "markers");
  assert.equal(plan.leaves[1].plane, "data");
  assert.equal(plan.leaves[2].kind, "polyline");
  assert.equal(plan.leaves[2].plane, "paper");
  assert.equal(plan.paperColor, "rgba(255,255,255,1)");
  assert.equal(plan.axesColor, "rgba(0,0,0,0)");
  assert.deepEqual({ ...plan.bounds }, { x0: 20, y0: 10, x1: 80, y1: 90 });
});

test("rectangular axes backing remains a moving clipped leaf rather than fixed ink", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture();
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const layout = runtime.nativeSceneLayout(fixture.manifest, plan);
  assert.equal(layout.plot_bgcolor, "rgba(0,0,0,0)");
  assert.equal(layout.paper_bgcolor, "rgba(255,255,255,1)");
  assert.equal(plan.leaves[0].layer.id, "axes-bg");
  assert.equal(plan.leaves[0].plane, "data");
  assert.equal(plan.leaves[0].clip, "axes-clip");
});

test("native preflight admits an opted-in data-plane identity polygon", async () => {
  const runtime = await nativeRuntime();
  const columns = {
    polygon_id: new Uint32Array([0, 0, 0, 0]),
    ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([30, 50, 50, 30]), y: new Float64Array([40, 40, 60, 60]),
    object_id: ["m:17", "m:17", "m:17", "m:17"],
    name: Array(4).fill("Identity Test DSO"), type: Array(4).fill("dso"),
    magnitude: new Float64Array([8.25, 8.25, 8.25, 8.25]),
    ra: new Float64Array([45, 45, 45, 45]), dec: new Float64Array([5, 5, 5, 5]),
    dso_type: Array(4).fill("G"),
  };
  const fixture = await nativeManifestFixture(() => {}, null, columns);
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  assert.equal(plan.leaves.find((leaf) => leaf.layer.id === "dso").kind, "polygon");
  assert.equal(plan.leaves.find((leaf) => leaf.layer.id === "dso").plane, "data");
});

test("path-mode marker arbitration ignores transparent gradient rows and inherited opacity", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((manifest) => {
    manifest.palettes[0].colors = ["url(#empty-gradient)"];
    manifest.extensions.native_display.definitions["empty-gradient"] = {
      kind: "linearGradient",
      geometry: { x1: 0, y1: 0, x2: 1, y2: 0,
        stops: [[0, "#ff0000", 0], [1, "#0000ff", 0]] },
    };
    manifest.extensions.native_display.nodes.find((node) => node.id === "node-3")
      .attrs.opacity = 0.5;
    manifest.extensions.native_display.nodes.find((node) => node.id === "node-5")
      .geometry.dense = true;
  });
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const marker = plan.leaves.find((leaf) => leaf.kind === "markers");
  assert.equal(marker.ancestorOpacity, 0.5);

  const values = {
    color_index: new Uint8Array([0]), opacity: new Float32Array([1]),
  };
  const table = { numRows: 1, getChild(name) {
    return values[name] && { length: values[name].length, toArray: () => values[name] };
  } };
  const pickLeaf = {
    node: { id: "node-5", geometry: { symbol: "circle", precision: 4 },
      matrix: [1, 0, 0, -1, 20, 90] },
    layer: { ...fixture.manifest.layers.find((layer) => layer.id === "stars"),
      interactive: true, interaction: "hover-and-detail",
      hover_fields: ["object_id"] },
    effective: { stroke: "none" }, localOpacity: null,
    ancestorOpacity: marker.ancestorOpacity, order: 1,
    spec: { kind: "markers-dense", size: new Float32Array([4]),
      x: new Float64Array([40]), y: new Float64Array([50]),
      rows: new Uint32Array([0]) },
  };
  runtime.nativeDensePickTrace(pickLeaf, table, fixture.manifest, true);
  assert.deepEqual(Array.from(pickLeaf.gridEntry.paintVisible), [0]);

  fixture.manifest.extensions.native_display.definitions["empty-gradient"].geometry.stops =
    [[0, "#ff0000", 1], [1, "#0000ff", 1]];
  pickLeaf.effective["fill-opacity"] = 0;
  runtime.nativeDensePickTrace(pickLeaf, table, fixture.manifest, true);
  assert.deepEqual(Array.from(pickLeaf.gridEntry.paintVisible), [0]);
  pickLeaf.effective["fill-opacity"] = 1;
  runtime.nativeDensePickTrace(pickLeaf, table, fixture.manifest, true);
  assert.deepEqual(Array.from(pickLeaf.gridEntry.paintVisible), [1]);
});

test("native path identity accepts wire strings and checks finalized column lengths", async () => {
  const runtime = await nativeRuntime();
  const columns = { object_id: ["custom:17", "custom:17", "custom:17"],
    name: ["generic", "generic", "generic"] };
  const table = {
    numRows: 3,
    getChild(name) {
      const values = columns[name];
      return values && { length: values.length, toArray: () => values };
    },
  };
  const leaf = {
    node: { id: "node-generic", layer: "generic", source_id: "test" },
    layer: { hover_fields: ["object_id", "name"] },
    effective: {}, clip: "axes-clip", order: 4,
    spec: { paths: [{ points: [[1, 2], [4, 2], [4, 6]] }] },
  };
  const entry = runtime.nativeInteractivePathEntry(leaf, table);
  assert.equal(entry.fieldColumns[0][0], "custom:17");
  columns.object_id[0] = 17;
  assert.throws(() => runtime.nativeInteractivePathEntry(leaf, table),
    /interactive path invalid object identity.*node=node-generic.*layer=generic/);
  columns.name.pop();
  assert.throws(() => runtime.nativeInteractivePathEntry(leaf, table),
    /interactive path invalid name column length.*node=node-generic.*layer=generic/);
});

test("native path identity mirrors the aggregate row budget before DOM work", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((manifest) => {
    manifest.layers.find((layer) => layer.id === "dso").row_count =
      runtime.NATIVE_MAX_IDENTITY_ROWS + 1;
  }, null, {
    polygon_id: new Uint32Array([0, 0, 0, 0]), ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([30, 50, 50, 30]), y: new Float64Array([40, 40, 60, 60]),
    object_id: ["m:17", "m:17", "m:17", "m:17"],
  });
  await assert.rejects(async () => runtime.preflightNativeManifest(fixture.manifest),
    /native-display interactive path identity row budget.*node=node-8.*layer=dso.*clip=axes-clip/);
});

test("native path leaf budget counts repeated linked instances at exact boundaries", async () => {
  const runtime = await nativeRuntime();
  const budget = { leaves: 0, rows: 0 };
  const rows = runtime._countNativeInteractivePathBudget;
  for (let i = 0; i < runtime.NATIVE_MAX_INTERACTIVE_PATH_LEAVES; i += 1) {
    assert.equal(rows(budget, 1), null);
  }
  assert.deepEqual(budget, {
    leaves: runtime.NATIVE_MAX_INTERACTIVE_PATH_LEAVES,
    rows: runtime.NATIVE_MAX_INTERACTIVE_PATH_LEAVES,
  });
  assert.equal(rows(budget, 1), "interactive path leaf budget");

  const rowBudget = { leaves: 0, rows: 0 };
  assert.equal(rows(rowBudget, runtime.NATIVE_MAX_IDENTITY_ROWS), null);
  assert.deepEqual(rowBudget, { leaves: 1, rows: runtime.NATIVE_MAX_IDENTITY_ROWS });
  assert.equal(rows(rowBudget, 1), "interactive path identity row budget");
});

test("native preflight counts linked path node instances before building a plan", async () => {
  const runtime = await nativeRuntime();
  const limit = runtime.NATIVE_MAX_INTERACTIVE_PATH_LEAVES;
  assert.equal(limit, 65536);
  const fixture = await nativeManifestFixture(() => {}, null, {
    polygon_id: new Uint32Array([0, 0, 0, 0]), ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([30, 50, 50, 30]), y: new Float64Array([40, 40, 60, 60]),
    object_id: ["m:17", "m:17", "m:17", "m:17"],
  });
  const nodes = fixture.manifest.extensions.native_display.nodes;
  const pathIndex = nodes.findIndex((node) => node.id === "node-8");
  const path = nodes[pathIndex];
  assert.ok(pathIndex >= 0);
  const linkedInstances = Array.from({ length: limit }, (_, index) => ({
    ...path, id: `node-linked-${index}`,
  }));
  fixture.manifest.extensions.native_display.nodes = [
    ...nodes.slice(0, pathIndex + 1), ...linkedInstances, ...nodes.slice(pathIndex + 1),
  ];

  await assert.rejects(async () => runtime.preflightNativeManifest(fixture.manifest),
    /interactive path leaf budget.*node=node-linked-65535.*layer=dso.*clip=axes-clip/);
});

test("conditional path mode routes sparse markers through their real trace anchor", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((manifest) => {
    const stars = manifest.layers.find((layer) => layer.id === "stars");
    stars.interactive = true;
    stars.interaction = "hover-and-detail";
    stars.hover_fields = ["object_id", "magnitude"];
  }, {
    x: new Float64Array([40]), y: new Float64Array([50]),
    size: new Float32Array([4]), color_index: new Uint8Array([0]),
    opacity: new Float32Array([1]), object_id: ["hd-7"], magnitude: new Float64Array([1.46]),
  }, {
    polygon_id: new Uint32Array([0, 0, 0, 0]), ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([30, 50, 50, 30]), y: new Float64Array([40, 40, 60, 60]),
    object_id: ["m:17", "m:17", "m:17", "m:17"], name: Array(4).fill("Identity Test DSO"),
    type: Array(4).fill("dso"), magnitude: new Float64Array(4).fill(8.25),
    ra: new Float64Array(4).fill(45), dec: new Float64Array(4).fill(5), dso_type: Array(4).fill("G"),
  });
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const leaf = plan.leaves.find((item) => item.layer.id === "stars");
  const table = await runtime.collectLayerTable(source, leaf.layer);
  const trace = runtime.nativeMarkerTrace(leaf, table, fixture.manifest, true);
  assert.equal(trace.hoverinfo, "skip");
  assert.equal(trace.customdata, undefined);
  assert.equal(trace.text, undefined);
  assert.equal(leaf.gridEntry.trace, trace);
  assert.equal(leaf.gridEntry.paintOrder, leaf.order);
  const point = runtime._gridPickPoint(leaf.gridEntry, 0, 0, {}, {}, {
    data: [trace], _fullData: [trace],
  });
  assert.equal(point.customdata[0], "hd-7");
  assert.equal(point.data, trace);
  assert.equal(point.fullData, trace);
});

test("dashed basic markers at one row retain typed paint and source identity", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((m) => {
    m.extensions.native_display.nodes[5].attrs["stroke-dasharray"] = "13,7,3";
    const style = m.styles.find((item) => item.id === "style-stars");
    style.value.native_attrs = { ...style.value.native_attrs, "stroke-dasharray": "13,7,3" };
  }, {
    x: new Float64Array([40]), y: new Float64Array([50]),
    size: new Float32Array([40]), color_index: new Uint8Array([0]),
    opacity: new Float32Array([0.5]),
  });
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: fixture.inlineLayers,
  });
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const leaf = plan.leaves.find((item) => item.kind === "markers");
  const table = await runtime.collectLayerTable(source, leaf.layer);
  const spec = runtime.nativeLeafData(leaf, table, fixture.manifest);
  assert.equal(spec.kind, "markers-basic");
  assert.equal(spec.glyphs, undefined);
  assert.deepEqual(Array.from(spec.rows), [0]);
  assert.equal(spec.size[0], 40);
  assert.equal(spec.attrs["stroke-dasharray"], "13,7,3");
});

test("dashed basic marker decode keeps finite source rows at 1001 rows", async () => {
  const runtime = await nativeRuntime();
  const count = 1001;
  const columns = {
    x: Float64Array.from({ length: count }, (_, i) => i),
    y: new Float64Array(count).fill(50),
    size: new Float32Array(count).fill(4),
    color_index: new Uint8Array(count),
    opacity: new Float32Array(count).fill(1),
  };
  columns.x[0] = Number.NaN;
  columns.size[1] = 0;
  const fixture = await nativeManifestFixture((m) => {
    const attrs = m.extensions.native_display.nodes[5].attrs;
    attrs["stroke-dasharray"] = "0,7";
    const style = m.styles.find((item) => item.id === "style-stars");
    style.value.native_attrs = { ...style.value.native_attrs, "stroke-dasharray": "0,7" };
  }, columns);
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: fixture.inlineLayers,
  });
  const leaf = runtime.preflightNativeManifest(fixture.manifest).leaves
    .find((item) => item.kind === "markers");
  const table = await runtime.collectLayerTable(source, leaf.layer);
  const spec = runtime.nativeLeafData(leaf, table, fixture.manifest);
  assert.equal(spec.kind, "markers-basic");
  assert.ok(spec.rows instanceof Uint32Array);
  assert.equal(spec.rows.length, count - 2);
  assert.equal(spec.rows[0], 2);
  assert.equal(spec.rows.at(-1), count - 1);
  assert.equal(spec.glyphs, undefined);
});

test("moderate translucent circles use exact primitives within a scene-wide row budget", async () => {
  const runtime = await nativeRuntime();
  const count = 5071;
  const fixture = await nativeManifestFixture((m) => {
    const attrs = m.extensions.native_display.nodes[5].attrs;
    Object.assign(attrs, {"stroke-opacity": 0.8, "fill-opacity": 0.8});
    m.styles.find(item => item.id === "style-stars").value.native_attrs = {...attrs};
  }, {
    x: new Float64Array(count).fill(40), y: new Float64Array(count).fill(50),
    size: new Float32Array(count).fill(Math.sqrt(2)), color_index: new Uint8Array(count),
    opacity: new Float32Array(count).fill(1),
  });
  const source = new runtime.InlineSceneSource({manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers});
  const leaf = runtime.preflightNativeManifest(fixture.manifest).leaves.find(item => item.kind === "markers");
  const table = await runtime.collectLayerTable(source, leaf.layer);
  const spec = runtime.nativeLeafData(leaf, table, fixture.manifest);
  assert.equal(spec.kind, "markers-basic");
  assert.equal(spec.rows.length, count);
  assert.equal(spec.size[0], Math.fround(Math.sqrt(2)));
  assert.equal(spec.fillOpacity, 0.8);
  assert.equal(spec.attrs["stroke-opacity"], 0.8);
  const largerScene = {...fixture.manifest, layers: [...fixture.manifest.layers, {kind:"scatter", row_count:count}]};
  assert.equal(runtime.nativeLeafData(leaf, table, largerScene).kind, "markers-dense");
  // API viewport responses can decode more rows than the manifest declares.
  // They must not bypass the aggregate budget for actual DOM primitives.
  const underdeclared = {...leaf, layer: {...leaf.layer, row_count: 1001}};
  assert.equal(runtime.nativeLeafData(underdeclared, table, fixture.manifest).kind, "markers-dense");
});

test("dashed basic primitive budget counts each row and its wrapper exactly", async () => {
  const runtime = await nativeRuntime();
  const boundary = runtime.NATIVE_MAX_DENSE_PATHS;
  for (const [count, admitted] of [
    [boundary - 2, true],  // primitive count plus wrapper is boundary - 1
    [boundary - 1, true],  // primitive count plus wrapper is boundary
    [boundary, false],     // primitive count plus wrapper is boundary + 1
  ]) {
    const columns = {
      x: new Float64Array(count).fill(40),
      y: new Float64Array(count).fill(50),
      size: new Float32Array(count).fill(1),
      color_index: new Uint8Array(count),
      opacity: new Float32Array(count).fill(1),
    };
    const fixture = await nativeManifestFixture((m) => {
      const attrs = m.extensions.native_display.nodes[5].attrs;
      attrs["stroke-dasharray"] = "2,1";
      const style = m.styles.find((item) => item.id === "style-stars");
      style.value.native_attrs = { ...style.value.native_attrs, "stroke-dasharray": "2,1" };
    }, columns);
    const source = new runtime.InlineSceneSource({
      manifest: fixture.manifest, manifestJson: fixture.manifestJson,
      layers: fixture.inlineLayers,
    });
    const leaf = runtime.preflightNativeManifest(fixture.manifest).leaves
      .find((item) => item.kind === "markers");
    const table = await runtime.collectLayerTable(source, leaf.layer);
    if (admitted) {
      assert.equal(runtime.nativeLeafData(leaf, table, fixture.manifest).kind, "markers-basic");
    } else {
      assert.throws(() => runtime.nativeLeafData(leaf, table, fixture.manifest), /native-display/);
    }
  }
});

test("dashed basic gradient budget counts two definitions and their stops", async () => {
  const runtime = await nativeRuntime();
  const boundary = runtime.NATIVE_MAX_DENSE_PATHS;
  const gradientOverhead = 1 + 2 * (1 + 2); // leaf + two defs, two stops each
  for (const [count, admitted] of [
    [boundary - gradientOverhead - 1, true],
    [boundary - gradientOverhead, true],
    [boundary - gradientOverhead + 1, false],
  ]) {
    const columns = {
      x: new Float64Array(count).fill(40),
      y: new Float64Array(count).fill(50),
      size: new Float32Array(count).fill(1),
      color_index: new Uint8Array(count),
      opacity: new Float32Array(count).fill(1),
    };
    const fixture = await nativeManifestFixture((m) => {
      const attrs = m.extensions.native_display.nodes[5].attrs;
      attrs["stroke-dasharray"] = "2,1";
      const style = m.styles.find((item) => item.id === "style-stars");
      style.value.native_attrs = { ...style.value.native_attrs, "stroke-dasharray": "2,1" };
      m.palettes.find((item) => item.id === "palette-stars").colors = ["url(#grad)"];
      m.extensions.native_display.definitions.grad = {
        kind: "linearGradient",
        geometry: { x1: 0, y1: 0, x2: 1, y2: 1,
          stops: [[0, "#ff0000", 1], [1, "#0000ff", 1]] },
      };
    }, columns);
    const source = new runtime.InlineSceneSource({
      manifest: fixture.manifest, manifestJson: fixture.manifestJson,
      layers: fixture.inlineLayers,
    });
    const leaf = runtime.preflightNativeManifest(fixture.manifest).leaves
      .find((item) => item.kind === "markers");
    const table = await runtime.collectLayerTable(source, leaf.layer);
    if (admitted) {
      assert.equal(runtime.nativeLeafData(leaf, table, fixture.manifest).kind, "markers-basic");
    } else {
      assert.throws(() => runtime.nativeLeafData(leaf, table, fixture.manifest), /native-display/);
    }
  }
});

test("native preflight accepts polygon clips but still rejects multiple clip ids", async () => {
  const runtime = await nativeRuntime();
  // A non-rectangular clip is native-faithful: the clipPath polygon tracks
  // the axes' projected silhouette (e.g. a Mollweide horizon) instead of the
  // axes bounding box.
  const triangle = await nativeManifestFixture((m) => {
    m.extensions.native_display.definitions["axes-clip"].geometry.points = [[0, 0], [60, 0], [30, 80], [0, 0]];
  });
  const plan = runtime.preflightNativeManifest(triangle.manifest);
  assert.equal(plan.clip.ref, "axes-clip");
  assert.ok(plan.clip.points.length >= 3);
  // An inset clip is equally faithful: clip geometry is data-bound, not the
  // axes box.
  const inset = await nativeManifestFixture((m) => {
    m.extensions.native_display.definitions["axes-clip"].geometry.points = [[10, 10], [60, 10], [60, 80], [10, 80], [10, 10]];
  });
  runtime.preflightNativeManifest(inset.manifest);
  // Two distinct clip ids would need two pick regions; refuse rather than
  // choose one.
  const multi = await nativeManifestFixture((m) => {
    const d = m.extensions.native_display;
    d.definitions["other-clip"] = {
      kind: "clip", geometry: { points: [[0, 0], [30, 0], [30, 40], [0, 40], [0, 0]] },
    };
    d.nodes[7].attrs["clip-path"] = "url(#other-clip)";
    m.layers.find((l) => l.id === "border").clip_id = "other-clip";
    m.clips.push({ id: "other-clip", kind: "polygon", points: [[0, 0], [30, 0], [30, 40], [0, 40], [0, 0]] });
  });
  await assert.rejects(async () => runtime.preflightNativeManifest(multi.manifest), /native-display.*clip/i);
});

test("native preflight rejects unsupported kinds, symbols, and transforms", async () => {
  const runtime = await nativeRuntime();
  const cases = [
    ["symbol", (d) => { d.nodes[5].geometry.symbol = "star"; }],
    ["marker-url-fill", (d) => {
      d.definitions.grad = { kind: "linearGradient", geometry: { x1: 0, y1: 0, x2: 1, y2: 1, stops: [[0, "#fff", 1], [1, "#000", 1]] } };
      d.nodes[5].attrs.fill = "url(#grad)";
    }],
    // A rotated square batch would paint unrotated glyphs: refuse.  (Pure
    // rotations are exact for text/ellipse/path/circle kinds - the parity
    // matrix covers those accept cases.)
    ["rotated", (d) => {
      d.nodes[5].geometry.symbol = "square";
      d.nodes[5].matrix = [0.8660254037844387, -0.49999999999999994, -0.49999999999999994, -0.8660254037844387, 20, 90];
    }],
    ["scaled", (d) => { d.nodes[5].matrix = [2, 0, 0, -2, 20, 90]; }],
    ["attr", (d) => { d.nodes[5].attrs.filter = "url(#x)"; }],
    ["transform-attr", (d) => { d.nodes[5].attrs.transform = "rotate(10)"; }],
    ["path", (d) => { d.nodes[5].kind = "path"; }],
    ["svg-opacity", (d) => { d.nodes[2].attrs.opacity = 0.5; }],
    ["marker-opacity-group", (d) => { d.nodes[3].attrs.opacity = 0.5; }],
  ];
  for (const [name, change] of cases) {
    const fixture = await nativeManifestFixture((m) => change(m.extensions.native_display));
    await assert.rejects(async () => runtime.preflightNativeManifest(fixture.manifest),
      /native-display/, name);
  }
});

// ---------------------------------------------------------------------------
// P2b3b multi-kind scene: polygon clip, dashed polyline, text, circle glyph
// leaf, gradient fill, group opacity, and paper-plane text/outline leaves.
// Coordinates are figure-space px with y growing up (the compiler's flip).
// ---------------------------------------------------------------------------

const HEX_CLIP = [[0, 0], [60, 0], [60, 40], [30, 80], [0, 40], [0, 0]];

const FULL_LAYER_ATTRS = Object.freeze({
  grid: { fill: "none", stroke: "#dddddd", "stroke-width": 1, "stroke-dasharray": "2.048,6.144", "stroke-linecap": "round" },
  labels: { fill: "#222222", stroke: "none", "stroke-width": 0, "font-size": 8, "font-family": "Inter", "text-anchor": "middle" },
  halos: { fill: "#00ff00", "fill-opacity": 0.4, stroke: "#0000ff", "stroke-width": 1 },
  region: { fill: "url(#grad)", stroke: "#000000", "stroke-width": 1 },
  title: { fill: "#000000", stroke: "none", "stroke-width": 0, "font-size": 10, "font-family": "Inter", "text-anchor": "middle" },
});

function fullNodes() {
  return [
    { id: "node-0", parent: null, source_id: "figure", kind: "svg",
      matrix: [1, 0, 0, -1, 0, 100], attrs: {}, geometry: { width: 100, height: 100 }, layer: null },
    { id: "node-1", parent: "node-0", source_id: null, kind: "rect",
      matrix: [1, 0, 0, -1, 0, 100], attrs: { ...NATIVE_LAYER_ATTRS.paper },
      geometry: { x: 0, y: 0, width: 100, height: 100 }, layer: "paper" },
    { id: "node-2", parent: "node-0", source_id: "axes", kind: "svg",
      matrix: [1, 0, 0, -1, 20, 90], attrs: {}, geometry: { width: 60, height: 80 }, layer: null },
    { id: "node-3", parent: "node-2", source_id: "axes", kind: "group",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { "clip-path": "url(#axes-clip)" }, geometry: {}, layer: null },
    { id: "node-4", parent: "node-3", source_id: "axes-background", kind: "polygon",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...NATIVE_LAYER_ATTRS.axes },
      geometry: { points: [[0, 0], [60, 0], [60, 80], [0, 80], [0, 0]] }, layer: "axes-bg" },
    { id: "node-5", parent: "node-3", source_id: "markers", kind: "markers",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...NATIVE_LAYER_ATTRS.stars },
      geometry: { symbol: "circle", precision: 4 }, layer: "stars" },
    { id: "node-6", parent: "node-3", source_id: "grid", kind: "polyline",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...FULL_LAYER_ATTRS.grid },
      geometry: { points: [[0, 0], [60, 80]] }, layer: "grid" },
    { id: "node-7", parent: "node-3", source_id: "labels", kind: "group",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { opacity: 0.6 }, geometry: {}, layer: null },
    { id: "node-8", parent: "node-7", source_id: null, kind: "text",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...FULL_LAYER_ATTRS.labels },
      geometry: { x: 30, y: 40, text: "hello" }, layer: "labels" },
    { id: "node-9", parent: "node-7", source_id: null, kind: "circle",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...FULL_LAYER_ATTRS.halos },
      geometry: { cx: 30, cy: 40, r: 6 }, layer: "halos" },
    { id: "node-10", parent: "node-3", source_id: "region", kind: "polygon",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...FULL_LAYER_ATTRS.region },
      geometry: { points: [[10, 10], [30, 10], [30, 30], [10, 30], [10, 10]] }, layer: "region" },
    { id: "node-11", parent: "node-0", source_id: null, kind: "group",
      matrix: [1, 0, 0, -1, 20, 90], attrs: {}, geometry: {}, layer: null },
    { id: "node-12", parent: "node-11", source_id: null, kind: "polyline",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...NATIVE_LAYER_ATTRS.border },
      geometry: { points: [[-1, -1], [-1, 81], [61, 81], [61, -1], [-1, -1]] }, layer: "border" },
    { id: "node-13", parent: "node-11", source_id: null, kind: "text",
      matrix: [1, 0, 0, -1, 20, 90], attrs: { ...FULL_LAYER_ATTRS.title },
      geometry: { x: 30, y: -6, text: "chart" }, layer: "title" },
  ];
}

function fullDefinitions() {
  return {
    "axes-clip": { kind: "clip", geometry: { points: HEX_CLIP } },
    grad: {
      kind: "linearGradient",
      geometry: { x1: 0, y1: 1, x2: 0, y2: 0, stops: [[0, "rgb(0,0,255)", 1], [1, "rgb(255,0,0)", 0.5]] },
    },
  };
}

async function nativeFullFixture(change = () => {}) {
  const [x0, y1] = [20, 90];   // node matrix maps local (lx,ly) -> (20+lx, 90-ly)
  const toFig = (points) => points.map(([x, y]) => [x0 + x, y1 - y]);
  const stars = await nativeLayer("stars", "scatter", {
    x: new Float64Array([40, 79]), y: new Float64Array([50, 50]),
    size: new Float32Array([4, 4]), color_index: new Uint8Array([0, 0]),
    opacity: new Float32Array([1, 1]),
  }, { clipId: "axes-clip" });
  const paper = await nativeLayer("paper", "polygon", {
    polygon_id: new Uint32Array([0, 0, 0, 0]), ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([0, 100, 100, 0]), y: new Float64Array([0, 0, 100, 100]),
  });
  const axesBg = await nativeLayer("axes-bg", "polygon", {
    polygon_id: new Uint32Array([0, 0, 0, 0]), ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([20, 80, 80, 20]), y: new Float64Array([10, 10, 90, 90]),
  }, { clipId: "axes-clip" });
  const grid = await nativeLayer("grid", "line", {
    path_id: new Uint32Array([0, 0]), vertex_index: new Uint32Array([0, 1]),
    x: new Float64Array([20, 80]), y: new Float64Array([10, 90]),
  }, { clipId: "axes-clip" });
  const labels = await nativeLayer("labels", "text", {
    x: new Float64Array([50]), y: new Float64Array([50]),
    text: ["hello"], rotation: new Float32Array([0]),
    x_offset: new Float32Array([0]), y_offset: new Float32Array([0]),
    style_id: new Uint16Array([0]),
  }, { clipId: "axes-clip" });
  const halos = await nativeLayer("halos", "scatter", {
    x: new Float64Array([50]), y: new Float64Array([50]),
    size: new Float32Array([12]), color_index: new Uint8Array([0]),
    opacity: new Float32Array([0.4]),
  }, { clipId: "axes-clip" });
  const region = await nativeLayer("region", "polygon", {
    polygon_id: new Uint32Array([0, 0, 0, 0]), ring_id: new Uint32Array([0, 0, 0, 0]),
    vertex_index: new Uint32Array([0, 1, 2, 3]),
    x: new Float64Array([30, 50, 50, 30]), y: new Float64Array([70, 70, 90, 90]),
  }, { clipId: "axes-clip" });
  const border = await nativeLayer("border", "line", {
    path_id: new Uint32Array([0, 0, 0, 0, 0]), vertex_index: new Uint32Array([0, 1, 2, 3, 4]),
    x: new Float64Array([19, 19, 81, 81, 19]), y: new Float64Array([9, 91, 91, 9, 9]),
  });
  const title = await nativeLayer("title", "text", {
    x: new Float64Array([50]), y: new Float64Array([96]),
    text: ["chart"], rotation: new Float32Array([0]),
    x_offset: new Float32Array([0]), y_offset: new Float32Array([0]),
    style_id: new Uint16Array([0]),
  });
  const layers = [paper, axesBg, stars, grid, labels, halos, region, border, title];
  const attrsFor = (id) => ({ ...NATIVE_LAYER_ATTRS, ...FULL_LAYER_ATTRS })[id] || {};
  const manifest = {
    schema_version: "1.0",
    scene_id: "native-full-test",
    content_hash: `sha256:${"0".repeat(64)}`,
    minimum_loader_version: "1.1",
    viewport: {
      reference_width: 100, reference_height: 100,
      data_bounds: { x_min: 20, x_max: 80, y_min: 10, y_max: 90 },
      paper_background: "#ffffff", axes_background: "#ffffff",
      source_axes_width: 60, target_axes_width: 60,
      show_legend: false, legend_labels: [], transparent: false, dpi: 100,
      margin: { l: 20, r: 20, t: 10, b: 10, autoexpand: false },
    },
    coordinate_spaces: {},
    // Figure-space clip polygon (compiler already flipped local coords).
    clips: [{ id: "axes-clip", kind: "polygon", points: toFig(HEX_CLIP) }],
    styles: layers.map((layer) => ({
      id: `style-${layer.entry.id}`,
      value: { source_units: "svg_pixels", native_attrs: attrsFor(layer.entry.id) },
    })),
    palettes: [
      { id: "palette-stars", colors: ["#ff0000"] },
      { id: "palette-halos", colors: ["#00ff00"] },
    ],
    layers: layers.map((layer) => layer.entry),
    capabilities: { viewport_query: false, lod: false, magnitude_filter: false, catalog_detail: false, max_batch_rows: 250000 },
    extensions: { native_display: { version: 1, nodes: fullNodes(), definitions: fullDefinitions() } },
  };
  manifest.styles.find((s) => s.id === "style-stars").value.palette_id = "palette-stars";
  manifest.styles.find((s) => s.id === "style-halos").value.palette_id = "palette-halos";
  await change(manifest);
  const manifestJson = await bindManifestHash(manifest);
  const inlineLayers = Object.fromEntries(layers.map((layer) => [layer.entry.id, layer.bytes]));
  return { manifest, manifestJson, inlineLayers };
}

test("native preflight accepts the multi-kind leaf scene in preorder", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeFullFixture();
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  // The polygon axes background is a normal leaf here: the hexagonal clip
  // does not cover the axes bounds rect, so it cannot fold into plot_bgcolor.
  assert.equal(plan.axesColor, "rgba(0,0,0,0)");
  assert.equal(plan.paperColor, "rgba(255,255,255,1)");
  const kinds = plan.leaves.map((leaf) => leaf.kind);
  assert.deepEqual(Array.from(kinds), [
    "polygon", "markers", "polyline", "text", "circle", "polygon", "polyline", "text",
  ]);
  const planes = plan.leaves.map((leaf) => leaf.plane);
  assert.deepEqual(Array.from(planes), [
    "data", "data", "data", "data", "data", "data", "paper", "paper",
  ]);
  assert.equal(plan.clip.ref, "axes-clip");
  assert.deepEqual(
    Array.from(plan.clip.points, (p) => Array.from(p)),
    [[20, 90], [80, 90], [80, 50], [50, 10], [20, 50], [20, 90]],
  );
  // The opacity group materializes as one DOM group wrapping its subtree.
  assert.equal(plan.groups.length, 1);
  assert.equal(plan.groups[0].opacity, 0.6);
  const grouped = plan.leaves.filter((leaf) => leaf.opacityGroup === plan.groups[0].id);
  assert.deepEqual(Array.from(grouped.map((leaf) => leaf.kind)), ["text", "circle"]);
  assert.equal(plan.gradients.length, 1);
  assert.equal(plan.gradients[0].id, "grad");
});

test("native preflight rejects interactive leaves and marker-in-opacity-group", async () => {
  const runtime = await nativeRuntime();
  const interactiveText = await nativeFullFixture((m) => {
    const layer = m.layers.find((l) => l.id === "labels");
    layer.interactive = true;
    layer.interaction = "hover";
    layer.hover_fields = ["object_id"];
  });
  await assert.rejects(async () => runtime.preflightNativeManifest(interactiveText.manifest),
    /native-display.*interaction/i);
  const markerGroup = await nativeFullFixture((m) => {
    m.extensions.native_display.nodes[3].attrs.opacity = 0.7;
  });
  await assert.rejects(async () => runtime.preflightNativeManifest(markerGroup.manifest),
    /native-display.*opacity/i);
});

test("native leaf spec decodes path, glyph, and text rows", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeFullFixture();
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const tableFor = async (id) => runtime.collectLayerTable(
    source, fixture.manifest.layers.find((l) => l.id === id));
  const leafFor = (id) => plan.leaves.find((l) => l.layer.id === id);

  const grid = runtime.nativeLeafData(
    leafFor("grid"), await tableFor("grid"), fixture.manifest);
  assert.equal(grid.paths.length, 1);
  assert.deepEqual(Array.from(grid.paths[0].points, (p) => Array.from(p)),
    [[20, 10], [80, 90]]);
  assert.equal(grid.attrs["stroke-dasharray"], "2.048,6.144");

  const label = runtime.nativeLeafData(
    leafFor("labels"), await tableFor("labels"), fixture.manifest);
  assert.equal(label.glyphs.length, 1);
  assert.equal(label.glyphs[0].tag, "text");
  assert.equal(label.glyphs[0].text, "hello");
  assert.equal(label.glyphs[0].x, 50);
  assert.equal(label.glyphs[0].y, 50);

  const halo = runtime.nativeLeafData(
    leafFor("halos"), await tableFor("halos"), fixture.manifest);
  assert.equal(halo.glyphs[0].tag, "circle");
  assert.equal(halo.glyphs[0].attrs.r, 6);

  const region = runtime.nativeLeafData(
    leafFor("region"), await tableFor("region"), fixture.manifest);
  assert.equal(region.paths.length, 1);
  assert.equal(region.attrs.fill, "url(#grad)");
});

test("native rotated text and ellipse leaves carry the recorded angle", async () => {
  const runtime = await nativeRuntime();
  // flip*R(30deg): a=cos, b=-sin, c=-sin, d=-cos - the angle native SVG's
  // rotate(30, x, y) folds into around the element's own anchor.
  const rotated = [0.8660254037844387, -0.49999999999999994, -0.49999999999999994, -0.8660254037844387, 20, 90];
  const fixture = await nativeFullFixture((m) => {
    const nodes = m.extensions.native_display.nodes;
    nodes.find((n) => n.kind === "text" && n.layer === "labels").matrix = rotated;
    // Turn the halo circle leaf into a rotated ellipse glyph leaf.
    const halo = nodes.find((n) => n.layer === "halos");
    halo.kind = "ellipse";
    halo.matrix = rotated;
    halo.geometry = { cx: 30, cy: 40, rx: 6, ry: 3 };
  });
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const textLeaf = plan.leaves.find((l) => l.layer.id === "labels");
  const haloLeaf = plan.leaves.find((l) => l.layer.id === "halos");
  assert.equal(Math.round(textLeaf.rotation * 100) / 100, 30);
  assert.equal(Math.round(haloLeaf.rotation * 100) / 100, 30);
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: fixture.inlineLayers,
  });
  const table = await runtime.collectLayerTable(
    source, fixture.manifest.layers.find((l) => l.id === "halos"));
  const spec = runtime.nativeLeafData(haloLeaf, table, fixture.manifest);
  assert.equal(spec.glyphs[0].tag, "ellipse");
  assert.equal(Math.round(spec.glyphs[0].rotation * 100) / 100, 30);
});

test("native clip geometry tracks a polygon clip under pan", async () => {
  const runtime = await nativeRuntime();
  const clipPoints = [[20, 90], [80, 90], [80, 50], [50, 10], [20, 50], [20, 90]];
  const xaxis = { _offset: 20, _length: 60, l2p: (v) => v - 20 };
  const yaxis = { _offset: 10, _length: 80, l2p: (v) => 90 - v };
  const geometry = runtime.nativeClipGeometry(clipPoints, xaxis, yaxis);
  assert.deepEqual(
    Array.from(geometry.points, (p) => Array.from(p)),
    [[0, 0], [60, 0], [60, 40], [30, 80], [0, 40], [0, 0]],
  );
  assert.deepEqual({ ...geometry.bbox }, { x: 0, y: 0, width: 60, height: 80 });
  xaxis.l2p = (v) => v - 16;
  const panned = runtime.nativeClipGeometry(clipPoints, xaxis, yaxis);
  assert.equal(panned.points[0][0], 4);
  assert.equal(panned.bbox.x, 4);
});

test("native hidden-point test uses exact polygon semantics", async () => {
  const runtime = await nativeRuntime();
  // Triangle clip in subplot px: (0,0)-(60,0)-(30,40), apex pointing down.
  const clip = { points: [[0, 0], [60, 0], [30, 40], [0, 0]], bbox: { x: 0, y: 0, width: 60, height: 40 } };
  assert.equal(runtime.nativePointHidden(30, 10, 2, clip), false);   // inside
  assert.equal(runtime.nativePointHidden(30, 60, 2, clip), true);    // below apex
  assert.equal(runtime.nativePointHidden(30, 41, 2, clip), false);   // disk reaches apex
  // Center just outside the left slanted edge (dist 1.6), disk paints inside.
  assert.equal(runtime.nativePointHidden(13, 20, 3, clip), false);
  // Beyond the bbox on the left: fully hidden regardless of the polygon test.
  assert.equal(runtime.nativePointHidden(-10, 20, 3, clip), true);
  // Square glyph straddling the slanted edge is still visible.
  assert.equal(runtime.nativePointHidden(13, 20, 3, clip, "square"), false);
  assert.equal(runtime.nativePointHidden(-10, 20, 3, clip, "square"), true);
});

test("native paper leaves bake to figure space and localize url() paints", async () => {
  const runtime = await nativeRuntime();
  assert.equal(runtime.nativeLocalizePaint("url(#grad)", "ns-1"), "url(#ns-1-grad)");
  assert.equal(runtime.nativeLocalizePaint("#ff0000", "ns-1"), "#ff0000");
  assert.equal(
    runtime.nativePathData([
      { points: [[0, 0], [10, 0], [10, 10]], closed: true },
      { points: [[2, 2], [8, 2]], closed: false },
    ]),
    "M0,0L10,0L10,10ZM2,2L8,2",
  );
});

test("native preflight accepts dense marker batches for the leaf plane", async () => {
  const runtime = await nativeRuntime();
  const dense = await nativeManifestFixture((m) => {
    m.layers.find((l) => l.id === "stars").row_count = runtime.NATIVE_HTML_MAX_MARKER_ROWS + 1;
  });
  const plan = runtime.preflightNativeManifest(dense.manifest);
  assert.equal(plan.leaves.find((l) => l.layer.id === "stars").kind, "markers");
});

test("native preflight rejects interleaved paint planes and bad layer wiring", async () => {
  const runtime = await nativeRuntime();
  // A second clipped batch painted after the unclipped border would need to sit
  // below the paper overlay plane: fail closed instead of reordering.
  const interleaved = await nativeManifestFixture(async (m) => {
    const extra = await nativeLayer("stars2", "scatter", {
      x: new Float64Array([40]), y: new Float64Array([50]),
      size: new Float32Array([4]), color_index: new Uint8Array([0]),
      opacity: new Float32Array([1]),
    }, { clipId: "axes-clip" });
    m.layers.push(extra.entry);
    m.styles.push({ id: "style-stars2", value: { source_units: "svg_pixels", native_attrs: NATIVE_LAYER_ATTRS.stars } });
    const d = m.extensions.native_display;
    d.nodes.push(
      { id: "node-8", parent: "node-0", source_id: "axes", kind: "svg",
        matrix: [1, 0, 0, -1, 20, 90], attrs: {}, geometry: { width: 60, height: 80 }, layer: null },
      { id: "node-9", parent: "node-8", source_id: "axes", kind: "group",
        matrix: [1, 0, 0, -1, 20, 90], attrs: { "clip-path": "url(#axes-clip)" }, geometry: {}, layer: null },
      { id: "node-10", parent: "node-9", source_id: "markers", kind: "markers",
        matrix: [1, 0, 0, -1, 20, 90], attrs: { ...NATIVE_LAYER_ATTRS.stars },
        geometry: { symbol: "circle", precision: 4 }, layer: "stars2" },
    );
  });
  await assert.rejects(async () => runtime.preflightNativeManifest(interleaved.manifest), /native-display/i);
});

// Cross-side preflight parity: the common case table lives in
// tests/test_interactive/test_native_html.py (test_preflight_parity_with_js_gate).
// The reversed-backgrounds case uses an axes background absent from the
// Python fixture; both gates still reject that ordering in product code.
test("native preflight parity matrix matches the Python gate", async () => {
  const runtime = await nativeRuntime();
  const starsAttrs = () => ({ ...NATIVE_LAYER_ATTRS.stars });
  const borderAttrs = () => ({ ...NATIVE_LAYER_ATTRS.border });
  const cases = [
    ["base", () => {}, true],
    ["palette-rgba(10,20,30,0.5)", (m) => {
      m.palettes[0].colors = ["rgba(10,20,30,0.5)"];
    }, true],
    // Alpha must pair with the rgba() name; mismatched spellings refuse.
    ["palette-rgba(10,20,30)", (m) => {
      m.palettes[0].colors = ["rgba(10,20,30)"];
    }, false],
    ["palette-rgb(10,20,30,0.5)", (m) => {
      m.palettes[0].colors = ["rgb(10,20,30,0.5)"];
    }, false],
    ["palette-#ff000080", (m) => {
      m.palettes[0].colors = ["#ff000080"];
    }, true],
    ["palette-hsl(10,50%,50%)", (m) => {
      m.palettes[0].colors = ["hsl(10,50%,50%)"];
    }, false],
    ["palette-cornflowerblue", (m) => {
      m.palettes[0].colors = ["cornflowerblue"];
    }, false],
    ["duplicate-background", (m) => {
      const nodes = m.extensions.native_display.nodes;
      const paper = nodes.find((n) => n.kind === "rect" && n.layer === "paper");
      nodes.splice(nodes.indexOf(paper) + 1, 0, {
        ...paper, id: `${paper.id}-dup`,
        attrs: { ...paper.attrs },
        geometry: { ...paper.geometry },
      });
    }, false],
    ["reversed-backgrounds", (m) => {
      const nodes = m.extensions.native_display.nodes;
      const paper = nodes.find((n) => n.layer === "paper");
      const bg = nodes.find((n) => n.layer === "axes-bg");
      const clipGroup = nodes.find((n) => n.id === bg.parent);
      const bgGroup = { ...clipGroup, id: "background-clip", parent: nodes[0].id };
      bg.parent = bgGroup.id;
      nodes.splice(nodes.indexOf(bg), 1);
      nodes.splice(nodes.indexOf(paper), 1);
      nodes.splice(1, 0, bgGroup, bg, paper);
      const paperLayer = m.layers.find((entry) => entry.id === "paper");
      m.layers.splice(m.layers.indexOf(paperLayer), 1);
      m.layers.splice(1, 0, paperLayer);
    }, false],
    ["unknown-clip-reference", (m) => {
      m.extensions.native_display.nodes[3].attrs["clip-path"] = "url(#missing-clip)";
    }, false],
    ["marker-url-fill", (m) => {
      const attrs = { ...starsAttrs(), fill: "url(#gradient-x)" };
      m.extensions.native_display.nodes[5].attrs = attrs;
      m.styles.find((s) => s.id === "style-stars").value.native_attrs = attrs;
    }, false],
    ["paper-hsl-stroke", (m) => {
      const attrs = { ...borderAttrs(), stroke: "hsl(10,50%,50%)" };
      m.extensions.native_display.nodes[7].attrs = attrs;
      m.styles.find((s) => s.id === "style-border").value.native_attrs = attrs;
    }, false],
    ["paper-round-cap", (m) => {
      const attrs = { ...borderAttrs(), "stroke-linecap": "round" };
      m.extensions.native_display.nodes[7].attrs = attrs;
      m.styles.find((s) => s.id === "style-border").value.native_attrs = attrs;
    }, true],
    ["marker-css4-stroke", (m) => {
      const attrs = { ...starsAttrs(), stroke: "cornflowerblue" };
      m.extensions.native_display.nodes[5].attrs = attrs;
      m.styles.find((s) => s.id === "style-stars").value.native_attrs = attrs;
    }, false],
    ["rotated-polyline", (m) => {
      m.extensions.native_display.nodes[7].matrix =
        [0.8660254037844387, -0.49999999999999994, -0.49999999999999994, -0.8660254037844387, 20, 90];
    }, true],
    ["rotated-markers-circle", (m) => {
      m.extensions.native_display.nodes[5].matrix =
        [0.8660254037844387, -0.49999999999999994, -0.49999999999999994, -0.8660254037844387, 20, 90];
    }, true],
    ["rotated-markers-square", (m) => {
      m.extensions.native_display.nodes[5].geometry.symbol = "square";
      m.extensions.native_display.nodes[5].matrix =
        [0.8660254037844387, -0.49999999999999994, -0.49999999999999994, -0.8660254037844387, 20, 90];
    }, false],
    ["rotated-svg", (m) => {
      m.extensions.native_display.nodes[2].matrix =
        [0.8660254037844387, -0.49999999999999994, -0.49999999999999994, -0.8660254037844387, 20, 90];
    }, false],
    ["second-clip-region", (m) => {
      const d = m.extensions.native_display;
      d.definitions["clip-b"] = {
        kind: "clip",
        geometry: { points: [[0, 0], [40, 0], [40, 50], [0, 50], [0, 0]] },
      };
      const stars = m.layers.find((l) => l.id === "stars");
      m.layers.push({
        ...stars, id: "stars-b", clip_id: "clip-b", style_id: "style-stars-b",
      });
      m.styles.push({
        id: "style-stars-b",
        value: {
          source_units: "svg_pixels",
          native_attrs: NATIVE_LAYER_ATTRS.stars,
          palette_id: "palette-stars",
        },
      });
      const marker = d.nodes.find((n) => n.kind === "markers");
      d.nodes.splice(d.nodes.indexOf(marker) + 1, 0, {
        ...marker, id: "node-5b", parent: "node-2", layer: "stars-b",
        attrs: { ...marker.attrs, "clip-path": "url(#clip-b)" },
      });
    }, false],
    ["nested-differing-clips", (m) => {
      const d = m.extensions.native_display;
      d.definitions["clip-b"] = {
        kind: "clip",
        geometry: { points: [[0, 0], [40, 0], [40, 50], [0, 50], [0, 0]] },
      };
      d.nodes[5].attrs["clip-path"] = "url(#clip-b)";
    }, false],
    ["inconsistent-clip-geometry", (m) => {
      const d = m.extensions.native_display;
      d.nodes[5].attrs["clip-path"] = "url(#axes-clip)";
      d.nodes[5].matrix = [1, 0, 0, -1, 21, 90];
    }, false],
    ["interleaved-paint-planes", (m) => {
      const d = m.extensions.native_display;
      const marker = d.nodes.find((n) => n.kind === "markers");
      d.nodes.push({ ...marker, id: "node-5-late" });
    }, false],
    ["isolated-svg-opacity", (m) => {
      m.extensions.native_display.nodes[2].attrs.opacity = 0.5;
    }, false],
    ["marker-stroke-join", (m) => {
      const attrs = { ...starsAttrs(), "stroke-linejoin": "round" };
      m.extensions.native_display.nodes[5].attrs = attrs;
      m.styles.find((s) => s.id === "style-stars").value.native_attrs = attrs;
    }, false],
    ["interactive-paper-markers", (m) => {
      m.extensions.native_display.nodes[5].parent = "node-2";
      const stars = m.layers.find((l) => l.id === "stars");
      stars.clip_id = null;
      stars.interaction = "hover";
    }, false],
    ["line-interaction-requires-trace", (m) => {
      m.layers.find((l) => l.id === "border").interaction = "hover";
    }, false],
    ["negative-stroke-width", (m) => {
      const attrs = { ...borderAttrs(), "stroke-width": -1 };
      m.extensions.native_display.nodes[7].attrs = attrs;
      m.styles.find((s) => s.id === "style-border").value.native_attrs = attrs;
    }, false],
    ["rescaled-viewport", (m) => {
      m.viewport.target_axes_width = 120;
    }, false],
    ["nested-svg-viewport", (m) => {
      m.extensions.native_display.nodes[2].matrix = [1, 0, 0, -1, 27, 90];
    }, false],
    ["unresolved-paint-ref", (m) => {
      const attrs = { ...borderAttrs(), fill: "url(#ghost)" };
      m.extensions.native_display.nodes[7].attrs = attrs;
      m.styles.find((s) => s.id === "style-border").value.native_attrs = attrs;
    }, false],
    ["layer-clip-mismatch", (m) => {
      m.layers.find((l) => l.id === "stars").clip_id = "bogus-clip";
    }, false],
  ];
  for (const [name, change, accepts] of cases) {
    const fixture = await nativeManifestFixture((m) => change(m));
    if (accepts) {
      try {
        runtime.preflightNativeManifest(fixture.manifest);
      } catch (error) {
        assert.fail(`${name} unexpectedly refused: ${error.message}`);
      }
    } else {
      assert.throws(() => runtime.preflightNativeManifest(fixture.manifest),
        name === "reversed-backgrounds" ? /paper background after axes background/
          : /native-display/, name);
    }
  }
});

test("native preflight rejects a leaf clip that is not the viewport clip", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((m) => {
    const d = m.extensions.native_display;
    d.definitions["other-clip"] = {
      kind: "clip",
      geometry: { points: [[0, 0], [30, 0], [30, 40], [0, 40], [0, 0]] },
    };
    d.nodes[5].attrs["clip-path"] = "url(#other-clip)";
    m.layers.find((l) => l.id === "stars").clip_id = "other-clip";
    m.clips.push({ id: "other-clip", kind: "polygon", points: [[20, 90], [50, 90], [50, 50], [20, 50], [20, 90]] });
  });
  await assert.rejects(async () => runtime.preflightNativeManifest(fixture.manifest), /native-display.*clip/i);
});

// ---------------------------------------------------------------------------
// Color parsing: only the wire-validated color space must parse.
// ---------------------------------------------------------------------------

test("native css colors resolve to rgb channels", async () => {
  const runtime = await nativeRuntime();
  // The runtime executes in a vm realm; spread results into this realm's
  // Array before structural comparison.
  const rgb = (value) => [...runtime.nativeCssColor(value)];
  assert.deepEqual(rgb("#ff0000"), [255, 0, 0]);
  assert.deepEqual(rgb("#f00"), [255, 0, 0]);
  assert.deepEqual(rgb("#ff000080"), [255, 0, 0]);
  assert.deepEqual(rgb("rgb(1,2,3)"), [1, 2, 3]);
  assert.deepEqual(rgb("rgba(1,2,3,0.5)"), [1, 2, 3]);
  assert.deepEqual(rgb("red"), [255, 0, 0]);
  assert.equal(runtime.nativeCssColor("none"), null);
  assert.equal(runtime.nativeCssColor("transparent"), null);
  assert.throws(() => runtime.nativeCssColor("url(#x)"));
});

// ---------------------------------------------------------------------------
// Trace construction: sizes are SVG pixels, zero rows are filtered before the
// trace exists, and source rows/customdata identity are preserved.
// ---------------------------------------------------------------------------

test("native marker trace drops zero rows and keeps source rows and identity", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((m) => {
    const layer = m.layers.find((l) => l.id === "stars");
    layer.interactive = true;
    layer.interaction = "hover";
    layer.hover_fields = ["object_id"];
  }, {
    x: new Float64Array([18.5, 40, 79, 90, 50]),
    y: new Float64Array([50, 50, 50, 50, 50]),
    size: new Float32Array([0, 4, 4, 4, 0.25]),
    color_index: new Uint8Array([0, 0, 0, 0, 0]),
    opacity: new Float32Array([1, 1, 0.5, 1, 1]),
    object_id: ["zero", "kept-a", "kept-b", "outside", "tiny"],
  });
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const table = await runtime.collectLayerTable(source, fixture.manifest.layers.find((l) => l.id === "stars"));
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const item = plan.leaves.find((leaf) => leaf.layer.id === "stars");
  const trace = runtime.nativeMarkerTrace(item, table, fixture.manifest);
  assert.equal(trace.type, "scatter");
  assert.equal(trace.mode, "markers");
  // cliponaxis stays off so the data-bound clip — not the axes box — decides
  // visibility; under pan the clip can extend past the axes into the margin.
  assert.equal(trace.cliponaxis, false);
  assert.deepEqual(Array.from(trace.x), [40, 79, 90, 50]);
  assert.deepEqual(Array.from(trace.marker.size), [4, 4, 4, 0.25]);
  assert.equal(trace.marker.sizemin, 0);
  assert.equal(trace.marker.sizemode, "diameter");
  assert.deepEqual(Array.from(trace.meta.starplot_source_rows), [1, 2, 3, 4]);
  assert.equal(trace.customdata[0][0], "kept-a");
  assert.equal(trace.customdata[3][0], "tiny");
  assert.equal(trace.hovertemplate, "%{text}<extra></extra>");
  assert.match(trace.text[0], /object_id: kept-a/);
});

test("native marker trace maps palette color and alpha into rgba channels", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((m) => {
    const attrs = {
      ...NATIVE_LAYER_ATTRS.stars, "fill-opacity": 0.5, stroke: "blue", "stroke-opacity": 0.7,
    };
    m.extensions.native_display.nodes[5].attrs = attrs;
    m.styles.find((s) => s.id === "style-stars").value.native_attrs = attrs;
  }, {
    x: new Float64Array([40, 41]), y: new Float64Array([50, 50]),
    size: new Float32Array([4, 4]), color_index: new Uint8Array([0, 0]),
    opacity: new Float32Array([0.8, 1]),
  });
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const table = await runtime.collectLayerTable(source, fixture.manifest.layers.find((l) => l.id === "stars"));
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const trace = runtime.nativeMarkerTrace(plan.leaves.find((l) => l.layer.id === "stars"), table, fixture.manifest);
  // A row's own opacity overrides the leaf fill-opacity; opacity 1 falls back to it.
  assert.equal(trace.marker.color[0], "rgba(255,0,0,0.8)");
  assert.equal(trace.marker.color[1], "rgba(255,0,0,0.5)");
  assert.equal(trace.marker.line.color, "rgba(0,0,255,0.7)");
  assert.equal(trace.marker.line.width, 1);
});

test("native paper outline decodes to an injected path leaf", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture();
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: fixture.inlineLayers,
  });
  const layer = fixture.manifest.layers.find((entry) => entry.id === "border");
  const table = await runtime.collectLayerTable(source, layer);
  const leaf = runtime.preflightNativeManifest(fixture.manifest).leaves
    .find((entry) => entry.layer.id === "border");
  assert.equal(leaf.kind, "polyline");
  assert.equal(leaf.plane, "paper");
  const spec = runtime.nativeLeafData(leaf, table, fixture.manifest);
  // Closed wire path stays verbatim: one open subpath over the recorded
  // vertices; the injected <path> keeps the native stroke attrs unchanged.
  assert.equal(spec.paths.length, 1);
  assert.deepEqual(
    Array.from(spec.paths[0].points, (p) => Array.from(p)),
    [[19, 9], [19, 91], [81, 91], [81, 9], [19, 9]],
  );
  assert.equal(spec.paths[0].closed, false);
  assert.equal(spec.attrs["stroke-linecap"], "square");
  assert.equal(spec.attrs.stroke, "#000000");
});

test("native marker decode rejects bad sizes and palette overflow", async () => {
  const runtime = await nativeRuntime();
  for (const [name, columns] of [
    ["size", {
      x: new Float64Array([40]), y: new Float64Array([50]),
      size: new Float32Array([-1]), color_index: new Uint8Array([0]), opacity: new Float32Array([1]),
    }],
    ["palette", {
      x: new Float64Array([40]), y: new Float64Array([50]),
      size: new Float32Array([4]), color_index: new Uint8Array([9]), opacity: new Float32Array([1]),
    }],
  ]) {
    const fixture = await nativeManifestFixture(() => {}, columns);
    const source = new runtime.InlineSceneSource({
      manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
    });
    const table = await runtime.collectLayerTable(source, fixture.manifest.layers.find((l) => l.id === "stars"));
    const plan = runtime.preflightNativeManifest(fixture.manifest);
    const item = plan.leaves.find((l) => l.layer.id === "stars");
    await assert.rejects(async () => runtime.nativeMarkerTrace(item, table, fixture.manifest), /native-display/, name);
  }
});

test("dense marker batches keep per-row columns and emit a pick trace", async () => {
  const runtime = await nativeRuntime();
  const rows = runtime.NATIVE_HTML_MAX_MARKER_ROWS + 1;
  const columns = {
    x: Float64Array.from({ length: rows }, (_, i) => 20 + (i % 60)),
    y: Float64Array.from({ length: rows }, (_, i) => 15 + (i % 70)),
    size: Float32Array.from({ length: rows }, (_, i) => (i % 2 ? 4 : 8)),
    color_index: Uint8Array.from({ length: rows }, (_, i) => (i % 3 === 0 ? 1 : 0)),
    opacity: Float32Array.from({ length: rows }, (_, i) => (i % 4 < 2 ? 1 : 0.5)),
  };
  const fixture = await nativeManifestFixture((m) => {
    // Interactive so the pick trace is emitted; two palette colors.
    const stars = m.layers.find((l) => l.id === "stars");
    stars.interactive = true;
    stars.interaction = "hover";
    stars.hover_fields = [];
    m.palettes[0].colors = ["#ff0000", "#00ff00"];
  }, columns);
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const layer = fixture.manifest.layers.find((l) => l.id === "stars");
  const table = await runtime.collectLayerTable(source, layer);
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const leaf = plan.leaves.find((l) => l.layer.id === "stars");
  const spec = runtime.nativeLeafData(leaf, table, fixture.manifest);
  assert.equal(spec.kind, "markers-dense");
  assert.equal(spec.rows.length, rows);
  assert.ok(spec.rows.every((row, index) => row === index));
  const pick = runtime.nativeDensePickTrace(leaf, table, fixture.manifest);
  assert.equal(pick.type, "scattergl");
  assert.equal(pick.x.length, rows);
  assert.equal(pick.marker.opacity, 0);
  assert.deepEqual(
    Array.from(pick.meta.starplot_source_rows),
    Array.from({ length: rows }, (_, i) => i),
  );
});

test("dense marker paint plan preserves source order through conflict-free chunks", async () => {
  const runtime = await nativeRuntime();
  // Two colors x two opacities on a non-overlapping lattice merge into one
  // chunk per (color,opacity) key: four path elements paint all rows.
  const rows = 400;
  const spec = {
    rows: Array.from({ length: rows }, (_, i) => i),
    x: Float64Array.from({ length: rows }, (_, i) => (i % 20) * 40),
    y: Float64Array.from({ length: rows }, (_, i) => Math.floor(i / 20) * 40),
    size: Float32Array.from({ length: rows }, (_, i) => (i % 2 ? 4 : 8)),
    colorIndex: Uint8Array.from({ length: rows }, (_, i) => (i % 3 === 0 ? 1 : 0)),
    opacity: Float32Array.from({ length: rows }, (_, i) => (i % 4 < 2 ? 1 : 1)),
    palette: ["#ff0000", "#00ff00"],
    attrs: { fill: "#000" },
    fillOpacity: 1,
    symbol: "circle",
  };
  const chunks = runtime._denseMarkerPlan(spec, 1, 1, () => {
    throw new Error("unexpected failure");
  });
  assert.equal(chunks.length, 2);
  // First-seen order: row 0 opens the colour-1 chunk (i%3==0), row 1 the
  // colour-0 chunk; every later row merges into its key's open chunk.
  assert.equal(chunks[0].colorIndex, 1);
  assert.equal(chunks[1].colorIndex, 0);
  // The runtime executes in its own realm; spread so the assertion compares
  // same-realm arrays.
  assert.deepEqual([...chunks.map((c) => c.rows.length)], [134, 266]);
  // Same-centre rows all overlap: chunk order must be non-decreasing in
  // source-row order so every later row paints on top of earlier ones.
  const colliding = {
    ...spec,
    x: new Float64Array(rows).fill(40), y: new Float64Array(rows).fill(50),
  };
  const collidingChunks = runtime._denseMarkerPlan(colliding, 1, 1, () => {
    throw new Error("unexpected failure");
  });
  const rowOrder = new Array(rows);
  collidingChunks.forEach((chunk) => {
    for (const row of chunk.rows) rowOrder[row] = chunk.pos;
  });
  for (let i = 1; i < rows; i += 1) {
    assert.ok(
      rowOrder[i] >= rowOrder[i - 1],
      `row ${i} paints before row ${i - 1} despite overlapping it`,
    );
  }
  // Interleaved colours cannot all merge, so hostile input still splits.
  assert.ok(collidingChunks.length > rows / 2);
  // The plan fails closed past the DOM budget: alternating colours over
  // the same point force a fresh chunk per row.
  const huge = {
    ...colliding,
    rows: Array.from({ length: runtime.NATIVE_MAX_DENSE_PATHS + 1 }, (_, i) => i),
    x: new Float64Array(runtime.NATIVE_MAX_DENSE_PATHS + 1).fill(40),
    y: new Float64Array(runtime.NATIVE_MAX_DENSE_PATHS + 1).fill(50),
    size: new Float32Array(runtime.NATIVE_MAX_DENSE_PATHS + 1).fill(4),
    colorIndex: Uint8Array.from(
      { length: runtime.NATIVE_MAX_DENSE_PATHS + 1 }, (_, i) => i & 1),
    opacity: new Float32Array(runtime.NATIVE_MAX_DENSE_PATHS + 1).fill(1),
  };
  assert.throws(
    () => runtime._denseMarkerPlan(huge, 1, 1, (f) => { throw new Error(`native-display ${f}`); }),
    /native-display marker paint chunks/,
  );
});

// Frozen plans from 0fc1978. Planner row positions deliberately differ from
// sparse/permuted source indices; the first two disjoint circles share a cell
// and level, while later coincident rows mix flat, translucent and gradient keys.
function denseCellFixture(sparse = false, attrs = { stroke: "none" }) {
  const rows = [19, 3, 22, 1, 25, 7, 14, 9, 27, 5, 17, 11, 29, 0, 31, 13];
  const points = [
    [0, 0, 0, 1], [4, 4, 1, 1], [0, 0, 0, 1], [4, 4, 1, 1],
    [0, 0, 2, 0.5], [0, 0, 0, 1], [4, 4, 3, 1], [4, 4, 1, 1],
    [50, 0, 0, 1], [50, 0, 1, 1], [50, 0, 0, 1],
    [100, 100, 2, 0.5], [100, 100, 2, 0.5], [100, 100, 3, 1],
    [sparse ? 1e8 : 200, 0, 0, 1], [200, 0, 0, 0],
  ];
  const spec = {
    rows, x: new Float64Array(32), y: new Float64Array(32),
    size: new Float32Array(32).fill(4), colorIndex: new Uint8Array(32),
    opacity: new Float32Array(32),
    palette: ["red", "blue", "rgba(0,255,0,0.5)", "url(#gradient)"],
    attrs, fillOpacity: 1, symbol: "circle",
  };
  points.forEach(([x, y, color, alpha], r) => {
    const index = rows[r];
    spec.x[index] = x;
    spec.y[index] = y;
    spec.colorIndex[index] = color;
    spec.opacity[index] = alpha;
  });
  return spec;
}

const DENSE_CELL_FLAT_PLAN = [
  [2, 0.5, 1, [11], 2], [0, 1, 1, [19, 27], 5], [1, 1, 1, [3], 8],
  [2, 0.5, 2, [29], 3], [0, 1, 2, [22], 6], [1, 1, 2, [1, 5], 9],
  [2, 0.5, 3, [25], 0], [3, 1, 3, [14], 1], [3, 1, 3, [0], 4],
  [0, 1, Infinity, [7, 17, 31], 7], [1, 1, Infinity, [9], 10],
];

function densePlanValues(chunks) {
  return Array.from(chunks, (chunk) => [
    chunk.colorIndex, chunk.alpha, chunk.pos, Array.from(chunk.rows), chunk.seq,
  ]);
}

function compactLattice(count = 10_000) {
  return {
    rows: Array.from({ length: count }, (_, r) => r),
    x: Float64Array.from({ length: count }, (_, r) => (r % 100) * 40),
    y: Float64Array.from({ length: count }, (_, r) => Math.floor(r / 100) * 40),
    size: new Float32Array(count).fill(4), colorIndex: new Uint8Array(count),
    opacity: new Float32Array(count).fill(1), palette: ["red"],
    attrs: { stroke: "none" }, fillOpacity: 1, symbol: "circle",
  };
}

function observedDensePlan(runtime, spec, sx = 1, sy = 1) {
  const prototype = runtime._denseMarkerPlan.constructor("return Array.prototype")();
  const push = prototype.push;
  let pushes = 0;
  prototype.push = function (...values) {
    pushes += 1;
    return push.apply(this, values);
  };
  try {
    runtime._denseMarkerPlan.constructor("const a = []; a.push(7); return a")();
    assert.equal(pushes, 1, "positive control observes the actual runtime realm");
    pushes = 0;
    const chunks = runtime._denseMarkerPlan(spec, sx, sy, (field) => { throw new Error(field); });
    return { values: densePlanValues(chunks), pushes };
  } finally {
    prototype.push = push;
  }
}

test("compact dense grid eliminates membership pushes on a qualifying 100x100 lattice", async () => {
  const runtime = await nativeRuntime();
  const spec = compactLattice();
  const observed = observedDensePlan(runtime, spec);
  assert.deepEqual(observed.values, [[0, 1, Infinity, spec.rows, 0]]);
  // Every size-4 glyph crosses four size-5 cells: the baseline adds 40,000
  // membership pushes to 10,000 windows + 10,000 final rows + one chunk.
  assert.equal(observed.pushes, 20_001, "only window, final-row and chunk pushes remain");
});

test("compact dense grid qualification preserves count and occupancy fallbacks", async () => {
  const runtime = await nativeRuntime();
  for (const [count, pile, memberships] of [
    [9_999, 1, 39_996], [10_000, 64, 0], [10_000, 65, 40_000],
  ]) {
    const spec = compactLattice(count);
    for (let r = 0; r < pile; r += 1) { spec.x[r] = 0; spec.y[r] = 0; }
    const observed = observedDensePlan(runtime, spec);
    assert.deepEqual(observed.values, [[0, 1, Infinity, spec.rows, 0]]);
    assert.equal(observed.pushes, 2 * count + 1 + memberships, `${count} rows / occupancy ${pile}`);
  }
});

async function compactObservedRuntime(extras = {}) {
  const allocations = [];
  const runtime = await nativeRuntime({
    ...extras,
    Int32Array: new Proxy(Int32Array, {
      construct(target, args) {
        allocations.push(args[0]);
        return Reflect.construct(target, args);
      },
    }),
  });
  return { runtime, allocations };
}

test("compact dense grid reuses counts as cursors within the simultaneous array budget", async () => {
  const { runtime, allocations } = await compactObservedRuntime();
  const spec = compactLattice();
  assert.deepEqual(observedDensePlan(runtime, spec).values, [[0, 1, Infinity, spec.rows, 0]]);
  const cells = 794 * 794, memberships = 4 * spec.rows.length;
  // key ids, counts/cursors, offsets, members, maxima, levels: no count copy.
  assert.deepEqual(allocations, [10_000, cells, cells + 1, memberships, cells, 10_000]);
  assert.equal(4 * (3 * cells + 1 + memberships), 7_725_236);
  assert.ok(4 * (3 * cells + 1 + memberships) <= 64 * 1024 * 1024);
});

test("compact dense grid preserves invisible bounds and rejects unsafe and nonfinite inputs", async () => {
  for (const [name, change, qualifies] of [
    ["all invisible", (spec) => spec.opacity.fill(0), true],
    ["distant invisible bound", (spec) => { spec.opacity[0] = 0; spec.x[0] = 1e8; }, false],
    ["unsafe invisible bound", (spec) => { spec.opacity[0] = 0; spec.x[0] = 1e20; }, false],
    ["nonfinite coordinate", (spec) => { spec.x[0] = NaN; }, false],
    ["zero sizes", (spec) => {
      spec.size.fill(0);
      for (const axis of [spec.x, spec.y]) {
        for (let r = 0; r < axis.length; r += 1) axis[r] /= 20;
      }
    }, true],
    ["nonfinite invisible size", (spec) => { spec.opacity[0] = 0; spec.size[0] = NaN; }, false],
    ["unsafe source index", (spec) => {
      const index = 1e20;
      for (const column of ["x", "y", "size", "colorIndex", "opacity"]) {
        spec[column] = Array.from(spec[column]);
        spec[column][index] = spec[column][0];
      }
      spec.rows[0] = index;
    }, false],
  ]) {
    const { runtime, allocations } = await compactObservedRuntime();
    const spec = compactLattice();
    change(spec);
    const observed = observedDensePlan(runtime, spec);
    const expectedRows = spec.opacity[0] === 0 ? spec.rows.slice(1) : spec.rows;
    assert.deepEqual(observed.values, name === "all invisible" ? []
      : [[0, 1, Infinity, expectedRows, 0]], name);
    assert.equal(allocations.length === 6, qualifies, `${name}: actual CSR allocations`);
    if (name === "all invisible") {
      assert.equal(allocations[3], 0, "invisible rows do not occupy cells");
      assert.equal(observed.pushes, 0);
    }
  }
});

test("compact dense grid propagates allocation failure instead of silently falling back", async () => {
  const failure = new Error("observed compact allocation failure");
  const runtime = await nativeRuntime({ Int32Array: new Proxy(Int32Array, {
    construct(target, args) {
      if (args[0] === 794 * 794) throw failure;
      return Reflect.construct(target, args);
    },
  }) });
  assert.throws(() => runtime._denseMarkerPlan(compactLattice(), 1, 1, assert.fail),
    (error) => error === failure);
});

test("compact dense grid rejects memberships beyond 64 MiB before allocating CSR payloads", async () => {
  const count = 1_200_000, cells = 4_000_000;
  const spec = {
    rows: Array.from({ length: count }, (_, r) => r),
    x: Float64Array.from({ length: count }, (_, r) => (r % 1998) * 5),
    y: Float64Array.from({ length: count }, (_, r) => Math.floor(r / 1998) * 5),
    size: new Float32Array(count).fill(4), colorIndex: new Uint8Array(count),
    opacity: new Float32Array(count).fill(1), palette: ["red"],
    attrs: { stroke: "none" }, fillOpacity: 1, symbol: "circle",
  };
  // The invisible corner fixes C without contributing to M; every painted
  // row occupies four cells, each with <=4 members. Stop at the fallback's
  // hole-Array constructor so this guard test never materializes its buckets.
  spec.x[count - 1] = spec.y[count - 1] = 9990;
  spec.opacity[count - 1] = 0;
  const fallback = new Error("observed fallback grid allocation");
  const allocations = [];
  const runtime = await nativeRuntime({
    Array: new Proxy(Array, { construct(target, args) {
      if (args.length === 1 && args[0] === cells) throw fallback;
      return Reflect.construct(target, args);
    } }),
    Int32Array: new Proxy(Int32Array, { construct(target, args) {
      allocations.push(args[0]);
      return Reflect.construct(target, args);
    } }),
  });
  assert.ok(4 * (3 * cells + 1 + 4 * (count - 1)) > 64 * 1024 * 1024);
  assert.throws(() => runtime._denseMarkerPlan(spec, 1, 1, assert.fail),
    (error) => error === fallback);
  assert.deepEqual(allocations, [count, cells], "only key ids and eligibility counts exist at rejection");
});

// Independent all-pairs oracle for a small painted island. It has no grid,
// buckets, cursors or maximum shortcuts: levels test every predecessor, caps
// test every different-key deeper row for conservative shared-cell ranges.
function bruteDenseIsland(spec, sx, sy) {
  const stroked = spec.attrs.stroke !== "none" && Number(spec.attrs["stroke-width"] || 0) > 0;
  const visibleStroke = stroked && Number(spec.attrs["stroke-opacity"] ?? 1) > 0;
  const pad = (stroked ? Number(spec.attrs["stroke-width"]) / 2 : 0) + 0.5;
  const paintAlpha = (value) => value === "none" || value === "transparent" ? 0
    : value === "rgba(0,255,0,0.5)" ? 0.5
      : value === "#ff000080" ? 128 / 255 : value === "#f008" ? 8 / 15 : 1;
  const entries = spec.rows.map((index, r) => {
    const color = spec.colorIndex[index], paint = spec.palette[color];
    const alpha = spec.opacity[index] === 1 ? spec.fillOpacity : spec.opacity[index];
    const effective = alpha * paintAlpha(paint), gradient = paint.startsWith("url(");
    return { index, r, color, alpha, x: spec.x[index], y: spec.y[index],
      rx: (spec.size[index] / 2 + pad) / sx, ry: (spec.size[index] / 2 + pad) / sy,
      key: gradient ? `gradient-${r}` : `${color}/${spec.opacity[index]}`,
      gradient, flat: !gradient && !stroked && spec.attrs["fill-rule"] !== "evenodd" && effective >= 1,
      painted: effective > 0 || visibleStroke, level: 1, cap: Infinity };
  });
  const cell = 2 * Math.max(...entries.flatMap((entry) => [entry.rx, entry.ry])) || 1;
  const painted = entries.filter((entry) => entry.painted);
  for (const row of painted) {
    for (const before of painted) {
      if (before.r >= row.r) break;
      const dx = row.x - before.x, dy = row.y - before.y;
      const hit = spec.symbol === "square"
        ? Math.abs(dx) <= row.rx + before.rx && Math.abs(dy) <= row.ry + before.ry
        : (dx / (row.rx + before.rx)) ** 2 + (dy / (row.ry + before.ry)) ** 2 <= 1;
      if (hit) row.level = Math.max(row.level, before.level + 1);
    }
  }
  const sharesCell = (a, b) => ["x", "y"].every((axis) => {
    const radius = axis === "x" ? "rx" : "ry";
    return Math.floor((a[axis] - a[radius]) / cell) <= Math.floor((b[axis] + b[radius]) / cell)
      && Math.floor((b[axis] - b[radius]) / cell) <= Math.floor((a[axis] + a[radius]) / cell);
  });
  for (const row of painted.filter((entry) => entry.flat)) {
    for (const other of painted) {
      if (other.level > row.level && other.key !== row.key && sharesCell(row, other)) {
        row.cap = Math.min(row.cap, other.level);
      }
    }
  }
  const chunks = [], nonflat = new Map(), flat = new Map();
  const newChunk = (row, pos) => {
    const chunk = [row.color, row.alpha, pos, [], chunks.length];
    chunks.push(chunk);
    return chunk;
  };
  for (const row of painted) {
    if (row.flat) {
      if (!flat.has(row.key)) flat.set(row.key, []);
      flat.get(row.key).push(row);
    } else {
      const key = `${row.key}/${row.gradient ? row.r : row.level}`;
      if (!nonflat.has(key)) nonflat.set(key, newChunk(row, row.level));
      nonflat.get(key)[3].push(row.index);
    }
  }
  for (const windows of flat.values()) {
    windows.sort((a, b) => a.cap - b.cap);
    let covered = -Infinity, target;
    for (const row of windows) {
      if (row.level > covered) {
        covered = row.cap - 1;
        target = newChunk(row, covered);
      }
      target[3].push(row.index);
    }
  }
  return chunks.sort((a, b) => (a[2] - b[2]) || (a[4] - b[4]));
}

function compactIslandFixture() {
  const island = denseCellFixture();
  const spec = compactLattice();
  const filler = spec.rows.slice(16).map((r) => r + 16);
  spec.rows = [...island.rows, ...filler];
  for (const column of ["x", "y", "size", "colorIndex", "opacity"]) {
    const source = island[column];
    const target = new source.constructor(10_016);
    target.set(source);
    for (let r = 0; r < filler.length; r += 1) {
      target[filler[r]] = column === "x" ? 1000 + (r % 100) * 40
        : column === "y" ? 1000 + Math.floor(r / 100) * 40
          : column === "size" ? 4 : column === "opacity" ? 1 : 0;
    }
    spec[column] = target;
  }
  spec.palette = [...island.palette, "none", "#ff000080", "#f008"];
  return spec;
}

test("compact dense plans match an independent overlap and shared-cell cap oracle", async () => {
  for (const [name, change, sx, sy] of [
    ["frozen permuted island", () => {}, 1, 1],
    ["square contacts", (spec) => { spec.symbol = "square"; }, 1, 1],
    ["circle contacts", (spec) => { spec.x[3] = 5; spec.y[3] = 0; }, 1, 1],
    ["anisotropic", () => {}, 0.5, 2],
    ["mixed diameters", (spec) => { spec.size[19] = 8; spec.size[22] = 0; }, 1, 1],
    ["large invisible diameter", (spec) => { spec.size[13] = 30; }, 1, 1],
    ["fill opacity", (spec) => { spec.fillOpacity = 0.5; }, 1, 1],
    ["intrinsic alpha", (spec) => { spec.palette[0] = "#ff000080"; spec.palette[1] = "#f008"; }, 1, 1],
    ["evenodd", (spec) => { spec.attrs["fill-rule"] = "evenodd"; }, 1, 1],
    ["transparent fill visible stroke", (spec) => {
      spec.palette[0] = "none";
      spec.attrs = { stroke: "red", "stroke-width": 2, "stroke-opacity": 0.5 };
    }, 1, 1],
    ["nonflat and gradient successors", (spec) => { spec.colorIndex[22] = 3; spec.opacity[7] = 0.5; }, 1, 1],
    ["source-ordered cell must witness deeper maximum", (spec) => {
      for (const index of spec.rows.slice(0, 4)) { spec.x[index] = 0; spec.y[index] = 0; }
    }, 1, 1],
  ]) {
    const { runtime, allocations } = await compactObservedRuntime();
    const spec = compactIslandFixture();
    change(spec);
    // One isolated representative stands for disjoint equal-style filler.
    // It does not change island levels/caps; expand only its final chunk rows.
    const representative = spec.rows[16];
    const expected = bruteDenseIsland({ ...spec, rows: spec.rows.slice(0, 17) }, sx, sy);
    for (const chunk of expected) {
      chunk[3] = chunk[3].flatMap((index) => index === representative ? spec.rows.slice(16) : [index]);
    }
    if (name === "frozen permuted island") {
      const frozen = DENSE_CELL_FLAT_PLAN.map(([color, alpha, pos, rows, seq]) => [
        color, alpha, pos, rows.includes(31) ? [...rows, ...spec.rows.slice(16)] : rows, seq,
      ]);
      assert.deepEqual(expected, frozen, "brute force independently reproduces the frozen plan");
    }
    assert.deepEqual(observedDensePlan(runtime, spec, sx, sy).values, expected, name);
    assert.equal(allocations.length, 6, `${name}: production compact path must run`);
  }
});

test("compact dense gradients preserve the 65536/65537 path budget boundary", async () => {
  for (const count of [65_536, 65_537]) {
    const { runtime, allocations } = await compactObservedRuntime();
    assert.equal(runtime.NATIVE_DENSE_PATH_CHUNK, 16_384);
    assert.equal(runtime.NATIVE_MAX_DENSE_PATHS, 65_536);
    const spec = compactLattice(count);
    for (const axis of [spec.x, spec.y]) {
      for (let r = 0; r < count; r += 1) axis[r] /= 4;
    }
    spec.palette = ["url(#gradient)"];
    if (count === 65_536) {
      const chunks = runtime._denseMarkerPlan(spec, 1, 1, assert.fail);
      assert.deepEqual(densePlanValues(chunks), spec.rows.map((row) => [0, 1, 1, [row], row]));
    } else {
      assert.throws(() => runtime._denseMarkerPlan(spec, 1, 1, (field) => { throw new Error(field); }),
        /marker paint chunks/);
    }
    assert.equal(allocations.length, 6, "budget test runs the actual compact planner");
  }
});

test("compact dense leaf paths retain 16384-row slices and original row order", async () => {
  // Minimal SVG transport for the existing decoration entry point: path data
  // is generated by the unmodified production builder, not a test-only API.
  const element = (tag) => ({
    tag, attrs: {}, style: {}, children: [], isConnected: true,
    setAttribute(key, value) { this.attrs[key] = String(value); },
    removeAttribute(key) { delete this.attrs[key]; },
    appendChild(child) { this.children = this.children.filter((el) => el !== child); this.children.push(child); },
    prepend(child) { this.children.unshift(child); },
    replaceChildren(...children) { this.children = children; },
    addEventListener() {},
    querySelector(selector) { return this.children.find((child) => child.tag === selector) || null; },
    querySelectorAll() { return []; },
  });
  const document = { createElementNS: (_, tag) => element(tag) };
  const { runtime, allocations } = await compactObservedRuntime({ document });
  const root = element("svg"), scatter = element("g");
  const rootQuery = root.querySelector;
  root.querySelector = (selector) => selector.includes("scatterlayer") ? scatter : rootQuery.call(root, selector);
  const spec = compactLattice(16_385);
  spec.kind = "markers-dense";
  spec.precision = 4;
  const leaf = { kind: "markers", dense: true, plane: "data", spec,
    node: { id: "dense-slice" }, clip: null, localOpacity: null, opacityGroup: null, order: 0 };
  const plan = { leaves: [leaf], groups: [], gradients: [], clip: null, width: 100, height: 100 };
  const target = { ownerDocument: document, _starplotNativePlan: plan, _starplotNativeClipId: "slice",
    _fullLayout: { xaxis: affineAxis(), yaxis: affineAxis(), _size: { w: 100, h: 100 } },
    children: [], appendChild(child) { this.children.push(child); },
    getBoundingClientRect: () => ({ left: 0, top: 0 }),
    querySelector(selector) { return selector === "svg.main-svg" ? root
      : this.children.find((child) => child.attrs.class === "starplot-native-shield") || null; },
  };
  runtime._installNativeDecorations(target, plan, {});
  const item = target._starplotNativeState.leaves[0];
  assert.deepEqual(densePlanValues(item.plan), [[0, 1, Infinity, spec.rows, 0]]);
  const paths = item.el.children;
  assert.equal(paths.length, 2);
  assert.deepEqual(paths.map((path) => (path.attrs.d.match(/M/g) || []).length), [16_384, 1]);
  assert.match(paths[0].attrs.d, /^M-2,0/);
  const last = spec.rows.at(-1);
  assert.match(paths[1].attrs.d, new RegExp(`^M${spec.x[last] - 2},${spec.y[last]}`));
  assert.equal(allocations.length, 6, "slice builder receives the actual compact plan");
});

// Exercise the real SVG builder and navigation handler, with only DOM transport stubbed.
function affineAxis(slope = 1, intercept = 0, length = 100) {
  return { type: "linear", _m: slope, _b: intercept, _length: length,
    range: [-intercept / slope, (length - intercept) / slope],
    l2p: value => Math.round((intercept + slope * value) * 100) / 100,
    p2c: value => (value - intercept) / slope };
}

async function denseTailBuilder(spec, sparseOnly = false) {
  const element = (tag) => ({
    tag, attrs: {}, style: {}, children: [], isConnected: true,
    setAttribute(key, value) { this.attrs[key] = String(value); },
    removeAttribute(key) { delete this.attrs[key]; },
    appendChild(child) { this.children = this.children.filter((el) => el !== child); this.children.push(child); },
    prepend(child) { this.children.unshift(child); },
    replaceChildren(...children) { this.children = children; },
    addEventListener() {},
    querySelector(selector) { return this.children.find((child) => child.tag === selector) || null; },
    querySelectorAll() { return []; },
  });
  const document = { createElementNS: (_, tag) => element(tag) };
  const runtime = await nativeRuntime({ document });
  const root = element("svg"), scatter = element("g"), handlers = {};
  root.querySelector = (selector) => selector.includes("scatterlayer") ? scatter : null;
  const leaf = { kind: "markers", dense: true, plane: "data", spec,
    node: { id: "tail-bytes" }, clip: null, localOpacity: null, opacityGroup: null, order: 0 };
  const sparse = id => ({ kind: "markers", plane: "data", node: { id } });
  // Cover genuine sparse plans (no spec) on either side of affine leaves.
  const leaves = sparseOnly ? [sparse("only-sparse")]
    : [sparse("sparse-before"), leaf, sparse("sparse-after")];
  const plan = { leaves, groups: [], gradients: [], clip: null, width: 100, height: 100 };
  const target = { ownerDocument: document, _starplotNativePlan: plan, _starplotNativeClipId: "tail",
    _fullLayout: { xaxis: affineAxis(), yaxis: affineAxis(), _size: { w: 100, h: 100 } },
    children: [], appendChild(child) { this.children.push(child); },
    on(event, handler) { handlers[event] = handler; },
    getBoundingClientRect: () => ({ left: 0, top: 0 }),
    querySelector(selector) { return selector === "svg.main-svg" ? root
      : this.children.find((child) => child.attrs.class === "starplot-native-shield") || null; },
  };
  return { runtime, build() { runtime._installNativeDecorations(target, plan, {}); },
    item: () => target._starplotNativeState.leaves[0],
    setAxes(xaxis, yaxis) {
      target._fullLayout.xaxis = xaxis;
      target._fullLayout.yaxis = yaxis;
      handlers.plotly_afterplot();
    },
    zoom(sx, sy) {
      target._fullLayout.xaxis = affineAxis(sx);
      target._fullLayout.yaxis = affineAxis(sy);
      handlers.plotly_afterplot();
    } };
}

test("sparse-only native plans do not require affine private fields", async () => {
  const builder = await denseTailBuilder(undefined, true);
  builder.build();
  assert.doesNotThrow(() => builder.setAxes({ l2p: x => x }, { l2p: y => y }));
});

test("dense paint preserves fractional affine scale instead of differentiating rounded pixels", async () => {
  const spec = compactLattice(2);
  spec.kind = "markers-dense";
  spec.precision = 4;
  spec.x.set([377, 627]);
  spec.y.set([377, 377]);
  const builder = await denseTailBuilder(spec);
  builder.build();
  const xm = 875 / 683, xb = -115 * xm;
  const ym = -1000 / 710, yb = -822 * ym;
  builder.setAxes(affineAxis(xm, xb, 875), affineAxis(ym, yb, 1000));
  const matrix = builder.item().el.attrs.transform.match(/matrix\((.*)\)/)[1].split(",").map(Number);
  for (const x of spec.x) {
    assert.ok(Math.abs(matrix[0] * x + matrix[4] - (xm * x + xb)) < 1e-9,
      "large source x coordinates must not amplify rounded derivative error");
  }
  assert.ok(Math.abs(matrix[3] * 377 + matrix[5] - (ym * 377 + yb)) < 1e-9,
    "source y origin must retain its unrounded linear transform");
  assertDenseTailBytes(builder.item(), Math.abs(xm), Math.abs(ym));
});

test("native affine axes reject unsupported states before changing dense paint", async () => {
  const spec = compactLattice(2);
  spec.kind = "markers-dense"; spec.precision = 4;
  const builder = await denseTailBuilder(spec);
  builder.build();
  const before = builder.item().el.attrs.transform;
  for (const invalid of [
    { _m: undefined }, { _m: 0 }, { _m: NaN }, { _m: Infinity }, { _m: "1" },
    { _b: Infinity }, { _b: false }, { _length: 0 }, { _length: Infinity },
    { range: [1, 1] }, { range: [0, Infinity] }, { range: [0, "1"] },
    { type: "log" }, { type: undefined }, { rangebreaks: [{ enabled: false }] },
    { _rangebreaks: [{}] },
  ]) {
    assert.throws(() => builder.setAxes(affineAxis(), { ...affineAxis(), ...invalid }),
      /native.*affine|affine.*axis/i, JSON.stringify(invalid));
    assert.equal(builder.item().el.attrs.transform, before, "validate both axes before paint mutation");
  }
});

test("native dense exact scales preserve cache on pan and rebuild for one-axis shrink", async () => {
  const spec = compactLattice(3);
  spec.kind = "markers-dense"; spec.precision = 4;
  const builder = await denseTailBuilder(spec);
  builder.build();
  builder.setAxes(affineAxis(1.281112737920937, -147.32796486090777), affineAxis(-1.408450704225352, 1157.7464787053389));
  const item = builder.item(), plan = item.plan;
  const bytes = item.el.children.map(path => path.attrs.d);
  builder.setAxes(affineAxis(1.281112737920937, 12), affineAxis(-1.408450704225352, -19));
  assert.equal(item.plan, plan, "stable slopes pan without rebuilding plan");
  assert.deepEqual(item.el.children.map(path => path.attrs.d), bytes);
  builder.zoom(1.282, -1.409);
  assert.equal(item.plan, plan, "magnification fills existing plan");
  assertDenseTailBytes(item, 1.282, 1.409);
  assert.notDeepEqual(item.el.children.map(path => path.attrs.d), bytes, "same rounded slope must not give stale radii");
  builder.zoom(0.97, -1.5);
  assert.notEqual(item.plan, plan, "shrink in x rebuilds even when y increases");
  const next = item.plan;
  builder.zoom(-0.97, 1.5);
  assert.equal(item.plan, next, "reversed range preserves absolute extents");
  assertDenseTailBytes(item, 0.97, 1.5);
  assert.match(item.el.attrs.transform, /^matrix\(-0.97,0,0,1.5,/);
});

test("native dense finite scales refuse overflowing radii instead of writing invalid paths", async () => {
  const spec = compactLattice(2);
  spec.kind = "markers-dense"; spec.precision = 4;
  const builder = await denseTailBuilder(spec);
  builder.build();
  assert.throws(() => builder.setAxes(affineAxis(1e-308, 0, 1), affineAxis()), /native.*radius|radius.*finite/i);
  assert.ok(builder.item().el.children.every(path => !/Infinity|NaN/.test(path.attrs.d || "")));
});

// Independent oracle retains the pre-cache arithmetic/serialization verbatim.
function assertDenseTailBytes(item, sx, sy) {
  const spec = item.leaf.spec;
  const quantize = (value) => Math.round(value * 10 ** spec.precision) / 10 ** spec.precision;
  const ellipse = (cx, cy, rx, ry) => `M${cx - rx},${cy}a${rx},${ry} 0 1 0 ${2 * rx},0`
    + `a${rx},${ry} 0 1 0 ${-2 * rx},0Z`;
  const stroked = (spec.attrs.stroke || "none") !== "none" && Number(spec.attrs["stroke-width"] || 0) > 0;
  for (const chunk of item.plan) {
    for (let c = 0; c < chunk.els.length; c += 1) {
      const rows = Array.from(chunk.rows).slice(c * 16_384, (c + 1) * 16_384);
      const fill = [], stroke = [];
      for (const index of rows) {
        const diameter = spec.size[index], cx = spec.x[index], cy = spec.y[index];
        const rx = quantize(diameter / 2) / sx, ry = quantize(diameter / 2) / sy;
        if (chunk.outline) {
          const halfStroke = Number(spec.attrs["stroke-width"]) / 2;
          stroke.push(ellipse(cx, cy, quantize(diameter / 2 + halfStroke) / sx,
            quantize(diameter / 2 + halfStroke) / sy));
          if (diameter / 2 > halfStroke) {
            const innerRadius = quantize(diameter / 2 - halfStroke);
            if (innerRadius / sx > 0 && innerRadius / sy > 0)
              stroke.push(ellipse(cx, cy, innerRadius / sx, innerRadius / sy));
          }
        }
        if (chunk.omitFill) continue;
        if (spec.symbol === "square") fill.push(`M${cx - rx},${cy - ry}h${2 * rx}v${2 * ry}h${-2 * rx}Z`);
        else if (!stroked && diameter / 2 < 1.25) {
          const half = rx * (Math.sqrt(Math.PI) / 2), halfY = ry * (Math.sqrt(Math.PI) / 2);
          fill.push(`M${cx - half},${cy - halfY}h${2 * half}v${2 * halfY}` + `h${-2 * half}Z`);
        } else fill.push(ellipse(cx, cy, rx, ry));
      }
      if (chunk.els[c]) assert.equal(chunk.els[c].attrs.d, fill.join(""));
      if (chunk.outline) assert.equal(chunk.strokeEls[c].attrs.d, stroke.join(""));
    }
  }
}

test("dense rectangle tails reuse runtime cache across sizes and chunks without changing bytes", async () => {
  const spec = compactLattice(16_390);
  spec.kind = "markers-dense"; spec.precision = 4;
  spec.size = Float64Array.from(spec.rows, (r) => [0.1234567, 1.234567, 2.4999][r % 3]);
  spec.palette.push("blue");
  spec.colorIndex.fill(1, 16_385);
  spec.x = Float64Array.from(spec.rows, (r) => spec.x[r] - 100.125);
  spec.y = Float64Array.from(spec.rows, (r) => spec.y[r] - 77.375);
  const builder = await denseTailBuilder(spec);
  const MapClass = builder.runtime._denseMarkerPlan.constructor("return Map")();
  const prototype = MapClass.prototype, get = prototype.get;
  let hits = 0;
  prototype.get = function (key) {
    const value = get.call(this, key);
    if (typeof value === "string" && /^h.*v.*h.*Z$/.test(value)) hits += 1;
    return value;
  };
  try {
    new MapClass([[7, "h1v2h-1Z"]]).get(7);
    assert.equal(hits, 1, "positive control observes returned strings in runtime Map.get");
    for (const [sx, sy] of [[1, 1], [2.75, 5.125], [1e7, 3e7], [0.75, 1.125]]) {
      hits = 0;
      if (sx === 1) builder.build(); else builder.zoom(sx, sy);
      const item = builder.item();
      assertDenseTailBytes(item, sx, sy);
      assert.deepEqual(Array.from(item.plan, (chunk) => Array.from(chunk.rows)).flat(), spec.rows);
      assert.deepEqual(Array.from(item.plan, (chunk) => chunk.els.length), [2, 1]);
      assert.deepEqual(Array.from(item.plan, (chunk) => Array.from(chunk.els,
        (path) => (path.attrs.d.match(/M/g) || []).length)).flat(), [16_384, 1, 5]);
      assert.equal(hits, spec.rows.length - 3, "one cached rectangle tail hit per repeated diameter");
    }
  } finally { prototype.get = get; }
});

for (const [name, symbol, attrs, sizes] of [
  ["threshold arcs", "circle", { stroke: "none" }, [2.5, 3.75]],
  ["square", "square", { stroke: "none" }, [0.1234567, 1.234567]],
  ["independent stroke", "circle", { stroke: "black", "stroke-width": 0.1 }, [0.5, 2.5]],
  ["outline and omitFill", "circle", { stroke: "black", "stroke-width": 2 }, [0.5, 3]],
  ["outline with visible fill", "circle", { stroke: "black", "stroke-width": 2, "stroke-opacity": 0.5 }, [0.5, 3]],
]) {
  test(`dense tail bytes preserve ${name}`, async () => {
    const spec = compactLattice(6);
    spec.kind = "markers-dense"; spec.precision = 4; spec.symbol = symbol; spec.attrs = attrs;
    spec.size = Float64Array.from(spec.rows, (r) => sizes[r % sizes.length]);
    spec.x[0] = -0.125; spec.y[0] = -3.375;
    const builder = await denseTailBuilder(spec);
    builder.build(); assertDenseTailBytes(builder.item(), 1, 1);
    builder.zoom(3.25, 7.5); assertDenseTailBytes(builder.item(), 3.25, 7.5);
  });
}

for (const sparse of [false, true]) {
  test(`dense cell entries avoid copied payloads (${sparse ? "sparse Map" : "dense Array"})`, async () => {
    const runtime = await nativeRuntime();
    // Observe actual pushes in the runtime's realm, without replacing the
    // planner or modifying its source. Restore even if the planner fails.
    const prototype = runtime._denseMarkerPlan.constructor("return Array.prototype")();
    const push = prototype.push;
    const copied = { triples: 0, capTuples: 0 };
    let pushes = 0;
    prototype.push = function (...values) {
      pushes += 1;
      if (values.length === 3 && values.every((value) => typeof value === "number")) {
        copied.triples += 1;
      }
      if (values.length === 1 && Array.isArray(values[0])
          && values[0].length === 4 && values[0].every((value) => typeof value === "number")) {
        copied.capTuples += 1;
      }
      return push.apply(this, values);
    };
    let chunks;
    try {
      chunks = runtime._denseMarkerPlan(denseCellFixture(sparse), 1, 1, (field) => {
        throw new Error(field);
      });
    } finally {
      prototype.push = push;
    }
    assert.deepEqual(densePlanValues(chunks), DENSE_CELL_FLAT_PLAN);
    assert.ok(pushes > 0, "counter must observe the real planner");
    assert.deepEqual(copied, { triples: 0, capTuples: 0 });
  });
}

test("dense cell row lookup preserves evenodd and independent stroke plans", async () => {
  const runtime = await nativeRuntime();
  const cases = [
    [{ stroke: "none", "fill-rule": "evenodd" }, [
      [0, 1, 1, [19, 27, 31], 0], [1, 1, 1, [3], 1], [2, 0.5, 1, [11], 9],
      [0, 1, 2, [22], 2], [1, 1, 2, [1, 5], 3], [2, 0.5, 2, [29], 10],
      [2, 0.5, 3, [25], 4], [3, 1, 3, [14], 6], [0, 1, 3, [17], 8],
      [3, 1, 3, [0], 11], [0, 1, 4, [7], 5], [1, 1, 4, [9], 7],
    ]],
    [{ stroke: "red", "stroke-width": 1, "stroke-opacity": 0.5 }, [
      [0, 1, 1, [19, 27, 31], 0], [2, 0.5, 1, [11], 8], [1, 1, 2, [3, 5], 1],
      [2, 0.5, 2, [29], 9], [0, 0, 2, [13], 11], [0, 1, 3, [22, 17], 2],
      [3, 1, 3, [0], 10], [1, 1, 4, [1], 3], [2, 0.5, 5, [25], 4],
      [0, 1, 6, [7], 5], [3, 1, 7, [14], 6], [1, 1, 8, [9], 7],
    ]],
  ];
  for (const [attrs, expected] of cases) {
    const chunks = runtime._denseMarkerPlan(denseCellFixture(false, attrs), 1, 1, (field) => {
      throw new Error(field);
    });
    assert.deepEqual(densePlanValues(chunks), expected);
  }
});

for (const sparse of [false, true]) {
  test(`dense cap sweep avoids per-row style-map scans (${sparse ? "sparse Map" : "dense Array"})`, async () => {
    const runtime = await nativeRuntime();
    const rows = [19, 3, 22, 1, 25, 7, 14, 9, 27, 5, 17, 11, 29, 0, 31, 13];
    const spec = {
      rows: sparse ? [...rows, 30] : rows,
      x: new Float64Array(32), y: new Float64Array(32),
      size: new Float32Array(32).fill(4), colorIndex: new Uint8Array(32),
      opacity: new Float32Array(32),
      palette: rows.map((_, r) => `#${(r + 1).toString(16).padStart(6, "0")}`),
      attrs: { stroke: "none" }, fillOpacity: 1, symbol: "circle",
    };
    rows.forEach((index, r) => {
      spec.colorIndex[index] = r;
      spec.opacity[index] = 1;
    });
    // A finite invisible row changes the grid bounds, but never caps paint.
    if (sparse) spec.x[30] = 1e8;
    const MapClass = runtime._denseMarkerPlan.constructor("return Map")();
    const prototype = MapClass.prototype;
    const iterate = prototype[Symbol.iterator];
    let visits = 0;
    prototype[Symbol.iterator] = function () {
      const iterator = iterate.call(this);
      const next = iterator.next;
      iterator.next = function (...args) {
        const result = next.apply(this, args);
        if (!result.done) visits += 1;
        return result;
      };
      return iterator;
    };
    let chunks;
    try {
      assert.deepEqual(Array.from(new MapClass([[1, 2], [3, 4]]),
        (entry) => Array.from(entry)), [[1, 2], [3, 4]]);
      assert.equal(visits, 2, "positive control observes actual runtime Map entries");
      visits = 0;
      chunks = runtime._denseMarkerPlan(spec, 1, 1, (field) => { throw new Error(field); });
    } finally {
      prototype[Symbol.iterator] = iterate;
    }
    assert.deepEqual(densePlanValues(chunks), rows.map((index, r) => [
      r, 1, r < rows.length - 1 ? r + 1 : Infinity, [index], r,
    ]));
    assert.equal(visits, 0, "cap queries need only the two distinct-key minima");
  });
}

for (const [name, symbol, points, expectedReads] of [
  ["coincident circles", "circle", Array.from({ length: 16 }, () => [0, 0]), 47],
  ["coincident squares", "square", Array.from({ length: 16 }, () => [0, 0]), 47],
  ["equal-best bucket below a nonoverlapping deeper bucket", "circle",
    [[-1, -1], [-4, 4], [-4, 4], [0, 0]], 12],
]) {
  test(`dense overlap probe skips levels that cannot improve the maximum (${name})`, async () => {
    const runtime = await nativeRuntime();
    const count = points.length;
    const rows = Array.from({ length: count }, (_, index) => index);
    let reads = 0;
    const x = new Proxy(Float64Array.from(points, (point) => point[0]), {
      get(target, property) {
        if (typeof property === "string" && /^(0|[1-9][0-9]*)$/.test(property)) reads += 1;
        return Reflect.get(target, property, target);
      },
    });
    const chunks = runtime._denseMarkerPlan({
      rows, x, y: Float64Array.from(points, (point) => point[1]),
      size: new Float32Array(count).fill(4), colorIndex: new Uint8Array(count),
      opacity: new Float32Array(count).fill(1), palette: ["red"],
      attrs: { stroke: "none" }, fillOpacity: 1, symbol,
    }, 1, 1, (field) => { throw new Error(field); });
    assert.deepEqual(densePlanValues(chunks), [[0, 1, Infinity, rows, 0]]);
    assert.equal(reads, expectedReads, "actual coordinate reads, not a substituted planner");
  });
}

test("dense marker paint plan folds paint alpha and fill-rule into flat batching", async () => {
  const runtime = await nativeRuntime();
  const rows = 8;
  const coincident = (overrides) => ({
    rows: Array.from({ length: rows }, (_, i) => i),
    x: new Float64Array(rows).fill(40), y: new Float64Array(rows).fill(50),
    size: new Float32Array(rows).fill(4),
    colorIndex: new Uint8Array(rows),
    opacity: new Float32Array(rows).fill(1),
    palette: ["#ff0000"],
    attrs: { stroke: "none", "stroke-width": 0 },
    fillOpacity: 1,
    symbol: "circle",
    ...overrides,
  });
  const plan = (spec) => runtime._denseMarkerPlan(spec, 1, 1, () => {
    throw new Error("unexpected failure");
  });
  // Opaque nonzero rows union into a single chunk (control).
  assert.equal(plan(coincident()).length, 1);
  // A paint carrying its own alpha can never join an opaque union:
  // rgba(), long and short alpha-bearing hex all level-chunk per row.
  for (const paint of ["rgba(255,0,0,0.5)", "#ff000080", "#f008"]) {
    assert.equal(
      plan(coincident({ palette: [paint] })).length, rows, paint,
    );
  }
  // Fully transparent input paints nothing at all: zero chunks whether
  // the zero alpha arrives via paint, leaf fill-opacity or the opacity
  // column.
  assert.equal(plan(coincident({ palette: ["transparent"] })).length, 0);
  assert.equal(plan(coincident({ fillOpacity: 0 })).length, 0);
  assert.equal(
    plan(coincident({ opacity: new Float32Array(rows) })).length, 0,
  );
  // Inherited evenodd shares winding across a compound path's subpaths:
  // coincident opaque glyphs must level-chunk instead of cancelling.
  assert.equal(
    plan(coincident({ attrs: { stroke: "none", "fill-rule": "evenodd" } }))
      .length,
    rows,
  );
  // Disjoint rows under evenodd still merge (no shared subpath region).
  const spread = coincident({
    attrs: { stroke: "none", "fill-rule": "evenodd" },
    x: Float64Array.from({ length: rows }, (_, i) => i * 100),
  });
  assert.equal(plan(spread).length, 1);
});

test("dense stroke visibility is independent of fill alpha", async () => {
  const runtime = await nativeRuntime();
  for (const [stroke, width, strokeOpacity, expected] of [
    ["red", 2, 1, 4], ["rgba(255,0,0,0.5)", 2, 0.5, 4],
    ["#f008", 2, 1, 4], ["red", 2, 0, 0],
    ["transparent", 2, 1, 0], ["#ff000000", 2, 1, 0],
    ["none", 2, 1, 0], ["red", 0, 1, 0],
  ]) {
    const spec = {
      rows: [0, 1, 2, 3], x: new Float64Array(4), y: new Float64Array(4),
      size: new Float32Array(4).fill(18), colorIndex: new Uint8Array(4),
      opacity: new Float32Array(4), palette: ["none"], symbol: "circle",
      fillOpacity: 0, attrs: { stroke, "stroke-width": width,
        "stroke-opacity": strokeOpacity, opacity: 0.5 },
    };
    assert.equal(runtime._denseMarkerPlan(spec, 1, 1, (f) => {
      throw new Error(f);
    }).length, expected, `${stroke}/${width}/${strokeOpacity}`);
  }
});

test("dense filtered geometry parity includes varying sizes and nonfinite rows", async () => {
  const runtime = await nativeRuntime();
  for (const symbol of ["circle", "square"]) {
    const spec = {
      rows: [1, 2, 3, 4], // nativeLeafData removes rows 0 and 5 before planning.
      x: new Float64Array([NaN, 0, 10, 20, 20, 30]),
      y: new Float64Array([0, 0, 0, 0, 0, Infinity]),
      size: new Float32Array([99, 50, 4, 8, 8, 60]),
      colorIndex: new Uint8Array(6),
      opacity: new Float32Array([1, 0, 1, 0.5, 0.5, 1]),
      palette: ["red"], attrs: { stroke: "none" }, fillOpacity: 1, symbol,
    };
    const chunks = runtime._denseMarkerPlan(spec, 1, 1, (f) => { throw new Error(f); });
    assert.equal(chunks.length, 3, symbol);
    assert.deepEqual([...chunks.flatMap((chunk) => chunk.rows)].sort(), [2, 3, 4]);
  }
});

test("native marker trace quantizes circle radii and square positions like the Figure path", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture(() => {}, {
    x: new Float64Array([40.00004]), y: new Float64Array([50.00006]),
    size: new Float32Array([3.33333]), color_index: new Uint8Array([0]), opacity: new Float32Array([1]),
  });
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const table = await runtime.collectLayerTable(source, fixture.manifest.layers.find((l) => l.id === "stars"));
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const item = plan.leaves.find((l) => l.layer.id === "stars");
  const circle = runtime.nativeMarkerTrace(item, table, fixture.manifest);
  // size 3.33333 -> radius rounds to 4 decimals, diameter doubles it
  assert.equal(circle.marker.size[0], 2 * Math.round(3.33333 / 2 * 1e4) / 1e4);
  assert.equal(circle.x[0], 40.00004);  // circles keep their recorded center
  const squareFixture = await nativeManifestFixture((m) => {
    m.extensions.native_display.nodes[5].geometry.symbol = "square";
  }, {
    x: new Float64Array([40.00004]), y: new Float64Array([50.00006]),
    size: new Float32Array([4]), color_index: new Uint8Array([0]), opacity: new Float32Array([1]),
  });
  const squareSource = new runtime.InlineSceneSource({
    manifest: squareFixture.manifest, manifestJson: squareFixture.manifestJson, layers: squareFixture.inlineLayers,
  });
  const squareTable = await runtime.collectLayerTable(squareSource, squareFixture.manifest.layers.find((l) => l.id === "stars"));
  const squarePlan = runtime.preflightNativeManifest(squareFixture.manifest);
  const square = runtime.nativeMarkerTrace(
    squarePlan.leaves.find((l) => l.layer.id === "stars"), squareTable, squareFixture.manifest,
  );
  // Squares emulate the recorded SVG path: vertices quantized at 4 decimals.
  const expectedX = Math.round((40.00004 - 20 - 2) * 1e4) / 1e4 + 2 + 20;
  assert.equal(square.x[0], expectedX);
});

// ---------------------------------------------------------------------------
// Layout: native viewport maps to fixed domain axes plus a paper overlay pair.
// ---------------------------------------------------------------------------

test("native layout maps the axes box to domains and paper overlay axes", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture();
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const layout = runtime.nativeSceneLayout(fixture.manifest, plan);
  assert.deepEqual(Array.from(layout.xaxis.range), [20, 80]);
  assert.deepEqual(Array.from(layout.xaxis.domain), [0.2, 0.8]);
  // Layer coordinates are figure-space px with y growing up (the compiler's
  // root flip), so an ascending range places y_min at the axes bottom and
  // l2p() returns axes-local offsets measured down from the top edge.
  assert.deepEqual(Array.from(layout.yaxis.range), [10, 90]);
  assert.deepEqual(Array.from(layout.yaxis.domain), [0.1, 0.9]);
  assert.equal(layout.xaxis.visible, false);
  assert.equal(layout.xaxis.fixedrange, false);
  assert.deepEqual({ ...layout.margin }, { l: 0, r: 0, t: 0, b: 0, autoexpand: false });
  assert.equal(layout.paper_bgcolor, "rgba(255,255,255,1)");
  assert.equal(layout.plot_bgcolor, "rgba(0,0,0,0)");
  assert.equal(layout.showlegend, false);
  assert.equal(layout.dragmode, "pan");
  // Paper-plane leaves are injected SVG, not overlay axes traces.
  assert.equal(layout.xaxis2, undefined);
  assert.equal(layout.yaxis2, undefined);
});

test("native layout anchors fractional figure height to exact margins", async () => {
  const runtime = await nativeRuntime();
  // Figure height 100.6694 rounds up to 101 rendered px.  Bounds [10, 90] in
  // y-up figure space must land the axes box at top margin 10.6694 and
  // bottom 90.6694 of the rendered figure, not shifted by the +0.3306
  // remainder a raw bounds/height domain produces.
  const fixture = await nativeManifestFixture();
  const plan = {
    bounds: { x0: 20, y0: 10, x1: 80, y1: 90 },
    width: 100, height: 100.6694,
    paperColor: "rgba(255,255,255,1)", axesColor: "rgba(255,255,255,1)",
  };
  const layout = runtime.nativeSceneLayout(fixture.manifest, plan);
  assert.equal(layout.height, 101);
  const [d0, d1] = layout.yaxis.domain;
  // Plotly: box top = (1 - d1) * 101, bottom = (1 - d0) * 101.
  const top = (1 - d1) * 101;
  const bottom = (1 - d0) * 101;
  assert.ok(Math.abs(top - (100.6694 - 90)) < 1e-9, `top ${top}`);
  assert.ok(Math.abs(bottom - (100.6694 - 10)) < 1e-9, `bottom ${bottom}`);
  assert.ok(Math.abs(bottom - top - 80) < 1e-9);
});

// ---------------------------------------------------------------------------
// Clip/shield geometry: data clip maps to svg px; shields cover the rest.
// ---------------------------------------------------------------------------

test("native clip geometry and hidden-point tests use the polygon clip", async () => {
  const runtime = await nativeRuntime();
  // A fake axis pair: data x[20,80] over 60px at offset 20; ascending y[10,90]
  // at offset 10 (l2p measures px down from the subplot top, as Plotly does).
  const xaxis = { _offset: 20, _length: 60, l2p: (v) => (v - 20) / 80 * 80 };
  const yaxis = { _offset: 10, _length: 80, l2p: (v) => (90 - v) / 80 * 80 };
  // A rectangular clip polygon: same silhouette as the P2b3a bounds clip.
  const rect = [[20, 10], [80, 10], [80, 90], [20, 90], [20, 10]];
  const initial = runtime.nativeClipGeometry(rect, xaxis, yaxis);
  assert.deepEqual({ ...initial.bbox }, { x: 0, y: 0, width: 60, height: 80 });
  // Panned to x[16,76]: the clip's left edge moves 4px right and its right
  // edge extends 4px past the axes into the margin.  The clip is data-bound,
  // not axes-clamped.
  xaxis.l2p = (v) => (v - 16) / 60 * 60;
  const panned = runtime.nativeClipGeometry(rect, xaxis, yaxis);
  assert.deepEqual({ ...panned.bbox }, { x: 4, y: 0, width: 60, height: 80 });
});

test("native hidden-point computation covers all four edges and corners", async () => {
  const runtime = await nativeRuntime();
  const clip = {
    points: [[0, 0], [100, 0], [100, 100], [0, 100], [0, 0]],
    bbox: { x: 0, y: 0, width: 100, height: 100 },
  };
  // radius 2 point: fully hidden only when its whole extent leaves the rect.
  const cases = [
    [50, 50, 2, false],   // inside
    [-1, 50, 2, false],   // left edge: cap reaches x=1
    [-2, 50, 2, false],   // tangent: boundary contact still paints
    [-2.5, 50, 2, true],  // fully outside left
    [102, 50, 2, false],  // tangent right
    [103, 50, 2, true],
    [50, -3, 2, true],    // fully outside bottom (svg y-down)
    [50, 102, 2, false],
    [-3, -3, 2, true],    // corner
    [-1, -1, 2, false],   // corner partial
    [-1.8, -1.8, 2, true], // circle bbox touches both edges, disk does not
  ];
  for (const [x, y, r, hidden] of cases) {
    assert.equal(runtime.nativePointHidden(x, y, r, clip), hidden, `${x},${y}`);
  }
  assert.equal(runtime.nativePointHidden(-1.8, -1.8, 2, clip, "square"), false);
});

// ---------------------------------------------------------------------------
// Render orchestration: react receives the traces, and DOM installation is a
// post-react step that tolerates absent DOM in non-browser contexts.
// ---------------------------------------------------------------------------

test("renderScene dispatches native manifests to the native renderer", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture();
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const calls = [];
  const Plotly = {
    async react(target, traces, layout, config) {
      calls.push({ traces, layout, config });
      target._fullLayout = {};
      target._fullData = traces;
      target.calcdata = traces.map(() => []);
      return target;
    },
    async restyle() {},
    async relayout() {},
    Fx: { unhover() {} },
  };
  const target = {};
  await runtime.renderScene(target, source, { Plotly });
  assert.equal(calls.length, 1);
  const { traces, layout } = calls[0];
  // Only the clipped marker batch is a trace; the border is an injected leaf.
  assert.equal(traces.length, 1);
  assert.equal(traces[0].meta.starplot_layer_id, "stars");
  assert.equal(layout.dragmode, "pan");
  assert.equal(calls[0].config.scrollZoom, true);
  assert.equal(calls[0].config.doubleClick, "reset");
});

test("native renderScene completes only after decorations and two animation frames", async () => {
  const frames = [], order = [];
  const runtime = await nativeRuntime({
    requestAnimationFrame(callback) {
      order.push("frame-queued");
      frames.push(callback);
    },
  });
  const fixture = await nativeManifestFixture();
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const target = gridTarget(gridAxes());
  target.querySelector = () => { order.push("decorations"); return null; };
  let finishReact, markReactEntered;
  const reactEntered = new Promise((resolve) => { markReactEntered = resolve; });
  const Plotly = {
    react() {
      order.push("react");
      markReactEntered();
      return new Promise((resolve) => {
        finishReact = () => { order.push("react-complete"); resolve(target); };
      });
    },
    async restyle() {}, async relayout() {},
  };
  let settled = false;
  const rendering = runtime.renderScene(target, source, { Plotly }).then((result) => {
    settled = true;
    order.push("resolved");
    return result;
  });
  await reactEntered;
  assert.equal(settled, false);
  assert.equal(frames.length, 0, "paint waiting must not start before react completes");
  finishReact();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(settled, false, "native completion must remain pending before its first paint frame");
  assert.equal(typeof target._starplotNativeSync, "function", "real decoration installation precedes paint waiting");
  assert.deepEqual(order, ["react", "react-complete", "decorations", "frame-queued"]);
  assert.equal(frames.length, 1);
  order.push("frame-1");
  frames.shift()();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(settled, false, "native completion must remain pending through its first paint frame");
  assert.equal(frames.length, 1);
  order.push("frame-2");
  frames.shift()();
  assert.strictEqual(await rendering, target);
  assert.equal(settled, true);
  assert.equal(frames.length, 0);
  assert.deepEqual(order, [
    "react", "react-complete", "decorations", "frame-queued",
    "frame-1", "frame-queued", "frame-2", "resolved",
  ]);
});

test("native renderScene completes without requestAnimationFrame", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture();
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const order = [];
  const target = gridTarget(gridAxes());
  target.querySelector = () => { order.push("decorations"); return null; };
  const Plotly = {
    async react() { order.push("react"); return target; },
    async restyle() {}, async relayout() {},
  };
  assert.strictEqual(await runtime.renderScene(target, source, { Plotly }), target);
  assert.equal(typeof target._starplotNativeSync, "function");
  assert.deepEqual(order, ["react", "decorations"]);
});

for (const stage of ["react", "decorations"]) {
  test(`native renderScene preserves ${stage} rejection before paint waiting`, async () => {
    const frames = [];
    const runtime = await nativeRuntime({ requestAnimationFrame: (callback) => frames.push(callback) });
    const fixture = await nativeManifestFixture();
    const source = new runtime.InlineSceneSource({
      manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
    });
    const failure = new Error(`${stage} failed`);
    const target = gridTarget(gridAxes());
    let decorationCalls = 0;
    target.querySelector = () => { decorationCalls += 1; throw failure; };
    const Plotly = {
      async react() { if (stage === "react") throw failure; return target; },
      async restyle() {}, async relayout() {},
    };
    await assert.rejects(runtime.renderScene(target, source, { Plotly }), (error) => error === failure);
    assert.equal(decorationCalls, stage === "react" ? 0 : 1);
    assert.equal(frames.length, 0, "failed rendering must not wait for paint callbacks");
  });
}

test("renderScene refuses unsupported native scenes before Plotly.react", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((m) => {
    m.extensions.native_display.nodes[3].attrs.opacity = 0.5;
  });
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  const Plotly = { react() { throw new Error("must not render"); }, restyle() {}, relayout() {} };
  await assert.rejects(runtime.renderScene({}, source, { Plotly }), /native-display/);
});

test("loader without the adapter still refuses native manifests", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const fixture = await nativeManifestFixture();
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: fixture.inlineLayers,
  });
  await assert.rejects(source.loadManifest(), /native-display 1\.1 renderer.*not ready/i);
});

test("legacy Scene 1.0 still renders through the classic path", async () => {
  const runtime = await nativeRuntime();
  const { sceneFixture } = await import("./test-helpers.mjs");
  const fixture = await sceneFixture();
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: { stars: Buffer.from(fixture.bytes).toString("base64") },
  });
  const calls = [];
  const Plotly = {
    async react(target, traces, layout) { calls.push({ traces, layout }); return target; },
    async restyle() {}, async relayout() {},
  };
  await runtime.renderScene({}, source, { Plotly });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].traces[0].type, "scattergl");
});

// ---------------------------------------------------------------------------
// Bounded spatial pick: layers past the per-row hover cap keep identity,
// hover, and click through a data-space grid over the shared typed columns
// instead of Plotly's per-row pick arrays.
// ---------------------------------------------------------------------------

function gridAxes() {
  // The native fixture maps figure-space data coords to subplot px as
  // x - 20 / 90 - y.  scale/offset mutate in place exactly the way a Plotly
  // relayout changes l2p/p2c under zoom and pan.
  const xaxis = {
    _offset: 0, s: 1, b: -20,
    l2p(v) { return (v + this.b) * this.s; },
    p2c(v) { return v / this.s - this.b; },
  };
  const yaxis = {
    _offset: 0, s: 1, b: 90,
    l2p(v) { return (this.b - v) * this.s; },
    p2c(v) { return this.b - v / this.s; },
  };
  return { xaxis, yaxis };
}

function gridTarget(axes, trace) {
  const listeners = {};
  const listenerCapture = {};
  const listenerCounts = {};
  const handlers = {};
  const target = {
    ownerDocument: { createElement: () => ({ className: "", style: {}, textContent: "" }) },
    children: [],
    emitted: [],
    addEventListener(type, fn, capture = false) {
      listeners[type] = fn;
      listenerCapture[type] = Boolean(capture);
      listenerCounts[type] = (listenerCounts[type] || 0) + 1;
    },
    removeEventListener(type, fn) {
      if (listeners[type] !== fn) return;
      delete listeners[type];
      delete listenerCapture[type];
      listenerCounts[type] -= 1;
    },
    appendChild(child) { this.children.push(child); },
    on(name, fn) { (handlers[name] ||= []).push(fn); },
    emit(name, event) {
      this.emitted.push([name, event]);
      for (const fn of handlers[name] || []) fn(event);
    },
    getBoundingClientRect: () => ({ left: 0, top: 0 }),
    _fullLayout: { xaxis: axes.xaxis, yaxis: axes.yaxis },
    data: [trace],
    listeners, listenerCapture, listenerCounts, handlers,
  };
  return target;
}

function gridEntry(overrides = {}) {
  return {
    layerId: "stars", trace: { type: "scattergl" },
    x: new Float64Array([40, 60, 30]),
    y: new Float64Array([50, 70, 20]),
    size: new Float32Array([4, 6, 2]),
    rows: [10, 42, 77],
    names: ["name", "object_id"],
    fieldColumns: [
      { 10: "Sirius", 42: "Vega", 77: "Altair" },
      { 10: "hd-10", 42: "hd-42", 77: "hd-77" },
    ],
    symbol: "circle", lineWidth: 0,
    grid: null, maxRadiusPx: 0, curveNumber: null,
    ...overrides,
  };
}

test("dense pick trace past the hover cap delegates identity to the pick grid", async () => {
  const runtime = await nativeRuntime();
  const rows = 120001;   // ~103k pick rows survive the zero-size filter
  const columns = {
    x: Float64Array.from({ length: rows }, (_, i) => 21 + (i % 58)),
    y: Float64Array.from({ length: rows }, (_, i) => 11 + (i % 78)),
    // Every seventh row is invisible (size 0) and must leave the pick set.
    size: Float32Array.from({ length: rows }, (_, i) => (i % 7 === 0 ? 0 : 4)),
    color_index: new Uint8Array(rows),
    opacity: new Float32Array(rows).fill(1),
    object_id: Array.from({ length: rows }, (_, i) => `hd-${i}`),
    magnitude: Float64Array.from({ length: rows }, (_, i) => i % 10),
  };
  const fixture = await nativeManifestFixture((m) => {
    const stars = m.layers.find((l) => l.id === "stars");
    stars.interactive = true;
    stars.interaction = "hover";
    stars.hover_fields = ["object_id", "magnitude"];
  }, columns);
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: fixture.inlineLayers,
  });
  const table = await runtime.collectLayerTable(
    source, fixture.manifest.layers.find((l) => l.id === "stars"));
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const leaf = plan.leaves.find((l) => l.layer.id === "stars");
  const pick = runtime.nativeDensePickTrace(leaf, table, fixture.manifest);

  // Per-row pick payloads are never materialized past the cap; the transparent
  // trace still carries source-row identity for the grid.
  assert.equal(pick.type, "scattergl");
  assert.equal(pick.hoverinfo, "skip");
  assert.equal(pick.customdata, undefined);
  assert.equal(pick.text, undefined);
  const expected = [];
  for (let i = 0; i < rows; i += 1) if (columns.size[i] !== 0) expected.push(i);
  assert.equal(pick.meta.starplot_source_rows.length, expected.length);
  for (const i of [0, 5, 6, expected.length >> 1, expected.length - 1]) {
    assert.equal(pick.meta.starplot_source_rows[i], expected[i]);
  }

  const entry = leaf.gridEntry;
  assert.ok(entry, "expected a bounded pick-grid entry on the leaf");
  assert.equal(entry.x.length, expected.length);
  assert.equal(entry.rows.length, expected.length);
  assert.equal(entry.rows[3], expected[3]);
  assert.deepEqual(entry.names, ["object_id", "magnitude"]);
  // Field columns are the shared typed/vector arrays - identity resolves by
  // indexing them through starplot_source_rows, not by copying per row.
  assert.equal(entry.fieldColumns[0][entry.rows[3]], `hd-${expected[3]}`);
  assert.equal(entry.fieldColumns[1][entry.rows[3]], expected[3] % 10);
});

test("dense pick trace below the cap also delegates identity to the pick grid", async () => {
  const runtime = await nativeRuntime();
  const fixture = await nativeManifestFixture((m) => {
    const stars = m.layers.find((l) => l.id === "stars");
    stars.interactive = true;
    stars.interaction = "hover";
    stars.hover_fields = ["object_id"];
  }, {
    x: new Float64Array([40]), y: new Float64Array([50]),
    size: new Float32Array([4]), color_index: new Uint8Array([0]),
    opacity: new Float32Array([1]), object_id: ["hd-1"],
  });
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: fixture.inlineLayers,
  });
  const table = await runtime.collectLayerTable(
    source, fixture.manifest.layers.find((l) => l.id === "stars"));
  const plan = runtime.preflightNativeManifest(fixture.manifest);
  const leaf = plan.leaves.find((l) => l.layer.id === "stars");
  const pick = runtime.nativeDensePickTrace(leaf, table, fixture.manifest);
  // The anchor trace is pick-inert at every density: a transparent scattergl
  // surface can resolve clicks against a stale pick pass after zoom, so the
  // bounded data-space grid -- which reads live axis transforms -- owns
  // identity resolution at all sizes, not just past the hover cap.
  assert.equal(pick.hoverinfo, "skip");
  assert.equal(pick.visible, false);
  assert.equal(pick.customdata, undefined);
  assert.equal(pick.text, undefined);
  const entry = leaf.gridEntry;
  assert.ok(entry, "expected a bounded pick-grid entry on the leaf");
  assert.deepEqual(entry.names, ["object_id"]);
  assert.equal(entry.fieldColumns[0][entry.rows[0]], "hd-1");
});

test("grid pick resolves the nearest painted row through axis transforms", async () => {
  const runtime = await nativeRuntime();
  const { xaxis, yaxis } = gridAxes();
  const entry = gridEntry();
  const hitAt = (px, py) => runtime._gridPickHit([entry], xaxis, yaxis, null, px, py);

  // Row 0 paints at px (20, 40); its (size + stroke)/2 bound is 2px.
  assert.deepEqual({ entry: hitAt(20, 40).entry, index: hitAt(20, 40).index },
    { entry, index: 0 });
  assert.equal(hitAt(20, 44), null);                    // just outside the bound
  assert.equal(hitAt(41, 19).index, 1);                 // row 1 at px (40, 20)

  // The pending-index fallback, like the completed grid, uses data space:
  // a zoom (scale change) or pan (offset change) needs no rebuild.
  xaxis.s = 4; yaxis.s = 4;
  assert.equal(hitAt(80, 160).index, 0);                // same row, new px
  // Pan by 4 data units: ranges shift to x[24,84] y[14,94], and the row's
  // screen position moves to (64, 176) - the pick still resolves it.
  xaxis.b = -24; yaxis.b = 94;
  assert.equal(hitAt(64, 176).index, 0);                // same row after pan
  xaxis.b = -20; yaxis.b = 90; xaxis.s = 1; yaxis.s = 1;

  // Clip rejection happens before any candidate scan.
  const clip = [[0, 0], [60, 0], [60, 80], [0, 80]];
  assert.equal(hitAt(20, 40) !== null, true);
  const outside = runtime._gridPickHit([entry], xaxis, yaxis, clip, -5, 40);
  assert.equal(outside, null);

  // Square glyphs pick inside their half-extent box, circles inside radius.
  const squares = gridEntry({ symbol: "square" });
  assert.equal(runtime._gridPickHit([squares], xaxis, yaxis, null, 20, 42.9).index, 0);
  assert.equal(runtime._gridPickHit([squares], xaxis, yaxis, null, 22.9, 44), null);
});

test("native exact grid scales retain edge markers while legacy keeps its scale policy", async () => {
  const runtime = await nativeRuntime();
  const x = affineAxis(0.0049, 0.0049), y = affineAxis();
  const entry = gridEntry({ x: new Float64Array([0]), y: new Float64Array([0]),
    size: new Float32Array([4]), rows: [10] });
  const px = 2.99;
  assert.equal(runtime._gridPickHit([entry], x, y, null, px, 0), null,
    "legacy rounded 0.01 slope prunes this genuine radius-edge candidate");
  const hit = runtime._gridPickHit([entry], x, y, null, px, 0, undefined, undefined, [0.0049, 1]);
  assert.equal(hit?.index, 0, "native exact bounds must reach final original radius test");
  assert.equal(hit?.entry, entry);
  assert.equal(runtime._gridPickHit([entry], x, y, null, 3.01, 0, undefined, undefined, [0.0049, 1]), null,
    "exact final radius still rejects outside paint tolerance");
});

test("native exact path scales reach the SVG test at expanded stroke bounds", async () => {
  const style = { visibility: "visible", display: "inline", opacity: "1",
    fill: "none", fillOpacity: "1", stroke: "blue", strokeOpacity: "1" };
  const view = { getComputedStyle: () => style,
    DOMPoint: class { constructor(x, y) { this.x = x; this.y = y; } matrixTransform() { return this; } } };
  const runtime = await nativeRuntime();
  let exactTests = 0;
  const path = { nodeType: 1, isConnected: true, parentElement: null,
    ownerDocument: { defaultView: view },
    getScreenCTM: () => ({ inverse: () => ({}) }),
    isPointInStroke: () => { exactTests += 1; return true; } };
  const entry = { kind: "path", bounds: [0, 0, 0, 100], paintOrder: 0,
    strokeExtentPx: 3, pathElement: path };
  const entries = [entry]; entries.pathIndex = runtime.nativePathIndex(entries);
  const x = affineAxis(0.0049, 0.0049), y = affineAxis();
  assert.equal(runtime._gridPickHit(entries, x, y, null, 2.99, 50, 2.99, 50), null);
  assert.equal(exactTests, 0, "legacy overestimated slope prunes before exact SVG testing");
  const hit = runtime._gridPickHit(entries, x, y, null, 2.99, 50, 2.99, 50, [0.0049, 1]);
  assert.equal(hit?.entry, entry);
  assert.equal(exactTests, 1, "native broadphase reaches the unchanged exact SVG boundary");
});

test("native4 classic surface decodes anchored path leaves without changing sparse marker paint", async () => {
  const runtime=await nativeRuntime();
  const fixture=await nativeManifestFixture(m=>{
    m.minimum_loader_version="1.7";
    m.extensions.native_display.version=4;
    m.extensions.native_display.paint_surface="classic";
    m.extensions.native_display.nodes.find(n=>n.layer==="axes-bg").geometry.fixed_anchor=[50,50];
  });
  const source=new runtime.InlineSceneSource({manifest:fixture.manifest,manifestJson:fixture.manifestJson,layers:fixture.inlineLayers});
  const target={};
  await runtime.renderScene(target,source,{Plotly:{react(){},restyle(){},relayout(){}}});
  const plan=target._starplotNativePlan;
  assert.equal(plan.paintSurface,null,"classic v4 keeps the historical two-plane host");
  const fixed=plan.leaves.find(l=>l.layer.id==="axes-bg");
  assert.deepEqual(Array.from(fixed.fixedAnchor),[50,50]);
  assert.ok(fixed.spec.paths.length,"fixed anchored rectangle must not fold into paper background");
  const marker=plan.leaves.find(l=>l.layer.id==="stars");
  assert.equal(marker.traceIndex,0,"other classic markers retain native sparse Plotly paint");
});

test("fixed glyph BVH reaches its original pixel offsets at extreme zoom-out", async () => {
  const runtime=await nativeRuntime();
  const leaf={fixedAnchor:[100,200],spec:{paths:[{points:[[93,194],[113,204]],closed:true}]}};
  const geometry=runtime.nativePathIndexGeometry(leaf);
  assert.deepEqual(Array.from(geometry.bounds),[100,200,100,200]);
  assert.equal(geometry.fixedExtentPx,13);
  const moving=runtime.nativePathIndexGeometry({...leaf,fixedAnchor:undefined});
  assert.deepEqual(Array.from(moving.bounds),[93,194,113,204]);
  assert.equal(moving.fixedExtentPx,0,"true-size paths remain affine and use actual world bounds");
  const style={visibility:"visible",display:"inline",opacity:"1",fill:"blue",fillOpacity:"1",stroke:"none",strokeOpacity:"1"};
  const view={getComputedStyle:()=>style,DOMPoint:class{constructor(x,y){this.x=x;this.y=y;}matrixTransform(){return this;}}};
  let exact=0;
  const path={nodeType:1,isConnected:true,parentElement:null,ownerDocument:{defaultView:view},getScreenCTM:()=>({inverse:()=>({})}),isPointInFill:()=>{exact++;return true;}};
  const entry={...geometry,kind:"path",paintOrder:3,strokeExtentPx:0,pathElement:path};
  const entries=[];entries.pathIndex=runtime.nativePathIndex([entry]);
  const x=affineAxis(.01,.01),y=affineAxis();
  const hit=runtime._gridPickHit(entries,x,y,null,13,200,13,200,[.01,1]);
  assert.equal(hit?.entry,entry);
  assert.equal(exact,1,"zoom-out must reach actual DOM fill test");
  assert.equal(runtime._gridPickHit(entries,x,y,null,15,200,15,200,[.01,1]),null);
  assert.equal(exact,1,"outside conservative glyph extent must prune");
  const occluder={...entry,occludes:true};entries.pathIndex=runtime.nativePathIndex([occluder]);
  assert.equal(runtime._gridPickHit(entries,x,y,null,13,200,13,200,[.01,1]),null);
  assert.equal(exact,2,"opaque fixed glyph remains a candidate occluder at zoom-out");
});

test("path dispatch normalizes before earlier consumers and keeps the old origin on reentry", async () => {
  const runtime = await nativeRuntime();
  const { xaxis, yaxis } = gridAxes();
  const markerTrace = { type: "scatter", meta: { starplot_layer_id: "stars" } };
  const marker = gridEntry({
    trace: markerTrace, x: new Float64Array([40]), y: new Float64Array([50]),
    size: new Float32Array([40]), rows: [0], paintOrder: 1,
  });
  const pointView = {
    getComputedStyle(element) {
      return element === path ? {
        visibility: "visible", display: "inline", opacity: "1",
        fill: "rgb(85, 170, 238)", fillOpacity: "1",
        stroke: "rgb(0, 0, 0)", strokeOpacity: "1",
      } : { visibility: "visible", display: "inline", opacity: "1" };
    },
    DOMPoint: class {
      constructor(x, y) { this.x = x; this.y = y; }
      matrixTransform() { return { x: this.x + 20, y: 90 - this.y }; }
    },
  };
  const path = {
    nodeType: 1, isConnected: true, parentElement: null,
    ownerDocument: { defaultView: pointView },
    getScreenCTM: () => ({ inverse: () => ({}) }),
    isPointInFill: (point) => point.x >= 30 && point.x <= 50
      && point.y >= 40 && point.y <= 60 && point.x + point.y <= 100,
  };
  const pathEntry = {
    kind: "path", layerId: "dso", nodeId: "node-dso", paintOrder: 3,
    bounds: [30, 40, 50, 60], strokeExtentPx: 0,
    names: ["object_id", "name"],
    fieldColumns: [["m:17"], ["Identity Test DSO"]], row: 0,
    trace: { type: "starplot-native-path", meta: { starplot_layer_id: "dso" } },
    pathElement: path, leaf: { pathElement: path },
  };
  const entries = [marker];
  entries.pathIndex = runtime.nativePathIndex([pathEntry]);
  const target = gridTarget({ xaxis, yaxis }, markerTrace);
  target._fullData = [markerTrace];
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  const original = target.emit;
  let emitThis, customPayload;
  target.emit = function (name, event) {
    emitThis = this;
    customPayload = event;
    return original.call(this, name, event);
  };
  const seen = [];
  let reentered = false;
  target.on("plotly_click", (event) => {
    if (event._starplotPathNormalized) {
      seen.push(["before", event.points[0].customdata[0], event.points[0].curveNumber]);
      if (!reentered) {
        reentered = true;
        runtime._installGridPick(target, [], geometry);
      }
    }
  });
  runtime._installGridPick(target, entries, geometry);
  target.on("plotly_click", (event) => {
    if (event._starplotPathNormalized) {
      seen.push(["after", event.points[0].customdata[0], event.points[0].curveNumber]);
    }
  });
  const nativeClick = {
    points: [{ curveNumber: 0, data: markerTrace }],
    event: { type: "mousedown", button: 0, clientX: 20, clientY: 40 },
  };
  target.listeners.mousedown({ button: 0 });
  target.emit("plotly_click", nativeClick);
  assert.deepEqual(seen, [["before", "m:17", -1], ["after", "m:17", -1]]);
  assert.equal(nativeClick.points[0].data.type, "starplot-native-path");
  // Original dispatch semantics/arguments remain intact for unrelated events.
  const unrelated = { value: 9 };
  target.emit("custom-event", unrelated);
  assert.equal(emitThis, target);
  assert.equal(customPayload, unrelated);
  target.listeners.click({ button: 0, detail: 1, clientX: 20, clientY: 40 });
  assert.equal(target.emitted.filter(([name]) => name === "plotly_click").length, 1);
});

test("path dispatch suppresses native identity when exact paint arbitration has no winner", async () => {
  const runtime = await nativeRuntime();
  const { xaxis, yaxis } = gridAxes();
  const path = {
    nodeType: 1, isConnected: true, parentElement: null,
    ownerDocument: {
      getElementById: () => ({
        querySelectorAll: () => [{ isStop: true }], getAttribute: () => null,
      }),
      defaultView: {
        getComputedStyle: (element) => element.isStop
          ? { stopColor: "rgb(85, 170, 238)", stopOpacity: "0" }
          : { visibility: "visible", display: "inline", opacity: "1",
            fill: "url(#transparent-gradient)", fillOpacity: "1",
            stroke: "none", strokeOpacity: "1" },
        DOMPoint: class { constructor(x, y) { this.x = x; this.y = y; }
          matrixTransform() { return { x: this.x + 20, y: 90 - this.y }; } },
      },
    },
    getScreenCTM: () => ({ inverse: () => ({}) }),
    isPointInFill: () => true,
  };
  const pathEntry = {
    kind: "path", layerId: "dso", nodeId: "node-dso", paintOrder: 1,
    bounds: [30, 40, 50, 60], strokeExtentPx: 0, names: ["object_id"],
    fieldColumns: [["m:17"]], row: 0,
    trace: { type: "starplot-native-path", meta: { starplot_layer_id: "dso" } },
    pathElement: path, leaf: { pathElement: path },
  };
  const entries = [pathEntry];
  entries.pathIndex = runtime.nativePathIndex([pathEntry]);
  assert.equal(runtime._gridPickHit(entries, xaxis, yaxis, null,
    30, 40, 30, 40), null, "all-transparent gradient paint cannot be an exact hit");
  const target = gridTarget({ xaxis, yaxis }, pathEntry.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  const callbacks = [];
  target.on("plotly_click", (event) => callbacks.push(event.points.length));
  runtime._installGridPick(target, entries, geometry);
  target.on("plotly_click", (event) => callbacks.push(event.points.length));
  const staleNativePick = {
    points: [{ curveNumber: 7, pointIndex: 11, customdata: ["wrong-id"] }],
    event: { type: "mousedown", button: 0, clientX: 30, clientY: 40 },
  };
  target.emit("plotly_click", staleNativePick);
  assert.deepEqual(callbacks, []);
  assert.equal(target.emitted.filter(([name]) => name === "plotly_click").length, 0);
  assert.equal(staleNativePick.points.length, 0);
  assert.equal(staleNativePick._starplotOriginGeneration !== undefined, true);
});

test("path marker visibility follows an acyclic gradient reference chain without a magic depth", async () => {
  const runtime = await nativeRuntime();
  const { xaxis, yaxis } = gridAxes();
  const stop = { isStop: true };
  const gradients = Array.from({ length: 40 }, (_, index) => ({
    querySelectorAll: () => index === 39 ? [stop] : [],
    getAttribute: (name) => name === "href" && index < 39 ? `#gradient-${index + 1}` : null,
  }));
  const path = {
    nodeType: 1, isConnected: true, parentElement: null,
    ownerDocument: {
      getElementById: (id) => id.startsWith("gradient-")
        ? gradients[Number(id.slice("gradient-".length))] : null,
      defaultView: {
        getComputedStyle: (element) => element === stop
          ? { stopColor: "rgb(85, 170, 238)", stopOpacity: "1" }
          : { visibility: "visible", display: "inline", opacity: "1",
            fill: "url(#gradient-0)", fillOpacity: "1", stroke: "none", strokeOpacity: "1" },
        DOMPoint: class { constructor(x, y) { this.x = x; this.y = y; }
          matrixTransform() { return { x: this.x, y: this.y }; } },
      },
    },
    getScreenCTM: () => ({ inverse: () => ({}) }),
    isPointInFill: () => true,
  };
  const pathEntry = {
    kind: "path", layerId: "dso", nodeId: "node-dso", paintOrder: 1,
    bounds: [30, 40, 50, 60], strokeExtentPx: 0, names: ["object_id"],
    fieldColumns: [["m:17"]], row: 0,
    trace: { type: "starplot-native-path", meta: { starplot_layer_id: "dso" } },
    pathElement: path, leaf: { pathElement: path },
  };
  const entries = [pathEntry];
  entries.pathIndex = runtime.nativePathIndex([pathEntry]);
  assert.equal(runtime._gridPickHit(entries, xaxis, yaxis, null,
    30, 40, 30, 40).entry, pathEntry);
});

test("path capture rebind is single-listener and safe across bidirectional scene reentry", async () => {
  const runtime = await nativeRuntime();
  const { xaxis, yaxis } = gridAxes();
  const trace = { type: "scatter", meta: { starplot_layer_id: "stars" } };
  const marker = gridEntry({
    trace, x: new Float64Array([40]), y: new Float64Array([50]),
    size: new Float32Array([40]), rows: [10], paintOrder: 1,
  });
  const pointView = {
    getComputedStyle(element) {
      return element === path ? {
        visibility: "visible", display: "inline", opacity: "1",
        fill: "rgb(85, 170, 238)", fillOpacity: "1",
        stroke: "rgb(0, 0, 0)", strokeOpacity: "1",
      } : { visibility: "visible", display: "inline", opacity: "1" };
    },
    DOMPoint: class {
      constructor(x, y) { this.x = x; this.y = y; }
      matrixTransform() { return { x: this.x + 20, y: 90 - this.y }; }
    },
  };
  const path = {
    isConnected: true, parentElement: null,
    ownerDocument: { defaultView: pointView },
    getScreenCTM: () => ({ inverse: () => ({}) }),
    isPointInFill: (point) => point.x >= 30 && point.x <= 50
      && point.y >= 40 && point.y <= 60 && point.x + point.y <= 100,
  };
  const pathEntry = {
    kind: "path", layerId: "dso", nodeId: "node-dso", paintOrder: 3,
    bounds: [30, 40, 50, 60], strokeExtentPx: 0,
    names: ["object_id", "name"],
    fieldColumns: [["m:17"], ["Identity Test DSO"]], row: 0,
    trace: { type: "starplot-native-path", meta: { starplot_layer_id: "dso" } },
    pathElement: path, leaf: { pathElement: path },
  };
  const pathEntries = [marker];
  pathEntries.pathIndex = runtime.nativePathIndex([pathEntry]);
  const exactEntries = [];
  exactEntries.pathIndex = pathEntries.pathIndex;
  assert.equal(pathEntries.pathIndex.nodeCount, 1);
  assert.equal(runtime._gridPickHit(exactEntries, xaxis, yaxis,
    [[0, 0], [10, 0], [10, 80], [0, 80], [0, 0]], 20, 40, 20, 40), null,
  "the clip veto applies to exact path fill, not just markers");
  assert.equal(runtime._gridPickHit(exactEntries, xaxis, yaxis,
    null, 30, 30, 30, 30), null,
  "an AABB candidate whose exact SVG fill misses is not a hit");
  path.isPointInStroke = (point) => point.x === 55 && point.y === 50;
  const miter = { ...pathEntry, paintOrder: 4, strokeExtentPx: 10 };
  const miterEntries = [];
  miterEntries.pathIndex = runtime.nativePathIndex([pathEntry, miter]);
  assert.equal(miterEntries.pathIndex.nodeCount, 3);
  const acuteJoin = runtime._gridPickHit(miterEntries, xaxis, yaxis,
    null, 35, 40, 35, 40);
  assert.equal(acuteJoin.entry, miter,
    "a conservative miter-expanded AABB preserves an exact outside-bounds stroke hit");
  assert.equal(runtime.nativePathIndex([pathEntry, miter]).maxOrder[0], 4,
    "the packed tree carries frontmost paint order for overlap pruning");
  const overpaintingMarker = { ...marker, paintOrder: 5, paintVisible: [false] };
  const markerAndPath = [overpaintingMarker];
  markerAndPath.pathIndex = runtime.nativePathIndex([pathEntry]);
  assert.equal(runtime._gridPickHit(markerAndPath, xaxis, yaxis, null,
    30, 40, 30, 40).entry, pathEntry,
  "a transparent marker painted above a path cannot win conditional arbitration");
  overpaintingMarker.paintVisible[0] = true;
  assert.equal(runtime._gridPickHit(markerAndPath, xaxis, yaxis, null,
    30, 40, 30, 40).entry, overpaintingMarker,
  "a genuinely visible frontmost marker retains paint-order priority");
  const target = gridTarget({ xaxis, yaxis }, trace);
  target._fullData = [trace];
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  let transition = "path-to-marker";
  const observed = [];
  target.on("plotly_click", (event) => {
    const point = event.points[0];
    observed.push({
      objectId: point.customdata[point.data.meta.starplot_layer_id === "dso" ? 0 : 1],
      curveNumber: point.curveNumber,
      dataType: point.data.type,
      generation: event._starplotOriginGeneration,
      event,
    });
    if (transition === "path-to-marker") {
      transition = "marker-mode";
      runtime._installGridPick(target, [marker], geometry);
    } else if (transition === "marker-to-path") {
      transition = "path-mode";
      runtime._installGridPick(target, pathEntries, geometry);
    }
  });
  runtime._installGridPick(target, pathEntries, geometry);
  target.on("plotly_click", (event) => {
    observed.push({
      after: true,
      objectId: event.points[0].customdata[
        event.points[0].data.meta.starplot_layer_id === "dso" ? 0 : 1
      ],
      curveNumber: event.points[0].curveNumber,
      dataType: event.points[0].data.type,
      generation: event._starplotOriginGeneration,
      event,
    });
  });
  assert.equal(target.listenerCapture.click, true);

  const domClick = { button: 0, detail: 1, clientX: 20, clientY: 40 };
  target.listeners.mousedown({ button: 0 });
  target.listeners.click(domClick);
  assert.equal(observed.length, 2);
  assert.equal(observed[0].objectId, "m:17");
  assert.equal(observed[0].curveNumber, -1);
  assert.equal(observed[0].dataType, "starplot-native-path");
  assert.ok(observed[0].generation);
  assert.strictEqual(observed[0].event, observed[1].event);
  assert.deepEqual(
    [observed[0].event.points[0].customdata[0], observed[1].event.points[0].customdata[0]],
    ["m:17", "m:17"],
  );
  assert.equal(target.listenerCounts.click, 1);
  assert.equal(target.listenerCapture.click, false, "no-path mode keeps the bubble policy");

  // Simulate the later bubble traversal after the path capture consumer has
  // synchronously installed a new no-path mode. The retired click token must
  // consume this same gesture, not reinterpret it against the new marker.
  target.listeners.click(domClick);
  assert.equal(target.emitted.filter(([name]) => name === "plotly_click").length, 1);
  assert.equal(observed[0].event.points[0].customdata[0], "m:17");

  // Reverse the transition on a new physical marker click, then prove one
  // listener remains and the next path click is eligible in the new scene.
  transition = "marker-to-path";
  target.listeners.mousedown({ button: 0 });
  target.listeners.click({ ...domClick, detail: 1 });
  assert.equal(observed.length, 4);
  assert.equal(observed[2].objectId, "hd-10", JSON.stringify(observed[2]));
  assert.equal(observed[2].curveNumber, 0);
  assert.equal(observed[3].objectId, "hd-10");
  assert.equal(target.listenerCounts.click, 1);
  assert.equal(target.listenerCapture.click, true);

  transition = "settled";
  target.listeners.mousedown({ button: 0 });
  target.listeners.click({ ...domClick, detail: 1 });
  assert.equal(observed.length, 6);
  assert.equal(observed[4].objectId, "m:17");
  assert.equal(observed[4].curveNumber, -1);
  assert.equal(observed[5].objectId, "m:17");
  assert.equal(target.emitted.filter(([name]) => name === "plotly_click").length, 3);
  assert.equal(target.listenerCounts.click, 1);
});

test("grid pick point maps back to source rows and formats hover metadata", async () => {
  const runtime = await nativeRuntime();
  const { xaxis, yaxis } = gridAxes();
  const entry = gridEntry();
  const hit = runtime._gridPickHit([entry], xaxis, yaxis, null, 20, 40);
  const point = runtime._gridPickPoint(entry, hit.index, 3, xaxis, yaxis);
  assert.equal(point.pointIndex, 0);
  assert.equal(point.curveNumber, 3);
  assert.equal(point.x, 40);
  assert.equal(point.y, 50);
  // customdata/text come from the SOURCE row (rows[0] -> 10), not the pick
  // index - exactly what a real Plotly pick would report for this point.
  assert.deepEqual(point.customdata, ["Sirius", "hd-10"]);
  assert.equal(point.text, "name: Sirius<br>object_id: hd-10");
});

test("grid pick replays hover and click through the standard event surface", async () => {
  const runtime = await nativeRuntime();
  const { xaxis, yaxis } = gridAxes();
  const entry = gridEntry();
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  runtime._installGridPick(target, [entry],
    () => ({ xaxis, yaxis, clipPoints: null }));
  const tooltip = target.children[0];

  // Hover at row 0's position emits a standard plotly_hover and shows the
  // tooltip; the fabricated point carries curve-number + source-row identity.
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  const hovers = target.emitted.filter(([name]) => name === "plotly_hover");
  assert.equal(hovers.length, 1);
  assert.equal(hovers[0][1].points[0].curveNumber, 0);
  assert.equal(hovers[0][1].points[0].pointIndex, 0);
  assert.deepEqual(hovers[0][1].points[0].customdata, ["Sirius", "hd-10"]);
  assert.equal(tooltip.textContent, "name: Sirius\nobject_id: hd-10");
  assert.equal(tooltip.style.display, "block");

  // Moving off the point emits plotly_unhover once and hides the tooltip.
  target.listeners.pointermove({ clientX: 55, clientY: 55 });
  assert.equal(target.emitted.filter(([name]) => name === "plotly_unhover").length, 1);
  assert.equal(tooltip.style.display, "none");

  // Click on a grid row emits plotly_click with the same fabricated point.
  target.listeners.click({ clientX: 41, clientY: 19 });
  const clicks = target.emitted.filter(([name]) => name === "plotly_click");
  assert.equal(clicks.length, 1);
  assert.equal(clicks[0][1].points[0].pointIndex, 1);
  assert.deepEqual(clicks[0][1].points[0].customdata, ["Vega", "hd-42"]);

  // Zoom: the same row picks at its new screen position with no rebuild.
  xaxis.s = 4; yaxis.s = 4;
  target.listeners.pointermove({ clientX: 80, clientY: 160 });
  const afterZoom = target.emitted.filter(([name]) => name === "plotly_hover");
  assert.equal(afterZoom.length, 2);
  assert.deepEqual(afterZoom[1][1].points[0].customdata, ["Sirius", "hd-10"]);
  xaxis.s = 1; yaxis.s = 1;

  // A real Plotly hover win suppresses the grid while it is live.
  target.emit("plotly_hover", { points: [{ pointIndex: 7 }], event: {} });
  const before = target.emitted.filter(([name]) => name === "plotly_hover").length;
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  assert.equal(target.emitted.filter(([name]) => name === "plotly_hover").length, before);
  target.emit("plotly_unhover", {});
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  assert.equal(
    target.emitted.filter(([name]) => name === "plotly_hover").length, before + 1);

  // A Plotly click that found nothing is enriched by the grid, and the
  // following DOM click does not double-emit.
  const domClick = { clientX: 41, clientY: 19 };
  const enriched = { points: [], event: domClick };
  target.emit("plotly_click", enriched);
  assert.equal(enriched.points.length, 1);
  assert.equal(enriched.points[0].pointIndex, 1);
  const clicksSoFar = target.emitted.filter(([name]) => name === "plotly_click").length;
  target.listeners.click(domClick);
  assert.equal(
    target.emitted.filter(([name]) => name === "plotly_click").length, clicksSoFar);
});

test("grid pick respects the data-bound clip during events", async () => {
  const runtime = await nativeRuntime();
  const { xaxis, yaxis } = gridAxes();
  const entry = gridEntry();
  const clip = [[0, 0], [30, 0], [30, 80], [0, 80]];   // row 1's glyph is outside
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  runtime._installGridPick(target, [entry],
    () => ({ xaxis, yaxis, clipPoints: clip }));

  target.listeners.pointermove({ clientX: 41, clientY: 19 });
  assert.equal(target.emitted.length, 0);               // outside clip: inert
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  assert.equal(target.emitted.filter(([name]) => name === "plotly_hover").length, 1);
});

async function queuedGridRuntime(extras = {}) {
  const warm = [];
  let clock = 0;
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"], {
    requestIdleCallback: (callback) => warm.push(callback),
    setTimeout: (callback) => warm.push(callback),
    performance: { now: () => ++clock },
    ...extras,
  });
  return { runtime, warm };
}

function drainGridWarm(warm) {
  let callbacks = 0;
  while (warm.length) {
    assert.ok(callbacks++ < 10000, "grid warming must finish without an endless reschedule");
    warm.shift()();
  }
}

test("grid pick rerender ignores obsolete idle warming callbacks", async () => {
  const { runtime, warm } = await queuedGridRuntime();
  const { xaxis, yaxis } = gridAxes();
  const old = gridEntry();
  const fresh = gridEntry();
  const target = gridTarget({ xaxis, yaxis }, old.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  runtime._installGridPick(target, [old], geometry);
  runtime._installGridPick(target, [fresh], geometry);

  warm.shift()();
  assert.equal(old.grid, null, "obsolete work must not build its retired index");
  assert.equal(fresh.grid, null);
  assert.equal(target._starplotGridPick.warmedAt, null);
  drainGridWarm(warm);
  assert.ok(fresh.grid);
  assert.equal(target._starplotGridPick.warmedAt, 1);
});

test("grid pick rerender clears the previous readiness timestamp", async () => {
  const { runtime, warm } = await queuedGridRuntime();
  const { xaxis, yaxis } = gridAxes();
  const entry = gridEntry();
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  runtime._installGridPick(target, [entry], geometry);
  drainGridWarm(warm);
  assert.equal(target._starplotGridPick.warmedAt, 1);

  runtime._installGridPick(target, [gridEntry()], geometry);
  assert.equal(target._starplotGridPick.warmedAt, null);
  drainGridWarm(warm);
  assert.equal(target._starplotGridPick.warmedAt, 2);
});

test("grid pick rerender waits for every current index after obsolete callbacks", async () => {
  const { runtime, warm } = await queuedGridRuntime();
  const { xaxis, yaxis } = gridAxes();
  const old = gridEntry();
  const first = gridEntry();
  const second = gridEntry();
  const target = gridTarget({ xaxis, yaxis }, old.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  runtime._installGridPick(target, [old], geometry);
  runtime._installGridPick(target, [first, second], geometry);
  warm.shift()();
  let callbacks = 0;
  while (!first.grid) {
    assert.ok(callbacks++ < 100, "current first index must eventually publish");
    warm.shift()();
  }
  assert.ok(first.grid);
  assert.equal(second.grid, null);
  assert.equal(target._starplotGridPick.warmedAt, null);
  drainGridWarm(warm);
  assert.ok(second.grid);
  assert.equal(target._starplotGridPick.warmedAt, 1);
});

test("grid pick rerender uses the current geometry callback for hover and click", async () => {
  const { runtime } = await queuedGridRuntime();
  const { xaxis, yaxis } = gridAxes();
  const entry = gridEntry();
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  const clip = [[0, 0], [30, 0], [30, 80], [0, 80]];
  runtime._installGridPick(target, [entry], () => ({ xaxis, yaxis, clipPoints: null }));
  runtime._installGridPick(target, [entry], () => ({ xaxis, yaxis, clipPoints: clip }));
  target.listeners.pointermove({ clientX: 41, clientY: 19 });
  target.listeners.click({ clientX: 41, clientY: 19 });
  assert.equal(target.emitted.length, 0, "new clip must silence the old unclipped position");
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  assert.equal(target.emitted.filter(([name]) => name === "plotly_hover").length, 1);
});

test("grid pick rerender emits changed metadata even when the hit key is unchanged", async () => {
  const { runtime } = await queuedGridRuntime();
  const { xaxis, yaxis } = gridAxes();
  const old = gridEntry();
  const fresh = gridEntry({ fieldColumns: [
    { 10: "Updated Sirius", 42: "Vega", 77: "Altair" },
    { 10: "hd-10", 42: "hd-42", 77: "hd-77" },
  ] });
  const target = gridTarget({ xaxis, yaxis }, old.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  runtime._installGridPick(target, [old], geometry);
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  assert.equal(target.children[0].style.display, "block");
  target.data = [fresh.trace];
  runtime._installGridPick(target, [fresh], geometry);
  assert.equal(target.children[0].style.display, "none", "old tooltip must retire on rerender");
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  const hovers = target.emitted.filter(([name]) => name === "plotly_hover");
  assert.equal(hovers.length, 2);
  assert.deepEqual(hovers[1][1].points[0].customdata, ["Updated Sirius", "hd-10"]);
  assert.equal(hovers[1][1].points[0].curveNumber, 0);
});

test("grid pick rerender retires native hover precedence and old click dedupe state", async () => {
  const { runtime } = await queuedGridRuntime();
  const { xaxis, yaxis } = gridAxes();
  const entry = gridEntry();
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  runtime._installGridPick(target, [entry], geometry);
  target.emit("plotly_hover", { points: [{ pointIndex: 7 }], event: {} });
  const oldClick = { clientX: 41, clientY: 19 };
  target.emit("plotly_click", { points: [{ pointIndex: 7 }], event: oldClick });
  assert.equal(target._starplotGridPick.clickSeen, oldClick);

  runtime._installGridPick(target, [gridEntry()], geometry);
  assert.equal(target._starplotGridPick.clickSeen, null);
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  const gridHovers = target.emitted.filter(([name, event]) => name === "plotly_hover" && event._starplotGrid);
  assert.equal(gridHovers.length, 1, "old native hover must not suppress the fresh render");
});

function latticeGridEntry(length) {
  return gridEntry({
    x: Float64Array.from({ length }, (_, i) => i % 257),
    y: Float64Array.from({ length }, (_, i) => Math.floor(i / 257)),
    size: new Float32Array(length).fill(2),
    rows: Uint32Array.from({ length }, (_, i) => length - 1 - i),
    names: ["object_id", "detail", "magnitude"],
    fieldColumns: [{ 0: "last-object" }, { 0: null }, { 0: 3.5 }],
  });
}

function countedGridColumn(values) {
  const stats = { reads: 0 };
  return {
    stats,
    values: new Proxy(values, {
      get(target, key) {
        if (typeof key === "string" && /^\d+$/.test(key)) stats.reads += 1;
        return Reflect.get(target, key, target);
      },
    }),
  };
}

test("grid warming bounds each phase and publishes only the complete original index", async () => {
  const writes = [];
  function CountedUint32Array(value) {
    const values = new Uint32Array(value);
    const stats = { writes: 0 };
    writes.push(stats);
    return new Proxy(values, {
      get(target, key) {
        const result = Reflect.get(target, key, target);
        return typeof result === "function" ? result.bind(target) : result;
      },
      set(target, key, value) {
        if (typeof key === "string" && /^\d+$/.test(key)) stats.writes += 1;
        return Reflect.set(target, key, value, target);
      },
    });
  }
  const { runtime, warm } = await queuedGridRuntime({ Uint32Array: CountedUint32Array });
  // A roughly square scene needs more than 8192 prefix buckets as well as
  // more than 8192 rows. Prefix/cursor copies must yield too.
  const entry = latticeGridEntry(65539);
  const probes = ["x", "y", "size"].map((key) => {
    const probe = countedGridColumn(entry[key]);
    entry[key] = probe.values;
    return probe.stats;
  });
  const { xaxis, yaxis } = gridAxes();
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  runtime._installGridPick(target, [entry], () => ({ xaxis, yaxis, clipPoints: null }));
  let callbacks = 0;
  while (warm.length) {
    assert.ok(callbacks++ < 100, "a finite scene must finish its bounded builder");
    probes.forEach((stats) => { stats.reads = 0; });
    writes.forEach((stats) => { stats.writes = 0; });
    warm.shift()();
    probes.forEach((stats) => assert.ok(stats.reads <= 8192,
      `one callback read ${stats.reads} rows from one column`));
    writes.forEach((stats) => assert.ok(stats.writes <= 8192,
      `one callback wrote ${stats.writes} index/prefix elements`));
    if (!entry.grid) assert.equal(target._starplotGridPick.warmedAt, null);
  }
  assert.ok(callbacks > 4, "the complete grid must require genuinely separate slices");
  assert.ok(entry.grid);
  const expected = runtime._gridPickIndex(entry.x, entry.y);
  assert.deepEqual(Array.from(entry.grid.start), Array.from(expected.start));
  assert.deepEqual(Array.from(entry.grid.items), Array.from(expected.items));
  assert.equal(entry.maxRadiusPx, 2);
  assert.ok(Number.isFinite(target._starplotGridPick.warmedAt));
});

for (const [phase, callbacks] of [["bounds", 1], ["counts", 4], ["prefix", 6], ["fill", 8]]) {
  test(`pending ${phase} grid still picks the final mapped row without synchronously building an index`, async () => {
    const { runtime, warm } = await queuedGridRuntime();
    const entry = latticeGridEntry(16385);
    const { xaxis, yaxis } = gridAxes();
    const target = gridTarget({ xaxis, yaxis }, entry.trace);
    runtime._installGridPick(target, [entry], () => ({ xaxis, yaxis, clipPoints: null }));
    for (let i = 0; i < callbacks; i += 1) {
      assert.ok(warm.length, "warm must remain pending until every phase finishes");
      warm.shift()();
    }
    assert.equal(Boolean(entry.grid), false, `${phase} scratch must not be exposed as a ready grid`);
    const last = entry.x.length - 1;
    target.listeners.pointermove({ clientX: xaxis.l2p(entry.x[last]), clientY: yaxis.l2p(entry.y[last]) });
    const event = target.emitted.find(([name]) => name === "plotly_hover")[1];
    assert.equal(event.points[0].pointIndex, last);
    assert.deepEqual(event.points[0].customdata, ["last-object", null, 3.5]);
    target.listeners.click({ clientX: xaxis.l2p(entry.x[last]), clientY: yaxis.l2p(entry.y[last]) });
    const click = target.emitted.find(([name]) => name === "plotly_click")[1];
    assert.equal(click.points[0].pointIndex, last);
    assert.deepEqual(click.points[0].customdata, ["last-object", null, 3.5]);
    assert.equal(Boolean(entry.grid), false, "a handler must not execute counts/prefix/fill to completion");
    assert.equal(target._starplotGridPick.warmedAt, null);
    drainGridWarm(warm);
    assert.ok(entry.grid);
    assert.ok(Number.isFinite(target._starplotGridPick.warmedAt));
  });
}

test("pending picking preserves the existing cross-bucket and duplicate-row ties", async () => {
  const { runtime, warm } = await queuedGridRuntime();
  const axis = { _offset: 0, l2p: (v) => v, p2c: (v) => v };
  const entry = gridEntry({
    x: Float64Array.from([1, -1, -1]), y: Float64Array.from([0, 0, 0]),
    size: Float32Array.from([4, 4, 4]),
  });
  const target = gridTarget({ xaxis: axis, yaxis: axis }, entry.trace);
  runtime._installGridPick(target, [entry], () => ({ xaxis: axis, yaxis: axis, clipPoints: null }));
  assert.equal(runtime._gridPickHit([entry], axis, axis, null, 0, 0).index, 1);
  assert.equal(Boolean(entry.grid), false);
  drainGridWarm(warm);
  assert.equal(runtime._gridPickHit([entry], axis, axis, null, 0, 0).index, 1);
});

test("cancelled warming never touches old scratch or marks an empty replacement ready", async () => {
  const { runtime, warm } = await queuedGridRuntime();
  const entry = latticeGridEntry(16385);
  const probe = countedGridColumn(entry.x);
  entry.x = probe.values;
  const { xaxis, yaxis } = gridAxes();
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  runtime._installGridPick(target, [entry], geometry);
  for (let i = 0; i < 4; i += 1) warm.shift()();
  assert.equal(Boolean(entry.grid), false);
  runtime._installGridPick(target, [], geometry);
  probe.stats.reads = 0;
  drainGridWarm(warm);
  assert.equal(probe.stats.reads, 0);
  assert.equal(Boolean(entry.grid), false);
  assert.equal(target._starplotGridPick.warmedAt, null);
});

test("fallback frame/timer warming yields without repeating frame delays per slice", async () => {
  const frames = [], timers = [];
  const { runtime } = await queuedGridRuntime({
    requestIdleCallback: undefined,
    requestAnimationFrame: (callback) => frames.push(callback),
    setTimeout: (callback) => timers.push(callback),
  });
  const entry = latticeGridEntry(16385);
  const { xaxis, yaxis } = gridAxes();
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  runtime._installGridPick(target, [entry], () => ({ xaxis, yaxis, clipPoints: null }));
  frames.shift()();
  frames.shift()();
  timers.shift()();
  assert.equal(Boolean(entry.grid), false, "the first fallback task must not build all rows");
  assert.equal(frames.length, 0, "subsequent slices need a task yield, not more render frames");
  assert.ok(timers.length);
  drainGridWarm(timers);
  assert.ok(entry.grid);
  assert.equal(frames.length, 0);
});

test("reentrant hover reinstall cannot redisplay the retired tooltip", async () => {
  const { runtime } = await queuedGridRuntime();
  const { xaxis, yaxis } = gridAxes();
  const entry = gridEntry();
  const target = gridTarget({ xaxis, yaxis }, entry.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  runtime._installGridPick(target, [entry], geometry);
  target.on("plotly_hover", (event) => {
    if (event._starplotGrid) runtime._installGridPick(target, [], geometry);
  });
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  assert.equal(target._starplotGridPick.entries.length, 0);
  assert.equal(target.children[0].style.display, "none");
});

test("reentrant hover reinstall preserves the fresh nested hover tooltip", async () => {
  const { runtime } = await queuedGridRuntime();
  const { xaxis, yaxis } = gridAxes();
  const old = gridEntry();
  const fresh = gridEntry({ fieldColumns: [{ 10: "Fresh Sirius" }, { 10: "hd-10" }] });
  const target = gridTarget({ xaxis, yaxis }, old.trace);
  const geometry = () => ({ xaxis, yaxis, clipPoints: null });
  runtime._installGridPick(target, [old], geometry);
  let replaced = false;
  target.on("plotly_hover", (event) => {
    if (!event._starplotGrid || replaced) return;
    replaced = true;
    target.data = [fresh.trace];
    runtime._installGridPick(target, [fresh], geometry);
    target.listeners.pointermove({ clientX: 20, clientY: 40 });
  });
  target.listeners.pointermove({ clientX: 20, clientY: 40 });
  assert.equal(target.children[0].textContent, "name: Fresh Sirius\nobject_id: hd-10");
  assert.equal(target.children[0].style.display, "block");
});

// Frozen complete-index traversal from before cooperative warming. This
// oracle never uses the pending scanner or its tie comparison.
function originalGridHit(entries, xaxis, yaxis, clip, px, py) {
  if (clip) {
    let winding = 0;
    for (let i = 0; i + 1 < clip.length; i += 1) {
      const [ax, ay] = clip[i], [bx, by] = clip[i + 1];
      const cross = (bx - ax) * (py - ay) - (px - ax) * (by - ay);
      if (ay <= py) { if (by > py && cross > 0) winding += 1; }
      else if (by <= py && cross < 0) winding -= 1;
    }
    if (!winding) return null;
  }
  const dataX = xaxis.p2c(px), dataY = yaxis.p2c(py);
  if (!Number.isFinite(dataX) || !Number.isFinite(dataY)) return null;
  const pxX = Math.abs(xaxis.l2p(1) - xaxis.l2p(0)) || 1e-300;
  const pxY = Math.abs(yaxis.l2p(1) - yaxis.l2p(0)) || 1e-300;
  for (let e = entries.length - 1; e >= 0; e -= 1) {
    const entry = entries[e], grid = entry.grid;
    const rx = entry.maxRadiusPx / pxX, ry = entry.maxRadiusPx / pxY;
    const c0 = Math.max(0, Math.floor((dataX - rx - grid.x0) / grid.cellW));
    const c1 = Math.min(grid.cols - 1, Math.floor((dataX + rx - grid.x0) / grid.cellW));
    const r0 = Math.max(0, Math.floor((dataY - ry - grid.y0) / grid.cellH));
    const r1 = Math.min(grid.rows - 1, Math.floor((dataY + ry - grid.y0) / grid.cellH));
    let best = -1, distance = Infinity;
    for (let row = r0; row <= r1; row += 1) {
      for (let col = c0; col <= c1; col += 1) {
        const bucket = row * grid.cols + col;
        for (let k = grid.start[bucket]; k < grid.start[bucket + 1]; k += 1) {
          const i = grid.items[k];
          const dx = xaxis.l2p(entry.x[i]) - px, dy = yaxis.l2p(entry.y[i]) - py;
          const radius = (entry.size[i] + entry.lineWidth) / 2 + 1;
          const d = dx * dx + dy * dy;
          const hit = entry.symbol === "square"
            ? Math.abs(dx) <= radius && Math.abs(dy) <= radius : d <= radius * radius;
          if (hit && d < distance) { distance = d; best = i; }
        }
      }
    }
    if (best >= 0) return { entry, index: best };
  }
  return null;
}

test("pending and completed grids match original traversal across geometry and live transforms", async () => {
  const { runtime, warm } = await queuedGridRuntime();
  let seed = 417;
  const random = () => ((seed = Math.imul(seed, 1664525) + 1013904223 >>> 0) / 2 ** 32);
  const key = (hit) => hit ? `${hit.entry.layerId}:${hit.index}` : null;
  let comparisons = 0;
  for (const symbol of ["circle", "square"]) {
    for (const geometry of ["spread", "flat-x", "flat-y", "coincident", "nonfinite"]) {
      const x = Float64Array.from({ length: 49 }, () => Math.floor(random() * 61) - 30);
      const y = Float64Array.from({ length: 49 }, () => Math.floor(random() * 61) - 30);
      if (geometry === "flat-x" || geometry === "coincident") x.fill(-3);
      if (geometry === "flat-y" || geometry === "coincident") y.fill(7);
      if (geometry === "nonfinite") { x.fill(NaN); y.fill(Infinity); }
      else { x[4] = NaN; y[8] = -Infinity; x[0] = x[1]; y[0] = y[1]; }
      const entries = [0, 1].map((layer) => gridEntry({
        layerId: `layer-${layer}`, x, y, symbol,
        size: Float32Array.from({ length: 49 }, () => random() * 8),
        lineWidth: layer ? 2.25 : 0, rows: null,
      }));
      const ready = entries.map((entry) => ({
        ...entry, grid: runtime._gridPickIndex(entry.x, entry.y),
        maxRadiusPx: Math.max(0, ...Array.from(entry.size, (size) => (size + entry.lineWidth) / 2 + 1)),
      }));
      const { xaxis, yaxis } = gridAxes();
      const target = gridTarget({ xaxis, yaxis }, entries[0].trace);
      runtime._installGridPick(target, entries, () => ({ xaxis, yaxis, clipPoints: null }));
      for (const [scale, xb, yb] of [[1, -20, 90], [4, -24, 94], [0.25, 17, -11]]) {
        xaxis.s = scale; yaxis.s = scale; xaxis.b = xb; yaxis.b = yb;
        for (const clip of [null, [[-100, -100], [100, -100], [100, 100], [-100, 100], [-100, -100]]]) {
          const points = Array.from({ length: 24 }, (_, i) => {
            const dx = Number.isFinite(x[i]) ? x[i] : 0;
            const dy = Number.isFinite(y[i]) ? y[i] : 0;
            return [xaxis.l2p(dx) + (i % 3 - 1) * 2, yaxis.l2p(dy) + (i % 5 - 2)];
          });
          for (const [px, py] of points) {
            const expected = key(originalGridHit(ready, xaxis, yaxis, clip, px, py));
            const context = `${symbol}/${geometry}/scale=${scale}/clip=${Boolean(clip)}/${px},${py}`;
            assert.equal(key(runtime._gridPickHit(entries, xaxis, yaxis, clip, px, py)), expected, context);
            assert.equal(key(runtime._gridPickHit(ready, xaxis, yaxis, clip, px, py)), expected, context);
            comparisons += 1;
          }
        }
      }
      entries.forEach((entry) => assert.equal(Boolean(entry.grid), false));
      assert.equal(target._starplotGridPick.warmedAt, null);
      drainGridWarm(warm);
      entries.forEach((entry, index) => {
        assert.deepEqual(Array.from(entry.grid.start), Array.from(ready[index].grid.start));
        assert.deepEqual(Array.from(entry.grid.items), Array.from(ready[index].grid.items));
      });
    }
  }
  assert.equal(comparisons, 1440);
});

for (const timer of ["immediate", "missing"]) {
  test(`${timer} scheduling shim completes cooperative warming without recursive slices`, async () => {
    let depth = 0, maxDepth = 0, calls = 0;
    const defer = (callback) => {
      calls += 1;
      depth += 1;
      maxDepth = Math.max(maxDepth, depth);
      try { callback(); } finally { depth -= 1; }
    };
    const { runtime } = await queuedGridRuntime({
      requestIdleCallback: undefined, requestAnimationFrame: (callback) => callback(),
      setTimeout: timer === "immediate" ? defer : undefined,
    });
    const entry = latticeGridEntry(65539);
    const { xaxis, yaxis } = gridAxes();
    const target = gridTarget({ xaxis, yaxis }, entry.trace);
    runtime._installGridPick(target, [entry], () => ({ xaxis, yaxis, clipPoints: null }));
    assert.ok(entry.grid);
    assert.ok(Number.isFinite(target._starplotGridPick.warmedAt));
    if (timer === "immediate") {
      assert.ok(calls > 4);
      assert.ok(maxDepth <= 2, "immediate callbacks must not add stack depth per slice");
    }
  });
}
