import test from "node:test";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
import { webcrypto } from "node:crypto";
import { assert, bindManifestHash, loadRuntime, sceneFixture } from "./test-helpers.mjs";

const glyphs = {
  line: { x1: 1, y1: 2, x2: 2, y2: 3 },
  polyline: { points: [[1, 2], [2, 3]] },
  polygon: { points: [[1, 2], [2, 3], [1, 3]] },
  rect: { x: 1, y: 2, width: 4, height: 5 },
  circle: { cx: 1, cy: 2, r: 3 },
  ellipse: { cx: 1, cy: 2, rx: 3, ry: 4 },
};

async function fixedFixture(change = () => {}) {
  const f = await sceneFixture();
  const m = f.manifest;
  m.minimum_loader_version = "1.7";
  m.layers[0].clip_id = "clip";
  m.layers[0].kind = "line";
  m.extensions.native_display = {
    version: 4, paint_surface: "classic",
    definitions: { clip: { kind: "clip", geometry: { points: [[0, 0], [10, 0], [10, 10]] } } },
    nodes: [
      { id: "root", parent: null, source_id: null, kind: "svg", matrix: [1, 0, 0, -1, 0, 10],
        attrs: {}, geometry: { width: 10, height: 10 }, layer: null },
      { id: "clip-group", parent: "root", source_id: null, kind: "group", matrix: [1, 0, 0, -1, 0, 10],
        attrs: { "clip-path": "url(#clip)" }, geometry: {}, layer: null },
      { id: "glyph", parent: "clip-group", source_id: null, kind: "line", matrix: [1, 0, 0, -1, 0, 10],
        attrs: {}, geometry: { ...glyphs.line, fixed_anchor: [3, 4] }, layer: "stars" },
    ],
  };
  change(m);
  f.manifestJson = await bindManifestHash(m);
  return f;
}

test("native v4 supports both surfaces, a finite fixed geometry anchor, and attached text", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  for (const surface of ["classic", "unified-leaf"]) {
    for (const [kind, geom] of Object.entries(glyphs)) {
      const fixture = await fixedFixture(m => {
        const d = m.extensions.native_display;
        d.paint_surface = surface;
        d.nodes[2].kind = kind;
        d.nodes[2].geometry = { ...geom, fixed_anchor: [3, 4] };
        m.layers.push({ ...m.layers[0], id: "text", kind: "text", clip_id: null });
        d.nodes.push({ ...d.nodes[2], id: "text", layer: "text", parent: "root", kind: "text",
          geometry: { x: 5, y: 8, text: "label", attachment: { kind: "data", anchor: [1, 2] } } });
      });
      const original = structuredClone(fixture.manifest);
      assert.equal(await runtime.validateManifest(fixture.manifest, fixture.manifestJson), fixture.manifest);
      assert.deepEqual(fixture.manifest, original);
    }
  }
});

test("native v4 rejects invalid floors, anchors, node kinds, clip and data plane even with rebound hash", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  for (const [name, change] of [
    ["low floor", m => { m.minimum_loader_version = "1.6"; }],
    ["future floor", m => { m.minimum_loader_version = "1.8"; }],
    ["old version", m => { m.extensions.native_display.version = 3; }],
    ["absent surface", m => { delete m.extensions.native_display.paint_surface; }],
    ["unknown surface", m => { m.extensions.native_display.paint_surface = "other"; }],
    ["wrong anchor length", m => { m.extensions.native_display.nodes[2].geometry.fixed_anchor = [3]; }],
    ["anchor object", m => { m.extensions.native_display.nodes[2].geometry.fixed_anchor = {x: 1, y: 2}; }],
    ["boolean anchor", m => { m.extensions.native_display.nodes[2].geometry.fixed_anchor = [true, 2]; }],
    ["string anchor", m => { m.extensions.native_display.nodes[2].geometry.fixed_anchor = ["1", 2]; }],
    ["text anchor", m => { const n = m.extensions.native_display.nodes[2]; n.kind = "text"; n.geometry = {x: 1, y: 2, text: "label", fixed_anchor: [1, 2]}; }],
    ["marker anchor", m => { const n = m.extensions.native_display.nodes[2]; n.kind = "markers"; n.geometry = {symbol: "circle", precision: 4, fixed_anchor: [1, 2]}; }],
    ["image anchor", m => { const n = m.extensions.native_display.nodes[2]; n.kind = "image"; n.geometry = {x: 1, y: 2, width: 4, height: 5, fixed_anchor: [1, 2]}; }],
    ["absent inherited clip", m => { delete m.extensions.native_display.nodes[1].attrs["clip-path"]; }],
    ["wrong layer clip", m => { m.layers[0].clip_id = "other"; }],
    ["null layer clip", m => { m.layers[0].clip_id = null; }],
    ["wrong plane", m => { m.layers[0].coordinate_space = "paper"; }],
  ]) {
    const fixture = await fixedFixture(change);
    await assert.rejects(runtime.validateManifest(fixture.manifest, fixture.manifestJson), undefined, name);
  }
  for (const invalid of [Infinity, NaN]) {
    const fixture = await fixedFixture();
    fixture.manifest.extensions.native_display.nodes[2].geometry.fixed_anchor[0] = invalid;
    await assert.rejects(runtime.validateManifest(fixture.manifest, fixture.manifestJson));
  }
  const fixture = await fixedFixture();
  fixture.manifest.extensions.native_display.nodes[2].geometry.fixed_anchor[0] += 1;
  await assert.rejects(runtime.validateManifest(fixture.manifest, fixture.manifestJson), /canonical|hash/);
});

test("image loader floor follows native display version", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  for (const version of [1, 4]) {
    for (const floor of ["1.6", "1.7"]) {
      const fixture = await fixedFixture(m => {
        m.minimum_loader_version = floor;
        const display = m.extensions.native_display;
        display.version = version;
        if (version === 1) delete display.paint_surface;
        const node = display.nodes[2];
        node.kind = "image";
        node.geometry = {x: 1, y: 2, width: 4, height: 5};
        Object.assign(m.layers[0], {
          kind: "image", required: true, interactive: false, interaction: "none",
          hover_fields: [], row_count: 100, coordinate_encoding: {},
        });
      });
      if (floor === (version === 4 ? "1.7" : "1.6")) {
        await runtime.validateManifest(fixture.manifest, fixture.manifestJson);
      } else {
        await assert.rejects(runtime.validateManifest(fixture.manifest, fixture.manifestJson), /image overlays require/);
      }
    }
  }
});

test("a genuine legacy loader rejects v4 before Arrow, even with a forged lower floor", async () => {
  const old = await readFile(new URL("./fixtures/starplot-scene-loader-1.4.js", import.meta.url), "utf8");
  const window = { crypto: webcrypto, TextEncoder, TextDecoder,
    atob: value => Buffer.from(value, "base64").toString("binary") };
  window.window = window;
  vm.runInContext(old, vm.createContext({ window, globalThis: window, TextEncoder, TextDecoder,
    URL, Uint8Array, setTimeout, clearTimeout }));
  for (const floor of ["1.7", "1.4"]) {
    const fixture = await fixedFixture(m => { m.minimum_loader_version = floor; });
    const source = new window.StarplotScene.InlineSceneSource({ ...fixture, layers: {} });
    let reads = 0;
    source.loadLayer = async () => { reads++; throw new Error("unexpected Arrow read"); };
    await assert.rejects(source.loadManifest(), /minimum loader|native display version|native display envelope/);
    assert.equal(reads, 0);
  }
});

test("new loader accepts a genuine business metadata manifest at both old and newer floors", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const fixture = JSON.parse(await readFile(new URL("./fixtures/business-metadata.json", import.meta.url)));
  for (const floor of ["1.5", "1.6", "1.7"]) {
    const manifest = structuredClone(fixture.manifest);
    manifest.minimum_loader_version = floor;
    await runtime.validateManifest(manifest, await bindManifestHash(manifest));
  }
});
