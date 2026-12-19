import test from "node:test";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
import { createHash, webcrypto } from "node:crypto";
import { Arrow, assert, bindManifestHash, loadRuntime, sha256 } from "./test-helpers.mjs";

const fixture = JSON.parse(await readFile(new URL("./fixtures/business-metadata.json", import.meta.url)));

test("ordinary layers avoid repeated parent serialization while typed checks remain active", async () => {
  const mixed = JSON.parse(await readFile(new URL("./fixtures/business-metadata-mixed.json", import.meta.url)));
  let parentSerializations = 0;
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"], {
    JSON: { parse: JSON.parse, stringify(value, ...args) {
      if (value === "business_metadata") parentSerializations++;
      return JSON.stringify(value, ...args);
    } },
  });
  const source = new runtime.InlineSceneSource(mixed);
  const manifest = await source.loadManifest();
  const declarations = manifest.extensions.business_metadata.layers;
  const ordinary = manifest.layers.find(layer => !Object.hasOwn(declarations, layer.id));
  const typed = manifest.layers.find(layer => Object.hasOwn(declarations, layer.id));
  assert.ok(ordinary && typed);
  parentSerializations = 0;
  const plainTable = await runtime.collectLayerTable(source, ordinary);
  assert.equal(plainTable.numRows, ordinary.row_count);
  assert.equal(parentSerializations, 0, "ordinary layer must not serialize its entire typed parent");
  await runtime.collectLayerTable(source, typed);
  assert.ok(parentSerializations >= 5, "typed layer must still authenticate every async boundary");
});

test("unsupported unvalidated typed SceneSource refuses explicitly before fetch or react", async () => {
  const runtime = await loadRuntime(["plotly-scene-adapter.js"]);
  let fetched = 0, reacted = 0;
  const source = { loadManifest: async () => fixture.manifest, loadLayer() { fetched++; } };
  await assert.rejects(runtime.renderScene({}, source, { Plotly: { react() { reacted++; }, restyle() {}, relayout() {} } }), /validated built-in SceneSource/);
  assert.equal(fetched, 0);
  assert.equal(reacted, 0);
});

test("normal Python export decodes typed nullable business columns", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  const source = new runtime.InlineSceneSource(fixture);
  const manifest = await source.loadManifest();
  const batches = [];
  for await (const batch of source.loadLayer(manifest.layers[0])) batches.push(batch);
  assert.equal(batches[0].getChild("id").get(0), 0n);
  assert.equal(batches[0].getChild("hip").get(0), null);
  assert.equal(batches[0].getChild("proper").get(0), null);
});

for (const value of ["tail\0", "left\0right", "\0\0", "", "💫𐐷"]) test(`declared nonnullable Utf8 admits lossless object storage: ${JSON.stringify(value)}`, async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  const layerId = fixture.manifest.layers[0].id;
  const original = Arrow.tableFromIPC(Buffer.from(fixture.layers[layerId], "base64"));
  const columns = Object.fromEntries(original.schema.fields.map(field => [field.name, original.getChild(field.name)]));
  columns.note = Arrow.vectorFromArray([value, "ordinary"], new Arrow.Utf8());
  const plain = Arrow.tableFromArrays(columns);
  const fields = plain.schema.fields.map(field => {
    const old = original.schema.fields.find(item => item.name === field.name);
    const metadata = new Map(old.metadata);
    if (field.name === "note") metadata.set("numpy_dtype", "|O");
    return new Arrow.Field(field.name, field.type, old.nullable, metadata);
  });
  const schema = new Arrow.Schema(fields, original.schema.metadata);
  const table = new Arrow.Table(schema, plain.batches.map(batch => new Arrow.RecordBatch(schema, batch.data)));
  const bytes = Arrow.tableToIPC(table, "stream");
  const manifest = structuredClone(fixture.manifest);
  manifest.layers[0].byte_length = bytes.length;
  manifest.layers[0].content_hash = await sha256(bytes);
  const manifestJson = await bindManifestHash(manifest);
  const source = new runtime.InlineSceneSource({ manifest, manifestJson, layers: { [layerId]: Buffer.from(bytes).toString("base64") } });
  await source.loadManifest();
  const decoded = await runtime.collectLayerTable(source, manifest.layers[0]);
  assert.equal(decoded.getChild("note").get(0), value);
  assert.equal(decoded.getChild("note").get(1), "ordinary");
  assert.equal(decoded.schema.fields.find(field => field.name === "note").nullable, false);
});

test("deleting an authenticated business extension refuses before Arrow read", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  const source = new runtime.InlineSceneSource(structuredClone(fixture));
  const manifest = await source.loadManifest();
  delete manifest.extensions.business_metadata;
  let reads = 0;
  source._readLayer = () => { reads++; throw new Error("unexpected Arrow read"); };
  await assert.rejects(async () => {
    for await (const batch of source.loadLayer(manifest.layers[0])) void batch;
  }, /authenticated parent manifest/);
  assert.equal(reads, 0);
});

test("old genuine 1.4 loader refuses metadata before any Arrow read", async () => {
  const old = await readFile(new URL("./fixtures/starplot-scene-loader-1.4.js", import.meta.url), "utf8");
  assert.equal(createHash("sha256").update(old).digest("hex"), "20c40a37c644cb21ddec78dd9edec4ad760e9c3c989248ece76ab49acc17b906");
  const window = { crypto: webcrypto, TextEncoder, TextDecoder, atob: value => Buffer.from(value, "base64").toString("binary") };
  window.window = window;
  vm.runInContext(old, vm.createContext({ window, globalThis: window, TextEncoder, TextDecoder, URL, Uint8Array, setTimeout, clearTimeout }));
  const source = new window.StarplotScene.InlineSceneSource(fixture);
  let reads = 0;
  source._readLayer = () => { reads++; throw new Error("must not read"); };
  await assert.rejects(source.loadManifest(), /minimum loader version 1.5 exceeds current loader 1.4/);
  assert.equal(reads, 0);
});

for (const phase of ["read", "hash", "reader-open", "collected-table", "manifest-hash", "layer-id"]) test(`business contract remains authenticated across async ${phase}`, async () => {
  let mutate = () => {};
  const crypto = { subtle: { async digest(...args) {
    const result = await webcrypto.subtle.digest(...args);
    if (phase === "hash" || phase === "manifest-hash") mutate();
    return result;
  } } };
  const arrow = { ...Arrow, RecordBatchReader: { async from(...args) {
    const reader = await Arrow.RecordBatchReader.from(...args);
    const open = reader.open.bind(reader);
    reader.open = async (...params) => {
      const result = await open(...params);
      if (phase === "reader-open") mutate();
      return result;
    };
    return reader;
  } } };
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"], { crypto, Arrow: arrow });
  const input = structuredClone(fixture);
  const source = new runtime.InlineSceneSource(input);
  if (phase === "manifest-hash") {
    mutate = () => { delete input.manifest.extensions.business_metadata; };
    await assert.rejects(source.loadManifest(), /authenticated|canonical/);
    return;
  }
  const manifest = await source.loadManifest();
  mutate = () => {
    if (phase === "layer-id") manifest.layers[0].id = "ordinary-layer";
    else delete manifest.extensions.business_metadata;
  };
  const read = source._readLayer.bind(source);
  source._readLayer = async (...args) => {
    const bytes = await read(...args);
    if (phase === "read" || phase === "layer-id") mutate();
    return bytes;
  };
  const collect = runtime.collectLayerTable;
  runtime.collectLayerTable = async (...args) => {
    const table = await collect(...args);
    if (phase === "collected-table") mutate();
    return table;
  };
  let paints = 0;
  await assert.rejects(runtime.renderScene({}, source, { Plotly: {
    react() { paints++; }, restyle() {}, relayout() {},
  } }), /authenticated parent manifest/);
  assert.equal(paints, 0);
});

for (const [label, change] of [
  ["floor", m => { m.minimum_loader_version = "1.4"; }],
  ["unknown layer", m => { m.extensions.business_metadata.layers.unknown = { fields: [] }; }],
  ["prototype key", m => { m.extensions.business_metadata.layers[m.layers[0].id].fields[0].name = "constructor"; }],
  ["geometry", m => { m.extensions.business_metadata.layers[m.layers[0].id].fields[0].name = "x"; }],
  ["map children", m => { m.extensions.business_metadata.layers[m.layers[0].id].fields.at(-1).keys.push("prototype"); }],
  ["undeclared field", m => { m.extensions.business_metadata.layers[m.layers[0].id].fields.pop(); }],
]) test(`loader rejects malicious business schema: ${label} before read`, async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  const manifest = structuredClone(fixture.manifest);
  change(manifest);
  const source = new runtime.InlineSceneSource({ ...fixture, manifest, manifestJson: await bindManifestHash(manifest) });
  let reads = 0;
  source._readLayer = () => { reads++; throw new Error("must not read"); };
  await assert.rejects(source.loadManifest(), /business/);
  assert.equal(reads, 0);
});

test("dense grid and sparse trace share exact detached values and inert text", async (t) => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  const source = new runtime.InlineSceneSource(structuredClone(fixture));
  const manifest = await source.loadManifest();
  const table = await runtime.collectLayerTable(source, manifest.layers[0]);
  const target = {};
  await runtime.renderScene(target, source, { Plotly: { react() {}, restyle() {}, relayout() {} } });
  const leaf = target._starplotNativePlan.leaves[0];
  const calls = [];
  const wrapped = new Proxy(table, { get(t, key) {
    if (key !== "getChild") return t[key];
    return name => {
      const vector = t.getChild(name);
      return new Proxy(vector, { get(v, prop) {
        if (prop === "get") return row => { calls.push([name, row]); return v.get(row); };
        const value = v[prop]; return typeof value === "function" ? value.bind(v) : value;
      } });
    };
  } });
  runtime.nativeDensePickTrace(leaf, wrapped, manifest);
  assert.deepEqual(calls, []);
  const firstStart = performance.now();
  const point = runtime._gridPickPoint(leaf.gridEntry, 0, 0, {}, {});
  const firstPickMs = performance.now() - firstStart;
  const row = Object.fromEntries(manifest.layers[0].hover_fields.map((name, i) => [name, point.customdata[i]]));
  assert.equal(row.id, 0);
  assert.equal(row.hip, null);
  assert.equal(row.hd, null);
  assert.equal(row.proper, null);
  assert.equal(row.mag, -26.7);
  assert.equal(row.source_row, 0);
  assert.equal(row.note, '<img src=x onerror="window.metadataExecuted=true">&');
  assert.ok(point.text.includes("&lt;img"));
  assert.ok(!point.text.includes("<img"));
  assert.equal(row.missing.hip, true);
  assert.equal(Object.getPrototypeOf(row.missing).constructor.name, "Object");
  assert.equal(Reflect.set(row.missing, "hip", false), false);
  const repeatStart = performance.now();
  const again = runtime._gridPickPoint(leaf.gridEntry, 0, 0, {}, {});
  const repeatPickMs = performance.now() - repeatStart;
  assert.equal(again.customdata[manifest.layers[0].hover_fields.indexOf("missing")].hip, true);
  assert.equal(calls.length, manifest.layers[0].hover_fields.length * 2);
  t.diagnostic(JSON.stringify({ scope: "nonquiet metadata-only row normalization, not P5", renderMetadataGets: 0, firstPickGets: manifest.layers[0].hover_fields.length, repeatPickGets: manifest.layers[0].hover_fields.length, firstPickMs, repeatPickMs }));
  const sparse = runtime.nativeMarkerTrace(leaf, table, manifest);
  assert.equal(sparse.customdata[0][manifest.layers[0].hover_fields.indexOf("id")], 0);
  assert.equal(sparse.customdata[0][manifest.layers[0].hover_fields.indexOf("note")], row.note);
  assert.ok(sparse.text[0].includes("&lt;img"));
  const sparseMap = sparse.customdata[1][manifest.layers[0].hover_fields.indexOf("missing")];
  assert.equal(Object.isFrozen(sparseMap), true);
  assert.equal(Reflect.set(sparseMap, "hd", false), false);
  assert.equal(Reflect.set(sparseMap, "injected", true), false);
  assert.equal(sparseMap.hd, true);
  assert.equal(Object.hasOwn(sparseMap, "injected"), false);
  const descriptors = manifest.extensions.business_metadata.layers[manifest.layers[0].id].fields;
  descriptors.find(field => field.name === "missing").kind = "string";
  descriptors.find(field => field.name === "missing").keys.pop();
  descriptors.find(field => field.name === "id").kind = "string";
  const afterSchemaMutation = runtime._gridPickPoint(leaf.gridEntry, 0, 0, {}, {});
  assert.equal(afterSchemaMutation.customdata[manifest.layers[0].hover_fields.indexOf("id")], 0);
  const retainedMap = afterSchemaMutation.customdata[manifest.layers[0].hover_fields.indexOf("missing")];
  assert.equal(Object.getPrototypeOf(retainedMap).constructor.name, "Object");
  assert.equal(Object.isFrozen(retainedMap), true);
  assert.equal(Object.hasOwn(retainedMap, "mag"), true);
});

for (const forgery of ["id-type", "id-null", "unsafe-id", "infinity", "struct-order", "struct-null", "struct-extra", "dropped-field", "no-extension", "nonnull-string-null", "numeric-object-dtype", "string-wrong-type", "string-short-unicode", "string-nul-unicode", "string-overwide-unicode"]) test(`loader rejects forged business Arrow: ${forgery}`, async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  const layerId = fixture.manifest.layers[0].id;
  const original = Arrow.tableFromIPC(Buffer.from(fixture.layers[layerId], "base64"));
  const columns = Object.fromEntries(original.schema.fields.map(field => [field.name, original.getChild(field.name)]));
  if (forgery === "dropped-field") delete columns.proper;
  if (forgery === "id-type") columns.id = Arrow.vectorFromArray([0, 7], new Arrow.Float64());
  if (forgery === "id-null") columns.id = Arrow.vectorFromArray([null, 7n], new Arrow.Int64());
  if (forgery === "unsafe-id") columns.id = Arrow.vectorFromArray([9007199254740992n, 7n], new Arrow.Int64());
  if (forgery === "infinity") columns.mag = Arrow.vectorFromArray([Infinity, null], new Arrow.Float64());
  if (forgery === "nonnull-string-null") columns.note = Arrow.vectorFromArray([null, "ordinary"], new Arrow.Utf8());
  if (forgery === "string-wrong-type") columns.note = Arrow.vectorFromArray([0n, 7n], new Arrow.Int64());
  if (forgery === "string-nul-unicode") columns.note = Arrow.vectorFromArray(["tail\0", "ordinary"], new Arrow.Utf8());
  if (forgery.startsWith("struct")) {
    let children = [...original.schema.fields.find(field => field.name === "missing").type.children];
    const values = [0, 1].map(row => ({ ...original.getChild("missing").get(row).toJSON() }));
    if (forgery === "struct-order") children.reverse();
    if (forgery === "struct-null") values[0].hip = null;
    if (forgery === "struct-extra") {
      children.push(new Arrow.Field("extra", new Arrow.Bool(), false));
      values.forEach(value => { value.extra = false; });
    }
    columns.missing = Arrow.vectorFromArray(values, new Arrow.Struct(children));
  }
  const plain = Arrow.tableFromArrays(columns);
  const fields = plain.schema.fields.map(field => {
    const old = original.schema.fields.find(item => item.name === field.name);
    const metadata = new Map(old.metadata);
    if ((["nonnull-string-null", "string-wrong-type"].includes(forgery) && field.name === "note") || (forgery === "numeric-object-dtype" && field.name === "id")) metadata.set("numpy_dtype", "|O");
    if (forgery === "string-short-unicode" && field.name === "note") metadata.set("numpy_dtype", "<U1");
    if (forgery === "string-nul-unicode" && field.name === "note") metadata.set("numpy_dtype", "<U64");
    if (forgery === "string-overwide-unicode" && field.name === "note") metadata.set("numpy_dtype", "<U65537");
    return new Arrow.Field(field.name, field.type, old.nullable, metadata);
  });
  const schema = new Arrow.Schema(fields, original.schema.metadata);
  const table = new Arrow.Table(schema, plain.batches.map(batch => new Arrow.RecordBatch(schema, batch.data)));
  const bytes = Arrow.tableToIPC(table, "stream");
  const manifest = structuredClone(fixture.manifest);
  manifest.layers[0].byte_length = bytes.length;
  manifest.layers[0].content_hash = await sha256(bytes);
  if (forgery === "no-extension") delete manifest.extensions.business_metadata;
  const manifestJson = await bindManifestHash(manifest);
  const source = new runtime.InlineSceneSource({ manifest, manifestJson, layers: { [layerId]: Buffer.from(bytes).toString("base64") } });
  const accepted = await source.loadManifest();
  await assert.rejects(async () => {
    for await (const batch of source.loadLayer(accepted.layers[0])) void batch;
  }, /business|Arrow schema/);
});
