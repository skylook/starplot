import test from "node:test";
import { assert, loadRuntime } from "./test-helpers.mjs";

async function runtime() {
  return loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
}

function spec(count = 100_000) {
  return {
    rows: Uint32Array.from({length: count}, (_, i) => i),
    x: new Float64Array(count), y: new Float64Array(count),
    size: Float32Array.from({length: count}, (_, i) => i % 2 ? 0.45 : 0.72),
    colorIndex: Uint8Array.from({length: count}, (_, i) => i % 2),
    opacity: Float32Array.from({length: count}, (_, i) => i % 4 < 2 ? 1 : 0.6),
    palette: ["#fff", "#ebebeb"], attrs: {stroke: "#fff", "stroke-width": 0.36},
    fillOpacity: 0.8, precision: 4, symbol: "circle",
  };
}

test("atlas layout bounds styles, preserves row index and inherited fill opacity", async () => {
  const rt = await runtime(), s = spec();
  const atlas = rt._denseAtlasLayout(s, 2);
  assert.ok(atlas);
  assert.equal(atlas.styles.length, 4);
  assert.equal(atlas.styles[atlas.bins[0]].alpha, 0.8);
  assert.equal(atlas.styles[atlas.bins[1]].color, "#ebebeb");
  assert.ok(Math.abs(atlas.styles[atlas.bins[2]].alpha - 0.6) < 1e-6);
  assert.equal(atlas.bins[4], atlas.bins[0]);
  assert.equal(atlas.bytes, atlas.width * atlas.height * 4 + s.rows.length);
  assert.equal(rt._denseAtlasLayout(s, 1, atlas.width * atlas.height /* too small */), null);
  assert.equal(rt._denseAtlasLayout(s, 1.5), null);
  assert.equal(rt._denseAtlasLayout(spec(99999), 1), null);
  assert.equal(rt._denseAtlasLayout({...s, attrs: {...s.attrs, "stroke-dasharray": "1 1"}}, 1), null);
  assert.equal(rt._denseAtlasLayout({...s, palette: ["url(#gradient)", "#fff"]}, 1), null);
  const many = {...s, size: Float32Array.from({length: s.rows.length}, (_, i) => (i % 65 + 1) / 100)};
  assert.equal(rt._denseAtlasLayout(many, 1), null);
});

test("atlas compositor blends each row in source order and clears stale frames", async () => {
  const rt = await runtime();
  const source = new Uint8ClampedArray([128, 0, 0, 128, 0, 0, 128, 128]);
  const atlas = {phases: 1, dpr: 1, source, width: 2, bins: [0, 1],
    styles: [{tile: 1, offset: 0, pad: 0}, {tile: 1, offset: 1, pad: 0}]};
  const frame = {width: 2, height: 1, data: new Uint8ClampedArray(8)};
  const matrix = {a: 1, d: -1, e: 0, f: 0};
  const s = {rows: [0, 1], x: [0, 0], y: [0, 0]};
  rt._denseAtlasCompose(s, atlas, frame, matrix, 0, 0);
  assert.deepEqual(Array.from(frame.data), [85, 0, 170, 192, 0, 0, 0, 0]);
  rt._denseAtlasCompose(s, atlas, frame, {...matrix, e: 1}, 0, 0);
  assert.deepEqual(Array.from(frame.data), [0, 0, 0, 0, 85, 0, 170, 192]);
  rt._denseAtlasCompose(s, atlas, frame, {...matrix, e: -1}, 0, 0);
  assert.deepEqual(Array.from(frame.data), Array(8).fill(0));
});
