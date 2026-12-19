import test from "node:test";
import { Arrow, assert, loadRuntime } from "./test-helpers.mjs";

const png = Uint8Array.from(Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64"));

test("reject unsupported native PNG payloads before rendering", async () => {
  const runtime = await loadRuntime(["plotly-scene-adapter.js"]);
  function decode(bytes) {
    const node = { id: "photo", matrix: [1,0,0,-1,2,82], geometry: {x: 0, y: 1, width: 40, height: 80} };
    const leaf = { node, kind: "image", layer: {row_count: bytes.length} };
    return runtime.nativeLeafData(leaf, Arrow.tableFromArrays({png:bytes}), {});
  }
  assert.throws(() => decode(png), /PNG dimensions or format/); // grayscale + alpha
  const rgb = png.slice();
  rgb[25] = 6;
  const huge = rgb.slice();
  huge[16] = 1;
  assert.throws(() => decode(huge), /PNG dimensions or format/);
  assert.throws(() => decode(rgb.slice(0,-1)), /PNG content/);
  assert.throws(() => decode(new Uint8Array(60)), /PNG header/);
  assert.throws(() => decode(new Float64Array(100)), /PNG byte column/);
});
