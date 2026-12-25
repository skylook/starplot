import test from "node:test";
import { readFile } from "node:fs/promises";
import { Arrow, assert, bindManifestHash, loadRuntime, sceneFixture } from "./test-helpers.mjs";

const nativeFixture = JSON.parse(await readFile(new URL("./fixtures/native-unified-typed.json", import.meta.url)));
const turn = () => new Promise(resolve => setImmediate(resolve));

async function harness(mode, count = mode === "native" ? 14 : 19) {
  const runtime = await loadRuntime(["starplot-scene-loader.js", "plotly-scene-adapter.js"]);
  let manifest, base;
  if (mode === "native") {
    const fixture = structuredClone(nativeFixture);
    const ids = new Set(Array.from(runtime.preflightNativeManifest(fixture.manifest).leaves,
      leaf => leaf.layer.id).slice(0, count));
    fixture.manifest.layers = fixture.manifest.layers.filter(layer => ids.has(layer.id));
    fixture.manifest.extensions.native_display.nodes = fixture.manifest.extensions.native_display.nodes
      .filter(node => !node.layer || ids.has(node.layer));
    fixture.manifestJson = await bindManifestHash(fixture.manifest);
    manifest = fixture.manifest;
    base = new runtime.InlineSceneSource(fixture);
  } else {
    const fixture = await sceneFixture();
    manifest = fixture.manifest;
    // Deliberately separate input, acquisition priority and paint orders.
    manifest.layers = Array.from({ length: count }, (_, index) => ({ ...fixture.layer,
      id: `layer-${String(index).padStart(2, "0")}`, zorder: count - index,
      load_priority: index % 3, required: true,
    })).reverse();
    base = { async loadManifest() { return manifest; },
      async *loadLayer(layer) {
        const index = Number(layer.id.slice(6));
        yield* Arrow.tableFromArrays({ x: [index], y: [index], size: [1],
          color_index: new Uint8Array([0]), opacity: [1] }).batches;
      } };
  }
  const starts = [], completions = [], signals = [], pending = new Map();
  let active = 0, maxActive = 0, free = false;
  const source = {
    loadManifest: signal => base.loadManifest(signal),
    async *loadLayer(layer, request, signal) {
      starts.push(layer.id); signals.push(signal);
      active++; maxActive = Math.max(maxActive, active);
      try {
        // Hold the full collection open even after its Arrow batches arrive.
        yield* base.loadLayer(layer, request, signal);
        if (!free) await new Promise((resolve, reject) => pending.set(layer.id, { resolve, reject }));
        completions.push(layer.id);
      } finally { active--; pending.delete(layer.id); }
    },
  };
  const paints = [], target = {};
  const Plotly = { react(...args) { paints.push(args); }, restyle() {}, relayout() {} };
  const expectedStarts = mode === "native"
    ? Array.from(runtime.preflightNativeManifest(manifest).leaves, leaf => leaf.layer.id)
    : [...manifest.layers].sort((a, b) => a.load_priority - b.load_priority
      || a.zorder - b.zorder || a.id.localeCompare(b.id)).map(layer => layer.id);
  async function ready() {
    const deadline = Date.now() + 5000;
    do {
      await turn();
      if ((!count || starts.length) && pending.size === starts.length) return;
    } while (Date.now() < deadline);
    assert.fail("initial collections did not reach their release gates");
  }
  return { runtime, manifest, source, target, paints, starts, completions, signals, pending,
    expectedStarts, ready, get active() { return active; }, get maxActive() { return maxActive; },
    render: options => runtime.renderScene(target, source, { Plotly, ...options }),
    async releaseAll() {
      free = true;
      for (const gate of pending.values()) gate.resolve();
      await turn();
    },
  };
}

for (const mode of ["native", "generic"]) {
  test(`${mode} bounds full layer collections to eight and retains acquisition/paint order`, { timeout: 10000 }, async () => {
    const h = await harness(mode);
    const rendering = h.render();
    try {
      await h.ready();
      assert.equal(h.active, 8, `observed ${h.active} simultaneous full collections`);
      assert.equal(h.starts.length, 8);
      assert.equal(h.paints.length, 0, "no progressive paint before all collections settle");
      // Release each wave backwards, forcing completion to differ from source order.
      while (h.completions.length < h.expectedStarts.length) {
        for (const gate of [...h.pending.values()].reverse()) gate.resolve();
        await turn();
      }
      assert.equal(await rendering, h.target);
      assert.equal(h.maxActive, 8);
      assert.deepEqual(h.starts, h.expectedStarts);
      assert.equal(new Set(h.starts).size, h.expectedStarts.length);
      assert.notDeepEqual(h.completions, h.expectedStarts);
      assert.equal(h.paints.length, 1);
      if (mode === "native") {
        assert.deepEqual(Array.from(h.target._starplotNativePlan.leaves, leaf => leaf.layer.id), h.expectedStarts);
        // These distinct line geometries would fail native table validation if
        // completion order had replaced index order in the collected results.
        const lines = h.target._starplotNativePlan.leaves.filter(leaf => leaf.kind === "line");
        assert.ok(lines.length > 1);
        assert.notDeepEqual(lines[0].spec, lines[1].spec);
      } else {
        const expected = [...h.manifest.layers].sort((a, b) => a.zorder - b.zorder
          || a.id.localeCompare(b.id));
        assert.deepEqual(Array.from(h.paints[0][1], trace => trace.meta.starplot_layer_id), expected.map(layer => layer.id));
        assert.deepEqual(Array.from(h.paints[0][1], trace => trace.x[0]), expected.map(layer => Number(layer.id.slice(6))));
      }
    } finally { await h.releaseAll(); await rendering; }
  });

  for (const count of [0, 1, 5]) {
    test(`${mode} renders ${count} layers without duplicate collection or deadlock`, async () => {
      const h = await harness(mode, count);
      const rendering = h.render();
      await h.ready();
      assert.equal(h.active, count);
      await h.releaseAll();
      assert.equal(await rendering, h.target);
      assert.deepEqual(h.starts, h.expectedStarts);
      assert.equal(h.paints.length, 1);
    });
  }

  test(`${mode} abort stops queued starts and propagates the caller signal`, async () => {
    const h = await harness(mode);
    const controller = new AbortController();
    const reason = new Error("caller cancelled layer acquisition");
    const rendering = h.render({ signal: controller.signal });
    const rejected = assert.rejects(rendering, error => error === reason);
    await h.ready();
    controller.abort(reason);
    await h.releaseAll();
    await rejected;
    assert.equal(h.starts.length, 8);
    assert.ok(h.signals.every(signal => signal === controller.signal));
    assert.equal(h.paints.length, 0);
    assert.equal(h.active, 0);
    const before = h.starts.length;
    await assert.rejects(h.render({ signal: controller.signal }), error => error === reason);
    assert.equal(h.starts.length, before, "already-aborted render must not collect");
  });
}

test("native fatal rejection stops queued work and observes simultaneous active failures before paint", async () => {
  const h = await harness("native");
  const unhandled = [];
  const onUnhandled = error => unhandled.push(error);
  process.on("unhandledRejection", onUnhandled);
  const fatal = new Error("first fatal collection");
  const rendering = h.render();
  const rejected = assert.rejects(rendering, error => error === fatal);
  try {
    await h.ready();
    const gates = [...h.pending.values()];
    gates[0].reject(fatal);
    gates[1].reject(new Error("second active collection failed"));
    await turn();
    assert.equal(h.starts.length, 8);
    assert.equal(h.paints.length, 0);
    await h.releaseAll();
    await rejected;
    await turn();
    assert.equal(h.starts.length, 8);
    assert.equal(h.active, 0);
    assert.deepEqual(unhandled, []);
  } finally {
    await h.releaseAll(); await rejected;
    process.off("unhandledRejection", onUnhandled);
  }
});

for (const required of [false, true]) {
  test(`generic ${required ? "required" : "optional"} failure preserves other collections and existing paint/rejection contract`, async () => {
    const h = await harness("generic");
    const notices = [];
    const element = () => ({ style: {}, children: [], setAttribute() {}, addEventListener() {},
      appendChild(child) { this.children.push(child); }, replaceChildren() { this.children = []; } });
    h.target.ownerDocument = { getElementById() { return null; }, createElement: element,
      createTextNode: textContent => ({ textContent }) };
    h.target.parentNode = { appendChild(notice) { notices.push(notice); } };
    const first = h.manifest.layers.find(layer => layer.id === h.expectedStarts[0]);
    first.required = required;
    const failure = new Error("layer failed");
    const rendering = h.render();
    const finished = required ? assert.rejects(rendering, error => error === failure) : rendering;
    await h.ready();
    h.pending.get(first.id).reject(failure);
    await h.releaseAll();
    await finished;
    assert.deepEqual(h.starts, h.expectedStarts);
    assert.ok(h.maxActive <= 8);
    assert.equal(h.paints.length, 1, "generic required failure still paints safe completed layers before rejecting");
    assert.equal(notices.length, 1);
    assert.ok(notices[0].children[0].textContent.startsWith(required ? "Error: " : "Warning: "));
    const traces = h.paints[0][1];
    assert.equal(traces.filter(trace => trace.meta?.starplot_layer_id !== first.id && trace.visible !== false).length, h.expectedStarts.length - 1);
    assert.equal(h.completions.length, h.expectedStarts.length - 1);
  });
}
