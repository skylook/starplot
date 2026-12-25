import test from "node:test";
import { Arrow, assert, bindManifestHash, loadRuntime, sceneFixture, sha256 } from "./test-helpers.mjs";

async function fixtureFor(vector, version = "1.2") {
  const length = vector.length;
  const fixture = await sceneFixture({
    x: new Float64Array(length), y: new Float64Array(length), size: vector,
    color_index: new Uint8Array(length), opacity: new Float32Array(length).fill(1),
  });
  const original = Arrow.tableFromIPC(fixture.bytes);
  const fields = original.schema.fields.map((field) => field.name === "size"
    ? new Arrow.Field(field.name, field.type, field.nullable, new Map([["numpy_dtype", "<f4"]])) : field);
  const schema = new Arrow.Schema(fields, original.schema.metadata);
  const table = new Arrow.Table(schema, original.batches.map((batch) => new Arrow.RecordBatch(schema, batch.data)));
  fixture.bytes = Arrow.tableToIPC(table, "stream");
  fixture.layer.byte_length = fixture.bytes.length;
  fixture.layer.content_hash = await sha256(fixture.bytes);
  fixture.manifest.minimum_loader_version = version;
  fixture.manifestJson = await bindManifestHash(fixture.manifest);
  return fixture;
}

async function readFixture(runtime, fixture) {
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: { stars: Buffer.from(fixture.bytes).toString("base64") },
  });
  const batches = [];
  // Deliberately do not call loadManifest first: version checks must not
  // depend on a caller having remembered a separate initialization step.
  for await (const batch of source.loadLayer(fixture.layer)) batches.push(batch);
  return new Arrow.Table(batches);
}

function rawDictionary(indices, values, indexType = new Arrow.Int8()) {
  return new Arrow.Vector([Arrow.makeData({
    type: new Arrow.Dictionary(new Arrow.Float32(), indexType), data: indices,
    dictionary: Arrow.vectorFromArray(new Float32Array(values)), length: indices.length,
  })]);
}

function leafSpec(runtime, table) {
  const layer = { id: "stars", style: { palette_id: "white" } };
  return runtime.nativeLeafData({ kind: "markers", plane: "data",
    node: { id: "markers", geometry: { dense: true } }, layer, effective: {},
  }, table, { palettes: [{ id: "white", colors: ["#fff"] }] });
}

test("loader accepts lossless Float32 style dictionaries at capability 1.2", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  for (const indices of [new Arrow.Int8(), new Arrow.Int16()]) {
    const values = [0, -0, 0.5, 1];
    // Arrow's JS builder keys a Map by JS numbers, merging +0 and -0.
    // Construct the exact wire dictionary emitted by PyArrow instead.
    const vector = new Arrow.Vector([Arrow.makeData({
      type: new Arrow.Dictionary(new Arrow.Float32(), indices),
      data: String(indices) === "Int8" ? new Int8Array([0, 1, 2, 3]) : new Int16Array([0, 1, 2, 3]),
      dictionary: Arrow.vectorFromArray(new Float32Array(values)), length: values.length,
    })]);
    const fixture = await fixtureFor(vector);
    const table = await readFixture(runtime, fixture);
    const layer = fixture.layer;
    layer.style = { palette_id: "white" };
    const leaf = { kind: "markers", plane: "data", node: { id: "markers", geometry: { dense: true } }, layer, effective: {} };
    // A boxed dictionary toArray() intermediate is forbidden, even though
    // Apache Arrow itself exposes that slower convenience API.
    const originalGet = table.getChild.bind(table);
    table.getChild = (name) => {
      const child = originalGet(name);
      if (name === "size") child.toArray = () => { throw new Error("boxed dictionary expansion"); };
      return child;
    };
    const spec = runtime.nativeLeafData(leaf, table, { palettes: [{ id: "white", colors: ["#fff"] }] });
    assert.ok(spec.size instanceof Float32Array);
    assert.deepEqual(Array.from(spec.size), values);
    assert.equal(Object.is(spec.size[1], -0), true);
  }
});

test("numeric dictionary payload falsely declared as old capability is rejected", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const vector = Arrow.vectorFromArray([1, 2], new Arrow.Dictionary(new Arrow.Float32(), new Arrow.Int8()));
  for (const version of ["1.0", "1.1"]) {
    await assert.rejects(readFixture(runtime, await fixtureFor(vector, version)), /minimum loader version 1.2/);
  }
});

test("unrelated 1.2 parent cannot lend capability to a foreign same-id numeric layer", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const vector = Arrow.vectorFromArray([1, 2], new Arrow.Dictionary(new Arrow.Float32(), new Arrow.Int8()));
  const foreign = await fixtureFor(vector, "1.0");
  const parent = await sceneFixture();
  parent.manifest.minimum_loader_version = "1.2";
  parent.manifestJson = await bindManifestHash(parent.manifest);
  assert.equal(foreign.layer.id, parent.layer.id);
  assert.notEqual(foreign.layer.content_hash, parent.layer.content_hash);
  for (const request of [undefined, { x_min: 0 }]) {
    const source = new runtime.InlineSceneSource({
      manifest: parent.manifest, manifestJson: parent.manifestJson,
      layers: { stars: Buffer.from(foreign.bytes).toString("base64") },
    });
    await assert.rejects(async () => {
      for await (const _batch of source.loadLayer(foreign.layer, request)) { /* consume */ }
    }, /parent manifest layer contract/);
  }
});

test("numeric loading binds the entire supplied wire descriptor, not just its hash", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const fixture = await fixtureFor(rawDictionary(new Int8Array([0, 1]), [1, 2]));
  for (const change of [
    { group_id: "foreign" }, { load_priority: fixture.layer.load_priority + 1 },
    { data_source: { ...fixture.layer.data_source, uri: "foreign.arrow" } },
    { interactive: true, interaction: "hover", hover_fields: ["size"] },
  ]) {
    const source = new runtime.InlineSceneSource({
      manifest: fixture.manifest, manifestJson: fixture.manifestJson,
      layers: { stars: Buffer.from(fixture.bytes).toString("base64") },
    });
    await assert.rejects(async () => {
      for await (const _batch of source.loadLayer({ ...fixture.layer, ...change })) { /* consume */ }
    }, /parent manifest layer contract/);
  }
});

test("bound numeric parent descriptor still accepts a genuine viewport subset", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const parent = await fixtureFor(rawDictionary(new Int8Array([0, 1, 0, 1]), [1, 2]));
  const subset = await fixtureFor(rawDictionary(new Int8Array([1]), [1, 2]));
  assert.notEqual(parent.layer.content_hash, subset.layer.content_hash);
  const source = new runtime.InlineSceneSource({
    manifest: parent.manifest, manifestJson: parent.manifestJson,
    layers: { stars: Buffer.from(subset.bytes).toString("base64") },
  });
  // Wire descriptor equivalence, not reference identity or property order.
  const descriptor = Object.fromEntries(Object.entries(parent.layer).reverse());
  const batches = [];
  for await (const batch of source.loadLayer(descriptor, { x_min: 0 })) batches.push(batch);
  assert.equal(batches.length, 1);
  assert.equal(batches[0].numRows, 1);
  assert.equal(batches[0].getChild("size").get(0), 2);
});

test("mutating a cached parent cannot upgrade its hash-validated capability", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const fixture = await fixtureFor(rawDictionary(new Int8Array([0, 1]), [1, 2]), "1.0");
  const source = new runtime.InlineSceneSource({
    manifest: fixture.manifest, manifestJson: fixture.manifestJson,
    layers: { stars: Buffer.from(fixture.bytes).toString("base64") },
  });
  const cached = await source.loadManifest();
  cached.minimum_loader_version = "1.2";
  await assert.rejects(async () => {
    for await (const _batch of source.loadLayer(fixture.layer)) { /* consume */ }
  }, /parent manifest.*contract/);
});

test("numeric dictionaries reject unsupported value/index types and nulls", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  for (const vector of [
    Arrow.vectorFromArray([1, 2], new Arrow.Dictionary(new Arrow.Float64(), new Arrow.Int8())),
    Arrow.vectorFromArray([1, 2], new Arrow.Dictionary(new Arrow.Float32(), new Arrow.Int32())),
    Arrow.vectorFromArray([1, null], new Arrow.Dictionary(new Arrow.Float32(), new Arrow.Int8())),
  ]) {
    await assert.rejects(readFixture(runtime, await fixtureFor(vector)), /type|numeric|null/);
  }
});

test("numeric style expansion preserves sliced offsets and multiple batches", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  const fixture = await fixtureFor(rawDictionary(new Int8Array([0, 1, 2, 3]), [0, -0, 0.5, 1]));
  const table = await readFixture(runtime, fixture);
  const sliced = new Arrow.Table([
    table.batches[0].slice(1, 3), table.batches[0].slice(0, 2),
  ]);
  const spec = leafSpec(runtime, sliced);
  assert.ok(spec.size instanceof Float32Array);
  assert.deepEqual(Array.from(spec.size), [-0, 0.5, 0, -0]);
});

test("numeric dictionaries fail closed on malformed indices and nonfinite values", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  for (const vector of [
    rawDictionary(new Int8Array([-1, 0]), [1, 2]),
    rawDictionary(new Int8Array([0, 2]), [1, 2]),
    rawDictionary(new Int8Array([0, 1]), [Infinity, 2]),
  ]) {
    await assert.rejects(readFixture(runtime, await fixtureFor(vector)), /invalid index|nonfinite/);
    const table = Arrow.tableFromArrays({ x: new Float64Array(2), y: new Float64Array(2),
      size: vector, color_index: new Uint8Array(2), opacity: new Float32Array([1, 1]) });
    assert.throws(() => leafSpec(runtime, table), /invalid index or value/);
  }
});

test("numeric dictionary rejects a null dictionary value, even without index nulls", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const vector = new Arrow.Vector([Arrow.makeData({
    type: new Arrow.Dictionary(new Arrow.Float32(), new Arrow.Int8()),
    data: new Int8Array([0, 1]), length: 2,
    dictionary: Arrow.vectorFromArray([null, 1], new Arrow.Float32()),
  })]);
  await assert.rejects(readFixture(runtime, await fixtureFor(vector)), /cannot contain nulls/);
});

async function magnitudeFixtureFor(vector, version = "1.2") {
  const fixture = await sceneFixture({
    x: new Float64Array(vector.length), y: new Float64Array(vector.length),
    size: new Float32Array(vector.length).fill(4), color_index: new Uint8Array(vector.length),
    opacity: new Float32Array(vector.length).fill(1), magnitude: vector,
  });
  const original = Arrow.tableFromIPC(fixture.bytes);
  const fields = original.schema.fields.map((field) => field.name === "magnitude"
    ? new Arrow.Field(field.name, field.type, field.nullable, new Map([["numpy_dtype", "<f8"]])) : field);
  const schema = new Arrow.Schema(fields, original.schema.metadata);
  const table = new Arrow.Table(schema, original.batches.map((batch) => new Arrow.RecordBatch(schema, batch.data)));
  fixture.bytes = Arrow.tableToIPC(table, "stream");
  fixture.layer.byte_length = fixture.bytes.length;
  fixture.layer.content_hash = await sha256(fixture.bytes);
  fixture.manifest.minimum_loader_version = version;
  fixture.manifestJson = await bindManifestHash(fixture.manifest);
  return fixture;
}

test("loader accepts lossless Float64 magnitude dictionaries at capability 1.2", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  for (const indices of [new Arrow.Int8(), new Arrow.Int16()]) {
    const values = [-1.46, 4.5, 9.45];
    const vector = new Arrow.Vector([Arrow.makeData({
      type: new Arrow.Dictionary(new Arrow.Float64(), indices),
      data: String(indices) === "Int8" ? new Int8Array([0, 1, 2, 1]) : new Int16Array([0, 1, 2, 1]),
      dictionary: Arrow.vectorFromArray(new Float64Array(values)), length: 4,
    })]);
    const fixture = await magnitudeFixtureFor(vector);
    const table = await readFixture(runtime, fixture);
    const magnitude = table.getChild("magnitude");
    assert.deepEqual(
      Array.from({ length: magnitude.length }, (_, row) => magnitude.get(row)),
      [-1.46, 4.5, 9.45, 4.5],
    );
  }
});

test("magnitude dictionary requires capability 1.2 and a Float64 dictionary", async () => {
  const runtime = await loadRuntime(["starplot-scene-loader.js"]);
  const vector = new Arrow.Vector([Arrow.makeData({
    type: new Arrow.Dictionary(new Arrow.Float64(), new Arrow.Int8()),
    data: new Int8Array([0, 1]), length: 2,
    dictionary: Arrow.vectorFromArray(new Float64Array([1.5, 2.5])),
  })]);
  for (const version of ["1.0", "1.1"]) {
    await assert.rejects(readFixture(runtime, await magnitudeFixtureFor(vector, version)), /minimum loader version 1.2/);
  }
  const wrongWidth = new Arrow.Vector([Arrow.makeData({
    type: new Arrow.Dictionary(new Arrow.Float32(), new Arrow.Int8()),
    data: new Int8Array([0, 1]), length: 2,
    dictionary: Arrow.vectorFromArray(new Float32Array([1.5, 2.5])),
  })]);
  await assert.rejects(readFixture(runtime, await magnitudeFixtureFor(wrongWidth)), /does not match NumPy dtype|expected/);
  const nulls = new Arrow.Vector([Arrow.makeData({
    type: new Arrow.Dictionary(new Arrow.Float64(), new Arrow.Int8()),
    data: new Int8Array([0, 1]), length: 2,
    dictionary: Arrow.vectorFromArray([null, 2.5], new Arrow.Float64()),
  })]);
  await assert.rejects(readFixture(runtime, await magnitudeFixtureFor(nulls)), /cannot contain nulls/);
});
