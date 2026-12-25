import test from "node:test";
import { assert, bindManifestHash, loadRuntime, response, sceneFixture } from "./test-helpers.mjs";

function nativeDisplay() {
  return {
    version: 1,
    definitions: {
      local_clip: { kind: "clip", geometry: { points: [[0, 0], [10, 0], [10, 10]] } },
      local_paint: { kind: "linearGradient", geometry: { x1: 0, y1: 0, x2: 1, y2: 1, stops: [[0, "#fff", 1], [1, "#000", 0.5]] } },
    },
    nodes: [
      { id: "root", parent: null, source_id: null, kind: "svg", matrix: [1, 0, 0, 1, 0, 0], attrs: {}, geometry: { width: 10, height: 10 }, layer: null },
      { id: "group", parent: "root", source_id: null, kind: "group", matrix: [1, 0, 0, 1, 0, 0], attrs: { "clip-path": "url(#local_clip)", opacity: 0.5 }, geometry: {}, layer: null },
      { id: "leaf", parent: "group", source_id: "source", kind: "markers", matrix: [1, 0, 0, 1, 0, 0], attrs: { fill: "url(#local_paint)" }, geometry: { symbol: "circle", precision: 2 }, layer: "stars" },
    ],
  };
}

async function nativeFixture(change = () => {}) {
  const fixture = await sceneFixture();
  fixture.manifest.minimum_loader_version = "1.1";
  fixture.manifest.extensions.native_display = nativeDisplay();
  change(fixture.manifest);
  fixture.manifestJson = await bindManifestHash(fixture.manifest);
  return fixture;
}

test("native2 attachment is exact, loader1.3-bound, and hash-bound", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const make = async (change = () => {}) => nativeFixture((m) => {
    m.minimum_loader_version = "1.3";
    const d = m.extensions.native_display;
    d.version = 2;
    d.nodes[2].kind = "text";
    d.nodes[2].geometry = { x: 2, y: 3, text: "attached", attachment: { kind: "data", anchor: [1, 2] } };
    change(m);
  });
  const fixture = await make();
  await runtime.validateManifest(fixture.manifest, fixture.manifestJson);
  for (const change of [
    m => { m.minimum_loader_version = "1.2"; },
    m => { m.extensions.native_display.version = 1; },
    m => { m.extensions.native_display.nodes[2].geometry.attachment.kind = "paper"; },
    m => { m.extensions.native_display.nodes[2].geometry.attachment.anchor = [true, 2]; },
    m => { m.extensions.native_display.nodes[2].geometry.attachment.anchor = [1]; },
    m => { m.extensions.native_display.nodes[2].geometry.attachment.extra = 0; },
    m => { Object.defineProperty(m.extensions.native_display.nodes[2].geometry.attachment, "__proto__", { value: {}, enumerable: true }); },
  ]) {
    const bad = await make(change);
    await assert.rejects(runtime.validateManifest(bad.manifest, bad.manifestJson));
  }
  fixture.manifest.extensions.native_display.nodes[2].geometry.attachment.anchor[0] = 9;
  await assert.rejects(runtime.validateManifest(fixture.manifest, fixture.manifestJson));
});

test("native descriptor validates without mutation, but public load refuses unsupported scenes before Arrow", async () => {
  const fixture = await nativeFixture();
  const before = structuredClone(fixture.manifest);
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  assert.equal(await runtime.validateManifest(fixture.manifest, fixture.manifestJson), fixture.manifest);
  assert.deepEqual(fixture.manifest, before);
  const source = new runtime.InlineSceneSource({ manifest: fixture.manifest, manifestJson: fixture.manifestJson, layers: {} });
  // With the adapter present, the gate is the bounded-renderer preflight:
  // this descriptor (isolated opacity, gradient fill, non-viewport clip)
  // must refuse with node/layer/clip detail, still before any layer fetch.
  await assert.rejects(source.loadManifest(), /native-display .*\(.*node=/i);
  const Plotly = { react() { throw new Error("must not render"); }, restyle() {}, relayout() {} };
  await assert.rejects(runtime.renderScene({}, source, { Plotly }), /native-display .*\(.*node=/i);
});

test("native manifest rejects forged version, unknown extension, and orphan native style", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  for (const [name, change] of [
    ["minimum", (m) => { m.minimum_loader_version = "1.0"; }],
    ["envelope", (m) => { m.extensions.native_display.version = 2; }],
    ["extension", (m) => { m.extensions.untrusted = {}; }],
    ["orphan-style", (m) => { delete m.extensions.native_display; m.styles[0].value.native_attrs = { fill: "red" }; }],
  ]) {
    const fixture = await nativeFixture(change);
    await assert.rejects(runtime.validateManifest(fixture.manifest, fixture.manifestJson), undefined, name);
  }
});

test("native descriptor rejects malformed tree, definitions, attributes, geometry, and size", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const cases = [
    (d) => { d.nodes[2].parent = "missing"; },
    (d) => { d.nodes.splice(2, 0, { ...d.nodes[1], id: "sibling", parent: "root" }); },
    (d) => { d.nodes[2].layer = "missing"; },
    (d) => { d.nodes[2].layer = null; },
    (d) => { d.nodes[2].attrs.fill = "url(#missing)"; },
    (d) => { d.nodes[2].attrs.fill = "url(#local_clip)"; },
    (d) => { d.nodes[1].attrs["clip-path"] = "url(#local_paint)"; },
    (d) => { d.nodes[2].attrs.onclick = "alert(1)"; },
    (d) => { d.nodes[2].kind = "script"; },
    (d) => { d.nodes[2].matrix[0] = "1"; },
    (d) => { d.nodes[2].geometry.precision = 2.5; },
    (d) => { d.nodes[2].geometry.symbol = "foreign"; },
    (d) => { d.nodes[2].geometry.pick_only = false; },
    (d) => { d.nodes[2].geometry.pick_only = "yes"; },
    (d) => { d.nodes[2].geometry.pick_only = 1; },
    (d) => { d.nodes.splice(2, 0, { ...d.nodes[2], id: "pickcircle", kind: "circle", geometry: { cx: 1, cy: 1, r: 1, pick_only: true } }); },
    (d) => { d.nodes.splice(2, 0, { ...d.nodes[2], id: "densecircle", kind: "circle", geometry: { cx: 1, cy: 1, r: 1, dense: true } }); },
    (d) => { d.nodes[1].attrs.opacity = 2; },
    (d) => { d.nodes[2].attrs.fill = "red;url(https://evil.test)"; },
    (d) => { d.definitions.local_paint.geometry.stops[0][1] = "<script>"; },
    (d) => { Object.defineProperty(d.definitions, "__proto__", { value: { kind: "clip", geometry: { points: [] } }, enumerable: true }); },
    (d) => { let parent = "group"; for (let i = 0; i < 64; i += 1) { const node = { ...d.nodes[1], id: `deep${i}`, parent }; d.nodes.splice(d.nodes.length - 1, 0, node); parent = node.id; } d.nodes.at(-1).parent = parent; },
  ];
  for (const [index, change] of cases.entries()) {
    const fixture = await nativeFixture((m) => change(m.extensions.native_display));
    await assert.rejects(runtime.validateManifest(fixture.manifest, fixture.manifestJson), undefined, `case ${index}`);
  }
});

test("markers geometry accepts pick_only/dense: true as the only optional fields", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  for (const flag of ["pick_only", "dense"]) {
    const fixture = await nativeFixture((m) => {
      m.extensions.native_display.nodes[2].geometry[flag] = true;
    });
    assert.equal(
      await runtime.validateManifest(fixture.manifest, fixture.manifestJson),
      fixture.manifest, flag);
    const both = await nativeFixture((m) => {
      m.extensions.native_display.nodes[2].geometry.pick_only = true;
      m.extensions.native_display.nodes[2].geometry.dense = true;
    });
    assert.equal(
      await runtime.validateManifest(both.manifest, both.manifestJson),
      both.manifest, "both");
    for (const bad of [false, "yes", 1]) {
      const reject = await nativeFixture((m) => {
        m.extensions.native_display.nodes[2].geometry[flag] = bad;
      });
      await assert.rejects(
        runtime.validateManifest(reject.manifest, reject.manifestJson),
        undefined, `${flag}=${bad}`);
    }
  }
});

test("legacy Scene 1.0 manifest still loads", async () => {
  const fixture = await sceneFixture();
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const source = new runtime.InlineSceneSource({ manifest: fixture.manifest, manifestJson: fixture.manifestJson });
  assert.equal(await source.loadManifest(), fixture.manifest);
});

test("native gradient accepts bounded SVG rgb colors and rejects invalid channels", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const valid = await nativeFixture((m) => { m.extensions.native_display.definitions.local_paint.geometry.stops[0][1] = "rgb(1, 2, 3)"; });
  assert.equal(await runtime.validateManifest(valid.manifest, valid.manifestJson), valid.manifest);
  const invalid = await nativeFixture((m) => { m.extensions.native_display.definitions.local_paint.geometry.stops[0][1] = "rgb(999, 2, 3)"; });
  await assert.rejects(runtime.validateManifest(invalid.manifest, invalid.manifestJson), /paint color/);
});

test("fetched native manifests refuse every load, including retries and render after refusal", async () => {
  const fixture = await nativeFixture();
  const Plotly = { react() { throw new Error("must not render"); }, restyle() {}, relayout() {} };
  for (const sourceName of ["StaticSceneSource", "RemoteSceneSource", "ApiSceneSource"]) {
    let fetches = 0;
    const fetch = async () => { fetches += 1; return response(fixture.manifestJson); };
    const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"], { fetch });
    const source = new runtime[sourceName]({ baseUrl: "https://example.test/scene/", manifestUrl: "https://example.test/manifest", fetch });
    await assert.rejects(source.loadManifest(), /native-display/i, sourceName);
    await assert.rejects(source.loadManifest(), /native-display/i, sourceName);
    await assert.rejects(runtime.renderScene({}, source, { Plotly }), /native-display/i, sourceName);
    assert.ok(fetches >= 1);
  }
});

test("present falsey native_attrs are invalid rather than treated as absent", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  for (const value of [null, false, 0, ""]) {
    const fixture = await nativeFixture((m) => { m.styles[0].value.native_attrs = value; });
    await assert.rejects(runtime.validateManifest(fixture.manifest, fixture.manifestJson), /native attributes must be an object/);
  }
});
