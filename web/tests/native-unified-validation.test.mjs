import test from "node:test";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
import { webcrypto } from "node:crypto";
import { assert, bindManifestHash, loadRuntime, sceneFixture } from "./test-helpers.mjs";

async function fixture(change = () => {}) {
  const f = await sceneFixture();
  f.manifest.minimum_loader_version = "1.4";
  f.manifest.extensions.native_display = {
    version: 3, paint_surface: "unified-leaf", definitions: {},
    nodes: [{ id: "root", parent: null, source_id: null, kind: "svg",
      matrix: [1, 0, 0, -1, 0, 10], attrs: {}, geometry: { width: 10, height: 10 }, layer: null },
    { id: "stars-node", parent: "root", source_id: "stars", kind: "markers",
      matrix: [1, 0, 0, -1, 0, 10], attrs: {}, geometry: { symbol: "circle", precision: 4 }, layer: "stars" }],
  };
  change(f.manifest);
  f.manifestJson = await bindManifestHash(f.manifest);
  return f;
}

test("native3 requires loader1.4 and an exact hash-bound mode envelope", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const good = await fixture();
  await runtime.validateManifest(good.manifest, good.manifestJson);
  for (const change of [
    m => { m.minimum_loader_version = "1.3"; },
    m => { delete m.extensions.native_display.paint_surface; },
    m => { m.extensions.native_display.paint_surface = null; },
    m => { m.extensions.native_display.paint_surface = "other"; },
    m => { m.extensions.native_display.version = 2; },
    m => { m.extensions.native_display.extra = 0; },
    m => { Object.defineProperty(m.extensions.native_display, "__proto__", { value: {}, enumerable: true }); },
  ]) {
    const bad = await fixture(change);
    await assert.rejects(runtime.validateManifest(bad.manifest, bad.manifestJson));
  }
  good.manifest.extensions.native_display.paint_surface = "other";
  await assert.rejects(runtime.validateManifest(good.manifest, good.manifestJson));
});

test("frozen genuine loader1.3 refuses native3 before Arrow, including a forged low floor", async () => {
  const old = await readFile(new URL("./fixtures/starplot-scene-loader-1.3.js", import.meta.url), "utf8");
  const { createHash } = await import("node:crypto");
  assert.equal(createHash("sha256").update(old).digest("hex"),
    "6274e4996ac2530c21acf2e2974b1bd199e6d668493a00830360ccc053d09efe");
  const window = { crypto: webcrypto, TextEncoder, TextDecoder,
    atob: value => Buffer.from(value, "base64").toString("binary") };
  window.window = window;
  const context = vm.createContext({ window, globalThis: window, TextEncoder, TextDecoder,
    URL, Uint8Array, setTimeout, clearTimeout });
  vm.runInContext(old, context);
  for (const floor of ["1.4", "1.3", "1.1"]) {
    const f = await fixture(m => { m.minimum_loader_version = floor; });
    const source = new window.StarplotScene.InlineSceneSource({ ...f, layers: {} });
    let fetched = 0;
    source.loadLayer = async () => { fetched++; throw new Error("must not fetch Arrow"); };
    await assert.rejects(source.loadManifest(), /minimum loader|native display envelope|native display version/);
    assert.equal(fetched, 0);
  }
});
