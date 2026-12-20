(function (global) {
  "use strict";

  const CURRENT_LOADER_VERSION = [1, 7];
  const VALIDATED_MANIFEST_CONTRACTS = new WeakMap();
  const HASH_PATTERN = /^sha256:[0-9a-f]{64}$/;
  const STREAM_PREFIX = [255, 255, 255, 255];
  const STREAM_EOS = [255, 255, 255, 255, 0, 0, 0, 0];
  const DEFAULT_LOADER_LIMITS = Object.freeze({
    max_manifest_bytes: 4 * 1024 * 1024,
    max_layer_bytes: 512 * 1024 * 1024,
    max_layer_rows: 10_000_000,
    max_string_bytes: 64 * 1024,
    max_geometry_depth: 8,
  });
  const SCENE_FIELDS = ["schema_version", "scene_id", "content_hash", "minimum_loader_version", "viewport", "coordinate_spaces", "clips", "styles", "palettes", "layers", "capabilities", "extensions"];
  const LAYER_FIELDS = ["id", "kind", "group_id", "required", "zorder", "load_priority", "coordinate_space", "clip_id", "style_id", "interactive", "interaction", "hover_fields", "row_count", "byte_length", "content_hash", "coordinate_encoding", "data_source"];
  const NATIVE_NODE_FIELDS = ["id", "parent", "source_id", "kind", "matrix", "attrs", "geometry", "layer"];
  const NATIVE_GEOMETRY = Object.freeze({
    svg: ["width", "height"], group: [], line: ["x1", "y1", "x2", "y2"],
    polyline: ["points"], polygon: ["points"], rect: ["x", "y", "width", "height"],
    circle: ["cx", "cy", "r"], ellipse: ["cx", "cy", "rx", "ry"],
    text: ["x", "y", "text"], markers: ["symbol", "precision"],
    image: ["x", "y", "width", "height"],
  });
  const FIXED_GLYPH_KINDS = new Set(["line", "polyline", "polygon", "rect", "circle", "ellipse"]);
  const NATIVE_SYMBOLS = new Set(["plus", "circle", "square", "star", "diamond", "triangle", "circle_cross", "circle_crosshair", "circle_line", "comet", "star_4", "star_8", "ellipse", "satellite"]);
  const NATIVE_NUMERIC_ATTRS = new Set(["opacity", "fill-opacity", "stroke-opacity", "stroke-width", "font-size", "stroke-miterlimit", "pathLength", "letter-spacing"]);
  const NATIVE_TEXT_ATTRS = new Set(["font-family", "font-weight", "font-style", "text-anchor", "dominant-baseline", "alignment-baseline", "stroke-linecap", "stroke-linejoin", "fill-rule", "paint-order", "stroke-dasharray"]);
  // Digit-leading ids are legal in SVG/HTML5 and the native canvas emits them
  // (gradient_hash), so the grammar accepts them rather than failing closed.
  const NATIVE_ID = /^[A-Za-z0-9_][A-Za-z0-9_.:-]*$/;
  const NATIVE_REF = /^url\(#([A-Za-z0-9_][A-Za-z0-9_.:-]*)\)$/;
  const NATIVE_NAMED_COLORS = new Set(["black", "white", "red", "green", "blue", "yellow", "cyan", "magenta", "gray", "grey", "orange", "purple", "brown", "pink", "lime", "navy", "teal", "silver", "maroon", "olive", "aqua", "fuchsia", "transparent", "rebeccapurple"]);
  const PROTOTYPE_KEYS = new Set(["__proto__", "constructor", "prototype"]);
  const CANONICAL_COLUMNS = Object.freeze({
    scatter: ["x", "y", "size", "color_index", "opacity", "symbol_index", "object_id", "name", "magnitude", "ra", "dec"],
    line: ["path_id", "vertex_index", "x", "y", "style_id", "object_id"],
    line_collection: ["path_id", "vertex_index", "x", "y", "style_id", "object_id"],
    polygon: ["polygon_id", "ring_id", "vertex_index", "x", "y"],
    text: ["x", "y", "text", "rotation", "x_offset", "y_offset", "style_id", "object_id"],
    gradient: [],
    info_table: ["column", "value", "width", "object_id"],
    image: ["png"],
  });
  const REQUIRED_COLUMNS = Object.freeze({
    scatter: ["x", "y", "size", "color_index", "opacity"],
    line: ["path_id", "vertex_index", "x", "y"],
    line_collection: ["path_id", "vertex_index", "x", "y"],
    polygon: ["polygon_id", "ring_id", "vertex_index", "x", "y"],
    text: ["x", "y", "text", "rotation", "x_offset", "y_offset", "style_id"],
    gradient: [],
    info_table: ["column", "value", "width"],
    image: ["png"],
  });
  const FIELD_TYPES = Object.freeze({
    size: ["Float32"], color_index: ["Uint8", "Uint16"], opacity: ["Float32"],
    symbol_index: ["Uint8"], magnitude: ["Float64"], ra: ["Float64"], dec: ["Float64"],
    path_id: ["Uint32"], vertex_index: ["Uint32"], style_id: ["Uint16"],
    polygon_id: ["Uint32"], ring_id: ["Uint32"], rotation: ["Float32"],
    x_offset: ["Float32"], y_offset: ["Float32"], width: ["Float32"],
    object_id: ["Utf8", "dictionary-utf8"],
    name: ["dictionary-utf8"], text: ["dictionary-utf8"],
    column: ["dictionary-utf8"], value: ["dictionary-utf8"],
  });

  const BUSINESS_GEOMETRY = new Set("x y size color_index opacity symbol_index path_id polygon_id ring_id vertex_index style_id rotation x_offset y_offset width".split(" "));

  function businessIdentifier(value) {
    if (typeof value !== "string" || !/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(value) || PROTOTYPE_KEYS.has(value)) throw new Error("business metadata requires safe identifiers");
  }

  function validateBusinessMetadata(manifest) {
    const extension = manifest.extensions.business_metadata;
    if (extension === undefined) return;
    if (!isPlainObject(extension)) throw new Error("business metadata must be an object");
    requireExactFields(extension, ["version", "layers"], "business metadata");
    if (extension.version !== 1 || !isPlainObject(extension.layers) || !Object.keys(extension.layers).length || !["1.5", "1.6", "1.7"].includes(manifest.minimum_loader_version)) throw new Error("business metadata requires version 1 and minimum loader 1.5");
    const known = new Map(manifest.layers.map(layer => [layer.id, layer]));
    for (const [id, schema] of Object.entries(extension.layers)) {
      const layer = known.get(id);
      if (!layer || layer.kind !== "scatter" || !isPlainObject(schema)) throw new Error("business metadata references unknown/unsupported layer");
      requireExactFields(schema, ["fields"], "business schema");
      if (!Array.isArray(schema.fields) || !schema.fields.length || schema.fields.length > 32) throw new Error("business schema requires 1..32 fields");
      const names = new Set();
      let maps = 0;
      for (const field of schema.fields) {
        if (!isPlainObject(field)) throw new Error("business field must be plain");
        requireExactFields(field, field.kind === "boolean-map" ? ["name", "kind", "keys"] : ["name", "kind", "nullable"], "business field");
        businessIdentifier(field.name);
        if (names.has(field.name) || BUSINESS_GEOMETRY.has(field.name)) throw new Error("duplicate/colliding business field");
        names.add(field.name);
        if (field.kind === "boolean-map") {
          maps += 1;
          if (maps > 1 || !Array.isArray(field.keys) || !field.keys.length || field.keys.length > 32 || new Set(field.keys).size !== field.keys.length) throw new Error("invalid boolean-map keys");
          field.keys.forEach(businessIdentifier);
        } else if (!["number", "safe-integer", "string", "boolean"].includes(field.kind) || typeof field.nullable !== "boolean") throw new Error("invalid business kind/nullability");
        if ((["ra", "dec", "magnitude"].includes(field.name) && field.kind !== "number") || (["object_id", "name", "type", "bayer", "constellation", "dso_type"].includes(field.name) && field.kind !== "string")) throw new Error("incompatible canonical business type");
      }
      if (names.size !== layer.hover_fields.length || layer.hover_fields.some(name => !names.has(name))) throw new Error("business fields must exactly match hover_fields");
    }
  }

  function businessFields(manifest, layer) {
    return manifest && manifest.extensions.business_metadata?.layers[layer.id]?.fields || [];
  }

  function typesForNumpyDtype(dtype) {
    if (typeof dtype !== "string") return null;
    if (/^[<>=|]?[USO][0-9]*$/.test(dtype)) {
      return ["Utf8", "Dictionary<Int32, Utf8>"];
    }
    const match = /^[<>=|]?([biuf])(1|2|4|8)$/.exec(dtype);
    if (!match) return null;
    const [, kind, bytes] = match;
    if (kind === "b" && bytes === "1") return ["Bool"];
    const bits = Number(bytes) * 8;
    if (kind === "i") return [`Int${bits}`];
    if (kind === "u") return [`Uint${bits}`];
    if (kind === "f" && [16, 32, 64].includes(bits)) return [`Float${bits}`];
    return null;
  }

  function arrow() {
    const value = global.Arrow;
    if (!value || !value.RecordBatchReader || !value.Table) {
      throw new Error("Apache Arrow JS 21.1 must be loaded before Starplot Scene");
    }
    return value;
  }

  function parseVersion(value, name) {
    const match = /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$/.exec(value);
    if (!match) throw new Error(`${name} must use major.minor syntax`);
    return [Number(match[1]), Number(match[2])];
  }

  function requireExactFields(value, expected, name) {
    const allowed = new Set(expected);
    const missing = expected.filter((field) => !Object.prototype.hasOwnProperty.call(value, field));
    const extra = Object.keys(value).filter((field) => !allowed.has(field));
    if (missing.length || extra.length) throw new Error(`${name} has missing or extra fields`);
  }

  function isPlainObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  function loaderLimits(value) {
    const limits = { ...DEFAULT_LOADER_LIMITS, ...(value || {}) };
    for (const [name, limit] of Object.entries(limits)) {
      if (!Number.isSafeInteger(limit) || limit <= 0) throw new Error(`invalid loader limit ${name}`);
    }
    return Object.freeze(limits);
  }

  function utf8Length(value) { return new TextEncoder().encode(value).byteLength; }

  function validateJsonLimits(value, limits, depth = 0) {
    if (depth > limits.max_geometry_depth) throw new Error("Scene manifest exceeds the configured geometry depth");
    if (typeof value === "string") {
      if (utf8Length(value) > limits.max_string_bytes) throw new Error("Scene manifest contains a string exceeding the configured byte limit");
      return;
    }
    if (typeof value === "number" && !Number.isFinite(value)) throw new Error("Scene manifest contains non-finite numeric bounds");
    if (Array.isArray(value)) value.forEach((item) => validateJsonLimits(item, limits, depth + 1));
    else if (isPlainObject(value)) Object.entries(value).forEach(([key, item]) => {
      validateJsonLimits(key, limits, depth + 1); validateJsonLimits(item, limits, depth + 1);
    });
  }

  function validateLayerLimits(layer, limits) {
    if (layer.byte_length > limits.max_layer_bytes) throw new Error(`layer ${layer.id} exceeds the configured byte limit`);
    if (layer.row_count > limits.max_layer_rows) throw new Error(`layer ${layer.id} exceeds the configured row limit`);
  }

  function nativeNumber(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) throw new Error("native display numbers must be finite");
  }

  function nativePoints(points) {
    if (!Array.isArray(points)) throw new Error("native points must be an array");
    for (const point of points) {
      if (!Array.isArray(point) || point.length !== 2) throw new Error("native point must have two numbers");
      point.forEach(nativeNumber);
    }
  }

  function nativeColor(value) {
    if (typeof value !== "string") throw new Error("unsafe or unsupported native paint color");
    if (NATIVE_NAMED_COLORS.has(value.toLowerCase()) || /^(?:#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8})$/.test(value)) return;
    const rgb = /^rgba?\(\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)(?:\s*,\s*([0-9]+(?:\.[0-9]+)?))?\s*\)$/.exec(value);
    if (rgb && (rgb[4] === undefined) === value.startsWith("rgb(")
      && rgb.slice(1, 4).every((channel) => Number(channel) <= 255)
      && (rgb[4] === undefined || Number(rgb[4]) <= 1)) return;
    throw new Error("unsafe or unsupported native paint color");
  }

  function validateNativeAttrs(attrs, definitions) {
    if (!isPlainObject(attrs)) throw new Error("native attributes must be an object");
    for (const [key, value] of Object.entries(attrs)) {
      if (NATIVE_NUMERIC_ATTRS.has(key)) {
        nativeNumber(value);
        if (key.includes("opacity") && (value < 0 || value > 1)) throw new Error("native opacity is out of range");
      } else if (key === "fill" || key === "stroke" || key === "clip-path") {
        if (typeof value !== "string") throw new Error("native paint must be text");
        const ref = NATIVE_REF.exec(value);
        if (ref) {
          const definition = Object.prototype.hasOwnProperty.call(definitions, ref[1]) && definitions[ref[1]];
          if (!definition) throw new Error("unknown native definition reference");
          if ((definition.kind === "clip") !== (key === "clip-path")) throw new Error("native paint/clip reference has wrong kind");
        } else if (key === "clip-path") throw new Error("native clip requires local reference");
        else if (value !== "none") nativeColor(value);
      } else if (NATIVE_TEXT_ATTRS.has(key)) {
        if (!(typeof value === "string" || Number.isSafeInteger(value)) || /[<>;{}\\]/.test(String(value))) throw new Error("unsafe native text attribute");
      } else throw new Error(`unsupported native attribute ${key}`);
    }
  }

  function validateNativeGeometry(kind, geometry, version) {
    if (!isPlainObject(geometry)) throw new Error("native geometry must be an object");
    // pick_only marks identity-carrying marker batches that paint nothing;
    // dense marks batches that paint through the leaf plane regardless of row
    // count.  Both are optional markers fields and may only be true.
    const expected = kind === "markers"
      ? [...NATIVE_GEOMETRY[kind], "pick_only", "dense"]
          .filter((key) => NATIVE_GEOMETRY[kind].includes(key) || geometry[key] === true)
      : [...NATIVE_GEOMETRY[kind], ...([2, 3, 4].includes(version) && kind === "text"
          && Object.hasOwn(geometry, "attachment") ? ["attachment"] : []),
        ...(version === 4 && FIXED_GLYPH_KINDS.has(kind)
          && Object.hasOwn(geometry, "fixed_anchor") ? ["fixed_anchor"] : [])];
    requireExactFields(geometry, expected, "native geometry");
    for (const [key, value] of Object.entries(geometry)) {
      if (key === "attachment") {
        if (!isPlainObject(value)) throw new Error("invalid native text attachment");
        requireExactFields(value, ["kind", "anchor"], "native text attachment");
        if (value.kind !== "data") throw new Error("invalid native text attachment kind");
        nativePoints([value.anchor]);
      }
      else if (key === "fixed_anchor") nativePoints([value]);
      else if (key === "points") nativePoints(value);
      else if (key === "pick_only" || key === "dense") { if (value !== true) throw new Error(`native ${key} flag must be true`); }
      else if (key === "symbol") { if (!NATIVE_SYMBOLS.has(value)) throw new Error("unknown native marker symbol"); }
      else if (key === "text") { if (typeof value !== "string") throw new Error("native text must be a string"); }
      else {
        nativeNumber(value);
        if (["width", "height", "r", "rx", "ry"].includes(key) && value < 0) throw new Error("native geometry size must be nonnegative");
        if (key === "precision" && (!Number.isInteger(value) || value < 0 || value > 16)) throw new Error("invalid native precision");
      }
    }
  }

  function validateNativeDisplay(display, layers) {
    if (!isPlainObject(display)) throw new Error("invalid native display envelope");
    if (![1, 2, 3, 4].includes(display.version) || !Number.isInteger(display.version)) throw new Error("unsupported native display version");
    requireExactFields(display, ["version", "nodes", "definitions",
      ...([3, 4].includes(display.version) ? ["paint_surface"] : [])], "native display envelope");
    if (display.version === 3 && display.paint_surface !== "unified-leaf") throw new Error("unsupported native paint surface");
    if (display.version === 4 && !["classic", "unified-leaf"].includes(display.paint_surface)) throw new Error("unsupported native paint surface");
    if (!isPlainObject(display.definitions) || !Array.isArray(display.nodes)) throw new Error("invalid native display definitions or nodes");
    for (const [id, definition] of Object.entries(display.definitions)) {
      if (!NATIVE_ID.test(id) || PROTOTYPE_KEYS.has(id) || !isPlainObject(definition)) throw new Error("invalid native definition id");
      requireExactFields(definition, ["kind", "geometry"], "native definition");
      const expected = definition.kind === "clip" ? ["points"]
        : definition.kind === "linearGradient" ? ["x1", "y1", "x2", "y2", "stops"]
          : definition.kind === "radialGradient" ? ["cx", "cy", "r", "stops"] : null;
      if (!expected || !isPlainObject(definition.geometry)) throw new Error("invalid native definition");
      requireExactFields(definition.geometry, expected, "native definition geometry");
      if (definition.kind === "clip") nativePoints(definition.geometry.points);
      else {
        for (const [name, value] of Object.entries(definition.geometry)) {
          if (name !== "stops") nativeNumber(value);
        }
        if (!Array.isArray(definition.geometry.stops)) throw new Error("native gradient stops must be an array");
        for (const stop of definition.geometry.stops) {
          if (!Array.isArray(stop) || stop.length !== 3) throw new Error("invalid native gradient stop");
          nativeNumber(stop[0]); nativeNumber(stop[2]); nativeColor(stop[1]);
          if (stop[0] < 0 || stop[0] > 1 || stop[2] < 0 || stop[2] > 1) throw new Error("invalid native gradient stop range");
        }
      }
    }
    const seen = new Set();
    const parents = new Map();
    const clips = new Map();
    const layerById = new Map(layers.map(layer => [layer.id, layer]));
    const ancestry = [];
    const leaves = [];
    for (const node of display.nodes) {
      if (!isPlainObject(node)) throw new Error("invalid native node");
      requireExactFields(node, NATIVE_NODE_FIELDS, "native node");
      if (typeof node.id !== "string" || !NATIVE_ID.test(node.id) || PROTOTYPE_KEYS.has(node.id) || seen.has(node.id)) throw new Error("invalid or duplicate native node id");
      if (node.parent === null) {
        if (seen.size) throw new Error("native display must have one root");
        ancestry.length = 0;
      } else {
        if (typeof node.parent !== "string" || !seen.has(node.parent) || !["svg", "group"].includes(parents.get(node.parent))) throw new Error("native parent must precede child container");
        const position = ancestry.indexOf(node.parent);
        if (position < 0) throw new Error("native nodes must follow contiguous preorder");
        ancestry.length = position + 1;
      }
      ancestry.push(node.id);
      if (ancestry.length > 64) throw new Error("native display exceeds maximum tree depth 64");
      if (!Object.prototype.hasOwnProperty.call(NATIVE_GEOMETRY, node.kind)) throw new Error("unsupported native node kind");
      if (node.source_id !== null && typeof node.source_id !== "string") throw new Error("native source id must be text");
      if (!Array.isArray(node.matrix) || node.matrix.length !== 6) throw new Error("native matrix must have six numbers");
      node.matrix.forEach(nativeNumber);
      validateNativeAttrs(node.attrs, display.definitions);
      validateNativeGeometry(node.kind, node.geometry, display.version);
      const clip = node.attrs["clip-path"]
        ? NATIVE_REF.exec(node.attrs["clip-path"])[1] : clips.get(node.parent);
      clips.set(node.id, clip);
      if (Object.hasOwn(node.geometry, "fixed_anchor")) {
        const layer = layerById.get(node.layer);
        if (!clip || !layer || layer.coordinate_space !== "data" || layer.clip_id !== clip) {
          throw new Error("fixed glyph requires a clipped data glyph leaf");
        }
      }
      if (node.kind === "svg" || node.kind === "group") {
        if (node.layer !== null) throw new Error("native container cannot reference a layer");
      } else leaves.push(node.layer);
      seen.add(node.id);
      parents.set(node.id, node.kind);
    }
    if (leaves.length !== layers.length || leaves.some((id, index) => id !== layers[index].id)) throw new Error("native leaves must match Scene layers in paint order");
  }

  function requireNativeReady(manifest) {
    if (!Object.prototype.hasOwnProperty.call(manifest.extensions, "native_display")) return;
    const preflight = global.StarplotScene && global.StarplotScene.preflightNativeManifest;
    if (typeof preflight !== "function") {
      throw new Error("native-display 1.1 renderer is not ready; Scene loading is disabled");
    }
    // The bounded renderer must prove the whole descriptor is in its supported
    // subset before any layer payload is fetched or rendered.
    preflight(manifest);
  }

  function comparePythonStrings(left, right) {
    const leftPoints = Array.from(left, (value) => value.codePointAt(0));
    const rightPoints = Array.from(right, (value) => value.codePointAt(0));
    for (let index = 0; index < Math.min(leftPoints.length, rightPoints.length); index += 1) {
      if (leftPoints[index] !== rightPoints[index]) return leftPoints[index] - rightPoints[index];
    }
    return leftPoints.length - rightPoints.length;
  }

  function pythonFloat(value) {
    if (!Number.isFinite(value)) throw new Error("canonical JSON numbers must be finite");
    if (Object.is(value, -0)) return "-0.0";
    let source = String(value).toLowerCase();
    let sign = "";
    if (source.startsWith("-")) { sign = "-"; source = source.slice(1); }
    let digits;
    let exponent;
    if (source.includes("e")) {
      const [coefficient, rawExponent] = source.split("e");
      const [whole, fraction = ""] = coefficient.split(".");
      digits = (whole + fraction).replace(/^0+/, "") || "0";
      exponent = Number(rawExponent) + whole.length - 1;
    } else {
      const [whole, fraction = ""] = source.split(".");
      const combined = whole + fraction;
      const first = combined.search(/[1-9]/);
      if (first < 0) return `${sign}0.0`;
      digits = combined.slice(first).replace(/0+$/, "");
      exponent = whole.length - first - 1;
    }
    if (exponent < -4 || exponent >= 16) {
      const coefficient = digits.length === 1 ? digits : `${digits[0]}.${digits.slice(1)}`;
      return `${sign}${coefficient}e${exponent >= 0 ? "+" : "-"}${String(Math.abs(exponent)).padStart(2, "0")}`;
    }
    const decimal = exponent + 1;
    if (decimal <= 0) return `${sign}0.${"0".repeat(-decimal)}${digits}`;
    if (decimal >= digits.length) return `${sign}${digits}${"0".repeat(decimal - digits.length)}.0`;
    return `${sign}${digits.slice(0, decimal)}.${digits.slice(decimal)}`;
  }

  function isTypedFloatPath(path) {
    return (path.length === 3 && path[0] === "layers" && Number.isInteger(path[1]) && path[2] === "zorder")
      || (path.length === 5 && path[0] === "layers" && Number.isInteger(path[1])
        && path[2] === "coordinate_encoding" && ["x", "y"].includes(path[3])
        && ["origin", "scale", "max_error_pixels"].includes(path[4]));
  }

  function isTypedIntPath(path) {
    return (path.length === 2 && path[0] === "capabilities" && path[1] === "max_batch_rows")
      || (path.length === 3 && path[0] === "layers" && Number.isInteger(path[1])
        && ["load_priority", "row_count", "byte_length"].includes(path[2]));
  }

  function validateCanonicalManifestText(text) {
    if (typeof text !== "string") throw new Error("exact canonical manifest JSON is required for self-hash validation");
    let index = 0;
    const fail = () => { throw new Error("manifest text must be exact Python-canonical manifest JSON"); };
    const parseString = () => {
      const start = index;
      if (text[index] !== '"') fail();
      index += 1;
      let escaped = false;
      let closed = false;
      while (index < text.length) {
        const character = text[index];
        index += 1;
        if (escaped) escaped = false;
        else if (character === "\\") escaped = true;
        else if (character === '"') { closed = true; break; }
        else if (character.charCodeAt(0) < 0x20) fail();
      }
      if (!closed) fail();
      const raw = text.slice(start, index);
      let value;
      try { value = JSON.parse(raw); } catch (_error) { fail(); }
      for (let offset = 0; offset < value.length; offset += 1) {
        const code = value.charCodeAt(offset);
        if (code >= 0xd800 && code <= 0xdbff) {
          const next = value.charCodeAt(offset + 1);
          if (!(next >= 0xdc00 && next <= 0xdfff)) fail();
          offset += 1;
        } else if (code >= 0xdc00 && code <= 0xdfff) fail();
      }
      if (JSON.stringify(value) !== raw) fail();
      return value;
    };
    const parseValue = (path) => {
      const character = text[index];
      if (character === '"') { parseString(); return; }
      if (character === "{") {
        index += 1;
        let previous = null;
        if (text[index] === "}") { index += 1; return; }
        while (index < text.length) {
          const key = parseString();
          if (previous !== null && comparePythonStrings(previous, key) >= 0) fail();
          previous = key;
          if (text[index] !== ":") fail();
          index += 1;
          parseValue(path.concat(key));
          if (text[index] === "}") { index += 1; return; }
          if (text[index] !== ",") fail();
          index += 1;
        }
        fail();
      }
      if (character === "[") {
        index += 1;
        let item = 0;
        if (text[index] === "]") { index += 1; return; }
        while (index < text.length) {
          parseValue(path.concat(item));
          item += 1;
          if (text[index] === "]") { index += 1; return; }
          if (text[index] !== ",") fail();
          index += 1;
        }
        fail();
      }
      for (const literal of ["true", "false", "null"]) {
        if (text.startsWith(literal, index)) { index += literal.length; return; }
      }
      const match = /-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/.exec(text.slice(index));
      if (!match || match.index !== 0) fail();
      const raw = match[0];
      const intToken = isTypedIntPath(path);
      const floatToken = !intToken && (isTypedFloatPath(path) || raw.includes(".") || /e/i.test(raw));
      let canonical;
      if (floatToken) canonical = pythonFloat(Number(raw));
      else {
        try { canonical = BigInt(raw).toString(); } catch (_error) { fail(); }
      }
      if (raw !== canonical) fail();
      index += raw.length;
    };
    parseValue([]);
    if (index !== text.length) fail();
  }

  function withoutTopLevelContentHash(text) {
    let depth = 0;
    let inString = false;
    let escaped = false;
    for (let index = 0; index < text.length; index += 1) {
      const character = text[index];
      if (inString) {
        if (escaped) escaped = false;
        else if (character === "\\") escaped = true;
        else if (character === "\"") inString = false;
        continue;
      }
      if (character === "\"") {
        if (depth === 1 && text.startsWith('"content_hash":"sha256:', index)) {
          const valueEnd = text.indexOf('"', index + '"content_hash":"'.length);
          if (valueEnd < 0) break;
          const hasFollowingComma = text[valueEnd + 1] === ",";
          const start = hasFollowingComma ? index : (index > 0 && text[index - 1] === "," ? index - 1 : index);
          const end = hasFollowingComma ? valueEnd + 2 : valueEnd + 1;
          return text.slice(0, start) + text.slice(end);
        }
        inString = true;
      } else if (character === "{") depth += 1;
      else if (character === "}") depth -= 1;
    }
    throw new Error("canonical manifest JSON is missing top-level content_hash");
  }

  async function validateManifest(manifest, canonicalText, limits = DEFAULT_LOADER_LIMITS) {
    limits = loaderLimits(limits);
    if (!manifest || typeof manifest !== "object" || Array.isArray(manifest)) {
      throw new Error("Scene manifest must be an object");
    }
    requireExactFields(manifest, SCENE_FIELDS, "Scene manifest");
    const schema = parseVersion(manifest.schema_version, "schema_version");
    if (schema[0] !== 1) {
      throw new Error(`unsupported Scene schema major version ${schema[0]}`);
    }
    if (typeof canonicalText !== "string" || utf8Length(canonicalText) > limits.max_manifest_bytes) {
      throw new Error("Scene manifest exceeds the configured byte limit");
    }
    validateJsonLimits(manifest, limits);
    const minimum = parseVersion(
      manifest.minimum_loader_version,
      "minimum_loader_version",
    );
    if (
      minimum[0] > CURRENT_LOADER_VERSION[0]
      || (minimum[0] === CURRENT_LOADER_VERSION[0]
        && minimum[1] > CURRENT_LOADER_VERSION[1])
    ) {
      throw new Error(
        `minimum loader version ${manifest.minimum_loader_version} exceeds current loader 1.7`,
      );
    }
    if (!HASH_PATTERN.test(manifest.content_hash)) {
      throw new Error("manifest content hash must be a sha256: digest");
    }
    if (typeof manifest.scene_id !== "string" || !manifest.scene_id) throw new Error("scene_id is required");
    for (const name of ["viewport", "coordinate_spaces", "capabilities", "extensions"]) {
      if (!isPlainObject(manifest[name])) throw new Error(`manifest ${name} must be an object`);
    }
    const unknownExtensions = Object.keys(manifest.extensions).filter((key) => !["description", "attribution", "native_display", "business_metadata"].includes(key));
    if (unknownExtensions.length) throw new Error(`unsupported compatible extension keys: ${unknownExtensions.join(",")}`);
    requireExactFields(manifest.capabilities, ["viewport_query", "lod", "magnitude_filter", "catalog_detail", "max_batch_rows"], "capabilities");
    for (const name of ["viewport_query", "lod", "magnitude_filter", "catalog_detail"]) {
      if (typeof manifest.capabilities[name] !== "boolean") throw new Error(`capability ${name} must be boolean`);
    }
    if (!Number.isSafeInteger(manifest.capabilities.max_batch_rows) || manifest.capabilities.max_batch_rows <= 0) throw new Error("max_batch_rows must be positive");
    for (const name of ["layers", "styles", "palettes", "clips"]) {
      if (!Array.isArray(manifest[name])) throw new Error(`manifest ${name} must be an array`);
    }
    const layerIds = new Set();
    const styleIds = new Set();
    const paletteIds = new Set();
    for (const style of manifest.styles) {
      if (!isPlainObject(style)) throw new Error("style asset must be an object");
      requireExactFields(style, ["id", "value"], "style asset");
      if (typeof style.id !== "string" || !style.id || styleIds.has(style.id) || !isPlainObject(style.value)) throw new Error("invalid or duplicate style asset");
      styleIds.add(style.id);
    }
    for (const palette of manifest.palettes) {
      if (!isPlainObject(palette)) throw new Error("palette asset must be an object");
      requireExactFields(palette, ["id", "colors"], "palette asset");
      if (typeof palette.id !== "string" || !palette.id || paletteIds.has(palette.id) || !Array.isArray(palette.colors) || palette.colors.some((color) => typeof color !== "string")) throw new Error("invalid or duplicate palette asset");
      paletteIds.add(palette.id);
    }
    for (const clip of manifest.clips) {
      if (!isPlainObject(clip)) throw new Error("clip asset must be an object");
    }
    for (const layer of manifest.layers) {
      validateLayer(layer);
      validateLayerLimits(layer, limits);
      if (layerIds.has(layer.id)) throw new Error(`duplicate Scene layer id: ${layer.id}`);
      layerIds.add(layer.id);
      if (layer.style_id !== null && !styleIds.has(layer.style_id)) throw new Error(`layer ${layer.id} references an unknown style id`);
    }
    for (const style of manifest.styles) {
      if (style.value.palette_id !== undefined && !paletteIds.has(style.value.palette_id)) throw new Error(`style ${style.id} references an unknown palette id`);
    }
    const hasNative = Object.prototype.hasOwnProperty.call(manifest.extensions, "native_display");
    const images = manifest.layers.filter(layer => layer.kind === "image");
    const imageFloor = manifest.extensions.native_display?.version === 4 ? 7 : 6;
    if (images.length && (!hasNative || minimum[0] !== 1 || minimum[1] !== imageFloor)) {
      throw new Error("image overlays require native display and minimum loader version 1.6");
    }
    if (images.length > 4 || images.some(layer => layer.interactive || !layer.required
        || layer.row_count < 57 || layer.row_count > 10_000_000 || layer.byte_length > 10_000_000 + 65536)) {
      throw new Error("invalid image overlay budget or layer policy");
    }
    validateBusinessMetadata(manifest);
    if (!hasNative && manifest.styles.some((style) => Object.prototype.hasOwnProperty.call(style.value, "native_attrs"))) {
      throw new Error("native layer styles require native display descriptors");
    }
    if (hasNative) {
      if (minimum[0] !== 1 || minimum[1] < 1) throw new Error("native display requires minimum loader version 1.1");
      const display = manifest.extensions.native_display;
      validateNativeDisplay(display, manifest.layers);
      const imageIds = new Set(images.map(layer => layer.id));
      if (display.nodes.some(node => (node.kind === "image") !== imageIds.has(node.layer))) {
        throw new Error("image overlay layer mismatch");
      }
      if (display.version === 2 && (minimum[0] !== 1 || minimum[1] < 3)) throw new Error("native display version 2 requires minimum loader version 1.3");
      if (display.version === 3 && (minimum[0] !== 1 || minimum[1] < 4)) throw new Error("native display version 3 requires minimum loader version 1.4");
      if (display.version === 4 && (minimum[0] !== 1 || minimum[1] < 7)) throw new Error("native display version 4 requires minimum loader version 1.7");
      for (const style of manifest.styles) {
        validateNativeAttrs(Object.prototype.hasOwnProperty.call(style.value, "native_attrs")
          ? style.value.native_attrs : {}, display.definitions);
      }
      for (const palette of manifest.palettes) {
        for (const paint of palette.colors) validateNativeAttrs({ fill: paint }, display.definitions);
      }
    }
    validateCanonicalManifestText(canonicalText);
    let textManifest;
    try { textManifest = JSON.parse(canonicalText); } catch (error) { throw new Error("canonical manifest JSON is invalid", { cause: error }); }
    if (canonicalJson(textManifest) !== canonicalJson(manifest)) throw new Error("canonical manifest JSON does not match the supplied manifest object");
    const withoutHash = withoutTopLevelContentHash(canonicalText);
    const payload = new TextEncoder().encode(withoutHash + manifest.layers.map((layer) => layer.content_hash).join(""));
    if (await sha256(payload) !== manifest.content_hash) throw new Error("scene content hash does not match canonical manifest");
    if (textManifest.extensions.business_metadata && canonicalJson(manifest) !== canonicalJson(textManifest)) throw new Error("business layer does not match authenticated parent manifest");
    // Keep capability authentication tied to the exact validated bytes.
    // loadManifest's public mutable object must not be able to lend a newer
    // version (or a foreign layer contract) after the hash check.
    VALIDATED_MANIFEST_CONTRACTS.set(manifest, {
      businessLayerIds: new Set(Object.keys(textManifest.extensions.business_metadata?.layers || {})),
      canonical: canonicalJson(textManifest),
      minimumLoaderVersion: textManifest.minimum_loader_version,
      layers: new Map(textManifest.layers.map((layer) => [layer.id, canonicalJson(layer)])),
    });
    return manifest;
  }

  function assertBusinessMetadataContract(source, manifest, layer) {
    const validated = VALIDATED_MANIFEST_CONTRACTS.get(manifest);
    if (!validated?.businessLayerIds.size && !manifest?.extensions?.business_metadata) return;
    if (!validated || source._manifest !== manifest || canonicalJson(manifest) !== validated.canonical
        || (layer && validated.layers.get(layer.id) !== canonicalJson(layer))) {
      throw new Error("business layer does not match authenticated parent manifest");
    }
  }

  function validateLayer(layer) {
    if (!layer || typeof layer !== "object") throw new Error("Scene layer must be an object");
    requireExactFields(layer, LAYER_FIELDS, "Scene layer");
    if (typeof layer.id !== "string" || !layer.id) throw new Error("Scene layer id is required");
    if (!Object.prototype.hasOwnProperty.call(CANONICAL_COLUMNS, layer.kind)) throw new Error(`unsupported Scene kind ${layer.kind}`);
    if (typeof layer.group_id !== "string" || typeof layer.required !== "boolean" || !Number.isFinite(layer.zorder) || !Number.isSafeInteger(layer.load_priority)) throw new Error(`layer ${layer.id} identity/order fields are invalid`);
    if (!["data", "axes", "paper"].includes(layer.coordinate_space)) throw new Error(`layer ${layer.id} coordinate_space is invalid`);
    if (!["none", "hover", "hover-and-detail"].includes(layer.interaction) || typeof layer.interactive !== "boolean" || layer.interactive !== (layer.interaction !== "none")) throw new Error(`layer ${layer.id} interaction is invalid`);
    if (!Array.isArray(layer.hover_fields) || layer.hover_fields.some((name) => typeof name !== "string") || (!layer.interactive && layer.hover_fields.length)) throw new Error(`layer ${layer.id} hover_fields are invalid`);
    if (!Number.isSafeInteger(layer.byte_length) || layer.byte_length < 0) {
      throw new Error(`layer ${layer.id} byte_length must be a nonnegative integer`);
    }
    if (!Number.isSafeInteger(layer.row_count) || layer.row_count < 0) {
      throw new Error(`layer ${layer.id} row_count must be a nonnegative integer`);
    }
    if (!HASH_PATTERN.test(layer.content_hash)) {
      throw new Error(`layer ${layer.id} content hash must be a sha256: digest`);
    }
    if (
      !layer.data_source
      || layer.data_source.format !== "arrow-ipc-stream"
      || typeof layer.data_source.uri !== "string"
      || !layer.data_source.uri
    ) {
      throw new Error(`layer ${layer.id} must declare an Arrow IPC Stream source`);
    }
    requireExactFields(layer.data_source, ["format", "uri"], `layer ${layer.id} data source`);
    if (!isPlainObject(layer.coordinate_encoding)) throw new Error(`layer ${layer.id} coordinate_encoding must be an object`);
    const axes = ["scatter", "line", "line_collection", "polygon", "text"].includes(layer.kind) ? ["x", "y"] : [];
    if (Object.keys(layer.coordinate_encoding).sort().join(",") !== axes.join(",")) throw new Error(`layer ${layer.id} coordinate_encoding is invalid`);
    for (const axis of axes) {
      const item = layer.coordinate_encoding[axis];
      if (!isPlainObject(item)) throw new Error(`${axis} coordinate encoding must be an object`);
      requireExactFields(item, ["kind", "origin", "scale", "max_error_pixels"], `${axis} coordinate encoding`);
      if (!["absolute-f64", "relative-f32"].includes(item.kind) || !Number.isFinite(item.origin) || !Number.isFinite(item.scale) || item.scale <= 0 || !Number.isFinite(item.max_error_pixels) || item.max_error_pixels < 0) throw new Error(`${axis} coordinate encoding is invalid`);
    }
    return layer;
  }

  async function sha256(bytes) {
    if (!global.crypto || !global.crypto.subtle) {
      throw new Error("Web Crypto SHA-256 is required to validate Scene data");
    }
    const digest = await global.crypto.subtle.digest("SHA-256", bytes);
    return "sha256:" + Array.from(new Uint8Array(digest), (value) =>
      value.toString(16).padStart(2, "0")).join("");
  }

  function asBytes(value) {
    if (value instanceof Uint8Array) return value;
    if (value instanceof ArrayBuffer) return new Uint8Array(value);
    if (ArrayBuffer.isView(value)) {
      return new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
    }
    throw new Error("Arrow layer payload must be binary bytes");
  }

  function hasBytesAt(bytes, expected, offset) {
    if (offset < 0 || offset + expected.length > bytes.length) return false;
    return expected.every((value, index) => bytes[offset + index] === value);
  }

  function canonicalJson(value) {
    if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
    if (value && typeof value === "object") {
      return `{${Object.keys(value).sort().map((key) =>
        `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
    }
    return JSON.stringify(value);
  }

  function canonicalEncodingJson(value) {
    return `{${Object.keys(value).sort().map((axis) => {
      const item = value[axis];
      return `${JSON.stringify(axis)}:{"kind":${JSON.stringify(item.kind)},"max_error_pixels":${pythonFloat(item.max_error_pixels)},"origin":${pythonFloat(item.origin)},"scale":${pythonFloat(item.scale)}}`;
    }).join(",")}}`;
  }

  function validateSchemaMetadata(schema, layer) {
    const metadata = schema && schema.metadata;
    if (!metadata || typeof metadata.get !== "function" || typeof metadata.size !== "number") {
      throw new Error(`Arrow schema metadata is missing for layer ${layer.id}`);
    }
    const expected = new Map([
      ["starplot_schema_version", "1.0"],
      ["layer_id", layer.id],
      ["kind", layer.kind],
    ]);
    expected.set("coordinate_encoding", canonicalEncodingJson(layer.coordinate_encoding || {}));
    for (const axis of ["x", "y"]) {
      const encoding = layer.coordinate_encoding && layer.coordinate_encoding[axis];
      if (encoding && encoding.kind === "relative-f32") {
        expected.set(`origin_${axis}`, pythonFloat(Number(encoding.origin)));
        expected.set(`scale_${axis}`, pythonFloat(Number(encoding.scale)));
      }
    }
    if (metadata.size !== expected.size) {
      throw new Error(`Arrow schema metadata does not match manifest for layer ${layer.id}`);
    }
    for (const [name, expectedValue] of expected) {
      const actual = metadata.get(name);
      let matches;
      matches = actual === expectedValue;
      if (!matches) {
        throw new Error(`Arrow schema metadata does not match manifest for layer ${layer.id}: ${name}`);
      }
    }
  }

  // Numeric style dictionaries (size/opacity, and repeated-value magnitude)
  // are the 1.2 wire capability; loadLayer uses the same predicate to decide
  // whether the validated parent manifest contract must apply.
  function isNumericStyleField(field) {
    return ["size", "opacity", "magnitude"].includes(field.name)
      && field.type && /^Float(32|64)$/.test(String(field.type.dictionary))
      && /^(Int8|Int16)$/.test(String(field.type.indices));
  }

  function validateArrowSchema(schema, layer, minimumLoaderVersion = "1.0", business = []) {
    const canonical = CANONICAL_COLUMNS[layer.kind];
    const required = REQUIRED_COLUMNS[layer.kind];
    if (!canonical || !required) throw new Error(`unsupported Scene kind ${layer.kind}`);
    const fields = schema.fields || [];
    const names = fields.map((field) => field.name);
    if (business.some(field => !names.includes(field.name))) throw new Error("business Arrow schema is missing a declared field");
    for (const name of required) {
      if (!names.includes(name)) throw new Error(`Arrow schema for ${layer.kind} is missing ${name}`);
    }
    const known = new Set(canonical);
    const allowedExtensions = new Set(layer.hover_fields || []);
    for (const name of names) {
      if (!known.has(name) && !allowedExtensions.has(name)) {
        throw new Error(`Arrow schema for ${layer.kind} has unsupported field ${name}`);
      }
    }
    const expectedNames = [
      ...canonical.filter((name) => names.includes(name)),
      ...names.filter((name) => !known.has(name)).sort(),
    ];
    if (names.length !== expectedNames.length || names.some((name, index) => name !== expectedNames[index])) {
      throw new Error(`Arrow schema fields are not in canonical ${layer.kind} order`);
    }
    for (const field of fields) {
      const type = String(field.type);
      if (layer.kind === "image" && (field.nullable || type !== "Uint8" || field.metadata?.get("numpy_dtype") !== "|u1")) {
        throw new Error("image requires a non-null uint8 PNG column");
      }
      const descriptor = business.find(item => item.name === field.name);
      if (descriptor) {
        const expected = { number: "Float64", "safe-integer": "Int64", string: "Utf8", boolean: "Bool" }[descriptor.kind];
        const dtype = field.metadata?.get("numpy_dtype");
        const dtypePattern = descriptor.nullable || descriptor.kind === "boolean-map" ? /^[<>=|]?O[0-9]*$/ : { number: /^[<>=|]?f8$/, "safe-integer": /^[<>=|]?i8$/, string: /^[<>=|]?(?:U[0-9]+|O[0-9]*)$/, boolean: /^[<>=|]?b1$/ }[descriptor.kind];
        if (field.metadata?.size !== 1 || !dtypePattern.test(dtype) || field.nullable !== Boolean(descriptor.nullable)) throw new Error("business Arrow field dtype/nullability mismatch");
        const unicodeWidth = descriptor.kind === "string" && /^[<>=|]?U([0-9]+)$/.exec(dtype);
        if (unicodeWidth && Number(unicodeWidth[1]) > DEFAULT_LOADER_LIMITS.max_string_bytes) throw new Error("business Arrow Unicode dtype exceeds the string limit");
        if (descriptor.kind === "boolean-map") {
          const children = field.type?.children;
          if (field.type?.typeId !== arrow().Type.Struct || !children || children.length !== descriptor.keys.length || children.some((child, i) => child.name !== descriptor.keys[i] || String(child.type) !== "Bool" || child.nullable || (child.metadata && child.metadata.size))) throw new Error("business Arrow Struct children mismatch");
        } else if (type !== expected) throw new Error("business Arrow field type mismatch");
        continue;
      }
      const dictionaryUtf8 = field.type && field.type.dictionary
        && String(field.type.dictionary) === "Utf8"
        && /^(U?Int)(8|16|32|64)$/.test(String(field.type.indices));
      const numericStyle = isNumericStyleField(field);
      if (numericStyle) {
        const minimum = parseVersion(minimumLoaderVersion, "minimum_loader_version");
        if (minimum[0] < 1 || (minimum[0] === 1 && minimum[1] < 2)) {
          throw new Error("numeric style dictionaries require minimum loader version 1.2");
        }
      }
      let expectedTypes = layer.kind === "image" ? ["Uint8"] : FIELD_TYPES[field.name];
      if (field.name === "x" || field.name === "y") {
        const encoding = layer.coordinate_encoding[field.name];
        expectedTypes = [encoding.kind === "relative-f32" ? "Float32" : "Float64"];
      }
      if (expectedTypes && !expectedTypes.includes(type)
          && !(expectedTypes.includes("dictionary-utf8") && dictionaryUtf8) && !numericStyle) {
        throw new Error(`Arrow schema field ${field.name} has type ${type}; expected ${expectedTypes.join(" or ")}`);
      }
      const metadata = field.metadata;
      if (!metadata || metadata.size !== 1 || typeof metadata.get !== "function" || !metadata.get("numpy_dtype")) {
        throw new Error(`Arrow schema field ${field.name} must contain only numpy_dtype metadata`);
      }
      const numpyDtype = metadata.get("numpy_dtype");
      const numpyTypes = typesForNumpyDtype(numpyDtype);
      if (!numpyTypes || (!numpyTypes.includes(type)
          && !(dictionaryUtf8 && numpyTypes.some((value) => value.startsWith("Dictionary<")))
          && !(numericStyle && numpyTypes.includes(String(field.type.dictionary))))) {
        throw new Error(
          `Arrow schema field ${field.name} type ${type} does not match NumPy dtype ${numpyDtype}`,
        );
      }
      if (!expectedTypes && !/^(Bool|U?Int(8|16|32|64)|Float(16|32|64)|Utf8|Dictionary<U?Int(8|16|32|64), Utf8>)$/.test(type)) {
        throw new Error(`Arrow schema extension field ${field.name} has unsupported type ${type}`);
      }
    }
  }

  function validateBatchNullability(batch, layer, business = []) {
    for (const field of batch.schema.fields) {
      const vector = batch.getChild(field.name);
      const descriptor = business.find(item => item.name === field.name);
      if (descriptor) {
        if (!vector || (!descriptor.nullable && vector.nullCount)) throw new Error("business metadata contains forbidden null");
        if (descriptor.kind === "boolean-map") {
          for (const key of descriptor.keys) {
            const child = vector.getChild(key);
            if (!child || child.nullCount) throw new Error("business boolean-map child contains null");
          }
        } else if (descriptor.kind === "string") {
          const unicode = /^[<>=|]?U([0-9]+)$/.exec(field.metadata.get("numpy_dtype"));
          if (unicode) {
            const width = Number(unicode[1]);
            for (let row = 0; row < vector.length; row++) {
              const value = vector.get(row);
              if ([...value].length > width || value.endsWith("\0")) throw new Error("business Arrow string cannot restore losslessly into its Unicode dtype");
            }
          }
        } else if (["number", "safe-integer"].includes(descriptor.kind)) {
          for (let row = 0; row < vector.length; row++) {
            const value = vector.get(row);
            if (value === null && descriptor.nullable) continue;
            const numeric = Number(value);
            if (!Number.isFinite(numeric) || (descriptor.kind === "safe-integer" && !Number.isSafeInteger(numeric))) throw new Error("business number is nonfinite or unsafe");
          }
        }
        continue;
      }
      if (vector && ["size", "opacity", "magnitude"].includes(field.name) && field.type.dictionary) {
        for (const data of vector.data) {
          if (data.nullCount || data.dictionary.nullCount) {
            throw new Error(`Arrow numeric dictionary ${field.name} cannot contain nulls`);
          }
          for (let index = 0; index < data.dictionary.length; index += 1) {
            if (!Number.isFinite(data.dictionary.get(index))) {
              throw new Error(`Arrow numeric dictionary ${field.name} contains nonfinite values`);
            }
          }
          if (!data.values || data.values.length < data.length) {
            throw new Error(`Arrow numeric dictionary ${field.name} has invalid index buffer`);
          }
          for (let row = 0; row < data.length; row += 1) {
            const index = data.values[row];
            if (index < 0 || index >= data.dictionary.length) {
              throw new Error(`Arrow numeric dictionary ${field.name} has invalid index`);
            }
          }
        }
      }
      if (!vector || !vector.nullCount) continue;
      const numpyDtype = field.metadata && field.metadata.get("numpy_dtype");
      if (!numpyDtype || !/^[<>=|]?O/.test(String(numpyDtype))) {
        throw new Error(`Arrow field ${field.name} cannot contain nulls for layer ${layer.id}`);
      }
    }
  }

  // Per-row string byte cap without materializing values: for variable-width
  // Utf8 data the offsets buffer already holds exact utf8 byte lengths, and
  // dictionary-encoded columns only need their (small) dictionary checked.
  // Rows marked null are skipped, matching the old value-by-value scan.
  function validateStringBytes(vector, fieldName, maxBytes) {
    for (const data of vector.data) {
      validateStringData(data, fieldName, maxBytes);
    }
  }

  function validateStringData(data, fieldName, maxBytes) {
    if (!data || !data.type) return;
    if (data.dictionary) {
      // Dictionary<*, Utf8> also matches /Utf8/ below; its decoded rows are
      // all dictionary members, so checking the dictionary alone covers the
      // column without materializing one string per row.
      validateStringBytes(data.dictionary, fieldName, maxBytes);
      for (const child of data.children || []) {
        validateStringData(child, fieldName, maxBytes);
      }
      return;
    }
    if (/Utf8/.test(String(data.type))) {
      const offsets = data.valueOffsets;
      // Offsets only cover the fast path when they span every row of an
      // un-sliced buffer (arrow-js drops valueOffsets on slices).  Anything
      // else falls through to the materialized scan so the cap still holds.
      if (offsets && offsets.length >= data.length + 1 && !(data.offset > 0)) {
        // An all-valid column carries an empty bitmap; only consult it when
        // the column actually reports nulls.
        const bitmap = data.nullCount ? data.nullBitmap : null;
        for (let index = 0; index < data.length; index += 1) {
          if (bitmap && !(bitmap[index >> 3] & (1 << (index & 7)))) continue;
          if (Number(offsets[index + 1]) - Number(offsets[index]) > maxBytes) {
            throw new Error(`Arrow field ${fieldName} contains a string exceeding the configured byte limit`);
          }
        }
        return;
      }
      // No offsets buffer (unexpected for Utf8): fall back to a materialized
      // scan so the cap is still enforced.
      const vec = new (arrow().Vector)([data]);
      for (let index = 0; index < vec.length; index += 1) {
        const value = vec.get(index);
        if (value !== null && value !== undefined && utf8Length(String(value)) > maxBytes) {
          throw new Error(`Arrow field ${fieldName} contains a string exceeding the configured byte limit`);
        }
      }
      return;
    }
    for (const child of data.children || []) {
      validateStringData(child, fieldName, maxBytes);
    }
  }

  function decodeBase64(value) {
    if (typeof value !== "string") throw new Error("inline Arrow payload must be base64 text");
    // Large inline catalogs otherwise allocate a second binary string and
    // copy each decoded byte in JavaScript. Older engines keep the same path.
    if (typeof Uint8Array.fromBase64 === "function") return Uint8Array.fromBase64(value);
    const decoded = global.atob(value);
    const bytes = new Uint8Array(decoded.length);
    for (let index = 0; index < decoded.length; index += 1) {
      bytes[index] = decoded.charCodeAt(index);
    }
    return bytes;
  }

  function assertNotAborted(signal) {
    if (signal && signal.aborted) {
      const error = new Error("The operation was aborted");
      error.name = "AbortError";
      throw signal.reason || error;
    }
  }

  function validateExactStream(bytes, layer) {
    try {
      const reader = new (arrow().MessageReader)(bytes);
      let message;
      while ((message = reader.readMessage()) !== null) {
        reader.readMessageBody(message.bodyLength);
      }
      const trailing = reader.source.peek(1);
      if (trailing && trailing.byteLength) throw new Error("trailing bytes after EOS");
    } catch (error) {
      throw new Error(
        `payload is not one exact canonical Arrow IPC Stream for layer ${layer.id}`,
        { cause: error },
      );
    }
  }

  function checkedResponse(response, url) {
    if (!response || !response.ok) {
      const status = response && response.status;
      throw new Error(`Scene request failed${status ? ` (${status})` : ""}: ${url}`);
    }
    return response;
  }

  function declaredContentLength(response) {
    if (!response || !response.headers || typeof response.headers.get !== "function") return null;
    const raw = response.headers.get("content-length");
    if (raw === null || raw === undefined || raw === "") return null;
    const length = Number(raw);
    return Number.isSafeInteger(length) && length >= 0 ? length : null;
  }

  function validateFinalHttpUrl(response, requestedUrl, allowedOrigins, label) {
    const finalUrl = new URL(response.url || requestedUrl);
    if (finalUrl.protocol !== "http:" && finalUrl.protocol !== "https:") {
      throw new Error(`${label} URL must use HTTP(S)`);
    }
    if (allowedOrigins && !allowedOrigins.includes(finalUrl.origin)) {
      throw new Error(`redirected ${label} URL origin is not allowed`);
    }
    return finalUrl.href;
  }

  async function readLimitedStream(response, maxBytes, label) {
    if (!response.body || typeof response.body.getReader !== "function") return null;
    const reader = response.body.getReader();
    const chunks = [];
    let total = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const bytes = asBytes(value);
      total += bytes.byteLength;
      if (total > maxBytes) {
        if (typeof reader.cancel === "function") await reader.cancel();
        throw new Error(`${label} exceeds the configured byte limit`);
      }
      chunks.push(bytes);
    }
    const result = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      result.set(chunk, offset);
      offset += chunk.byteLength;
    }
    return result;
  }

  async function readLimitedText(response, maxBytes, label) {
    const streamed = await readLimitedStream(response, maxBytes, label);
    if (streamed) return new TextDecoder().decode(streamed);
    const text = await response.text();
    if (utf8Length(text) > maxBytes) throw new Error(`${label} exceeds the configured byte limit`);
    return text;
  }

  async function readLimitedBytes(response, maxBytes, label) {
    const streamed = await readLimitedStream(response, maxBytes, label);
    if (streamed) return streamed;
    const bytes = new Uint8Array(await response.arrayBuffer());
    if (bytes.byteLength > maxBytes) throw new Error(`${label} exceeds the configured byte limit`);
    return bytes;
  }

  function externalFileError() {
    return new Error('External Scene data cannot be loaded from file://. Use starplot serve <directory> or data_mode="inline".');
  }

  function safeRequestError(error, url) {
    if (error && error.name === "AbortError") throw error;
    if (String(url).startsWith("file:")) throw externalFileError();
    const origin = (() => { try { return new URL(url).origin; } catch (_error) { return "unknown origin"; } })();
    const message = error && error.message ? String(error.message) : "network request failed";
    if (/cors|failed to fetch|network/i.test(message)) {
      return new Error(`Scene request failed for ${origin}; configure CORS for the chart origin.`);
    }
    return new Error(`Scene request failed for ${origin}: ${message.replace(/https?:\/\/[^\s)]+/g, origin)}`);
  }

  function manualRedirectError() {
    const error = new Error("Scene redirects are not permitted");
    error.name = "SceneRedirectError";
    return error;
  }

  async function fetchWithRetry(fetchImpl, url, signal) {
    const delays = [0, 250, 500];
    let lastError;
    for (let attempt = 0; attempt < delays.length; attempt += 1) {
      assertNotAborted(signal);
      if (delays[attempt]) await new Promise((resolve) => global.setTimeout(resolve, delays[attempt]));
      try {
        // Browser Fetch deliberately hides redirect targets in manual mode, so they cannot
        // be origin-validated before following. Fail closed instead of following blindly.
        const response = await fetchImpl(url, { signal, redirect: "manual" });
        if (response && (response.type === "opaqueredirect"
          || (response.status >= 300 && response.status < 400))) {
          throw manualRedirectError();
        }
        return checkedResponse(response, url);
      }
      catch (error) {
        if (error && error.name === "AbortError") throw error;
        if (error && error.name === "SceneRedirectError") throw error;
        lastError = error;
      }
    }
    throw safeRequestError(lastError, url);
  }

  function appendRequest(url, request) {
    if (!request) return url;
    const result = new URL(url);
    for (const [name, value] of Object.entries(request)) {
      if (value !== undefined && value !== null) result.searchParams.set(name, String(value));
    }
    return result.href;
  }

  function hasViewportParameters(request) {
    return Boolean(request) && [
      "x_min", "x_max", "y_min", "y_max", "pixel_width", "pixel_height",
      "lod", "magnitude_max", "point_budget",
    ].some((name) => request[name] !== undefined && request[name] !== null);
  }

  class BaseSceneSource {
    constructor(options) {
      this.options = options || {};
      this.limits = loaderLimits(this.options.loaderLimits);
      this._manifest = null;
    }

    async loadManifest(_signal) {
      throw new Error("loadManifest must be implemented");
    }

    async *_readLayer(_layer, _request, _signal) {
      throw new Error("_readLayer must be implemented");
    }

    async *loadLayer(layer, request, signal) {
      validateLayer(layer);
      validateLayerLimits(layer, this.limits);
      const layerContract = canonicalJson(layer);
      const businessParent = this._manifest;
      const business = businessFields(this._manifest, layer);
      const validatedBusinessParent = VALIDATED_MANIFEST_CONTRACTS.get(this._manifest);
      // Capture this decision before any await: a later edit to the public
      // layer id or declarations must not disable its integrity checks.
      const protectedBusiness = Boolean(business.length || validatedBusinessParent?.businessLayerIds.has(layer.id));
      const checkBusiness = () => {
        if (protectedBusiness) assertBusinessMetadataContract(this, businessParent, layer);
      };
      checkBusiness();
      assertNotAborted(signal);
      const bytes = asBytes(await this._readLayer(layer, request, signal));
      checkBusiness();
      assertNotAborted(signal);
      if (bytes.byteLength > this.limits.max_layer_bytes) throw new Error(`layer ${layer.id} exceeds the configured byte limit`);
      const isViewportResponse = hasViewportParameters(request);
      if (!isViewportResponse && bytes.byteLength !== layer.byte_length) {
        throw new Error(`Arrow byte length does not match manifest for layer ${layer.id}`);
      }
      if (!isViewportResponse && await sha256(bytes) !== layer.content_hash) {
        throw new Error(`Arrow SHA-256 does not match manifest for layer ${layer.id}`);
      }
      checkBusiness();
      if (
        !hasBytesAt(bytes, STREAM_PREFIX, 0)
        || !hasBytesAt(bytes, STREAM_EOS, bytes.length - STREAM_EOS.length)
      ) {
        throw new Error(`payload is not a canonical Arrow IPC Stream for layer ${layer.id}`);
      }
      validateExactStream(bytes, layer);
      let reader;
      try {
        reader = await arrow().RecordBatchReader.from(bytes);
        await reader.open();
      } catch (error) {
        throw new Error(`invalid Arrow IPC Stream for layer ${layer.id}`, { cause: error });
      }
      checkBusiness();
      validateSchemaMetadata(reader.schema, layer);
      const numericStyles = reader.schema.fields.some(isNumericStyleField);
      // Legacy plain layers retain their per-layer loading contract. The
      // new wire capability always resolves the validated parent manifest,
      // even when loadLayer was called before loadManifest.
      const manifest = numericStyles ? await this.loadManifest(signal) : this._manifest;
      checkBusiness();
      let minimumLoaderVersion = manifest ? manifest.minimum_loader_version : "1.0";
      if (numericStyles) {
        const validated = VALIDATED_MANIFEST_CONTRACTS.get(manifest);
        if (!validated || canonicalJson(manifest) !== validated.canonical
            || validated.layers.get(layer.id) !== layerContract
            || canonicalJson(layer) !== layerContract) {
          throw new Error(`numeric layer ${layer.id} does not match its parent manifest layer contract`);
        }
        minimumLoaderVersion = validated.minimumLoaderVersion;
      }
      validateArrowSchema(reader.schema, layer, minimumLoaderVersion, business);
      assertNotAborted(signal);
      let rows = 0;
      for await (const batch of reader) {
        checkBusiness();
        assertNotAborted(signal);
        validateBatchNullability(batch, layer, business);
        rows += batch.numRows;
        if (rows > this.limits.max_layer_rows) throw new Error(`layer ${layer.id} exceeds the configured row limit`);
        for (const field of batch.schema.fields) {
          const values = batch.getChild(field.name);
          if (values) validateStringBytes(values, field.name, this.limits.max_string_bytes);
        }
        yield batch;
      }
      checkBusiness();
      if (!isViewportResponse && rows !== layer.row_count) {
        throw new Error(`Arrow row count does not match manifest for layer ${layer.id}`);
      }
    }

    async loadObjectDetail(_objectId, _signal) {
      return null;
    }
  }

  class InlineSceneSource extends BaseSceneSource {
    constructor(options) {
      super(options);
      this._layers = (options && options.layers) || {};
    }

    async loadManifest(_signal) {
      assertNotAborted(_signal);
      if (!this._manifest) {
        const manifest = await validateManifest(this.options.manifest, this.options.manifestJson, this.limits);
        requireNativeReady(manifest);
        this._manifest = manifest;
      }
      return this._manifest;
    }

    async _readLayer(layer, _request, _signal) {
      if (!Object.prototype.hasOwnProperty.call(this._layers, layer.id)) {
        throw new Error(`inline Arrow payload is missing for layer ${layer.id}`);
      }
      return decodeBase64(this._layers[layer.id]);
    }
  }

  class FetchSceneSource extends BaseSceneSource {
    constructor(options) {
      super(options);
      if (!options || typeof options.baseUrl !== "string" || !options.baseUrl) {
        throw new Error("baseUrl is required");
      }
      const documentBase = options.documentBaseUrl
        || (global.document && global.document.baseURI)
        || (global.location && global.location.href);
      let resolved;
      try {
        resolved = new URL(options.baseUrl).href;
      } catch (_error) {
        if (!documentBase) throw new Error("relative baseUrl requires documentBaseUrl or document.baseURI");
        resolved = new URL(options.baseUrl, documentBase).href;
      }
      this.baseUrl = resolved.endsWith("/") ? resolved : `${resolved}/`;
      this.allowedDataOrigins = Array.isArray(options.allowedDataOrigins)
        ? options.allowedDataOrigins.map((origin) => new URL(origin).origin)
        : [];
      this.fetch = options.fetch || global.fetch;
      if (typeof this.fetch !== "function") throw new Error("fetch is required");
    }

    async _fetchManifest(url, signal) {
      assertNotAborted(signal);
      if (new URL(url).protocol === "file:") throw externalFileError();
      const response = await fetchWithRetry(this.fetch, url, signal);
      assertNotAborted(signal);
      const finalUrl = validateFinalHttpUrl(response, url, null, "manifest");
      const declaredLength = declaredContentLength(response);
      if (declaredLength !== null && declaredLength > this.limits.max_manifest_bytes) {
        throw new Error("Scene manifest exceeds the configured byte limit");
      }
      if (typeof response.text !== "function") throw new Error("Scene manifest response must expose exact text bytes");
      const text = await readLimitedText(
        response, this.limits.max_manifest_bytes, "Scene manifest",
      );
      let manifest;
      try { manifest = JSON.parse(text); } catch (error) { throw new Error("Scene manifest is not valid JSON", { cause: error }); }
      const validated = await validateManifest(manifest, text, this.limits);
      requireNativeReady(validated);
      this._manifest = validated;
      this.manifestUrl = finalUrl;
      return this._manifest;
    }

    async _readLayer(layer, request, signal) {
      const url = appendRequest(new URL(layer.data_source.uri, this.manifestUrl || this.baseUrl).href, request);
      const protocol = new URL(url).protocol;
      if (protocol === "file:") throw externalFileError();
      if (protocol !== "http:" && protocol !== "https:") throw new Error(`layer URL must use HTTP(S) for layer ${layer.id}`);
      const manifestOrigin = new URL(this.manifestUrl || this.baseUrl).origin;
      const allowedOrigins = [...new Set([manifestOrigin, ...this.allowedDataOrigins])];
      if (!allowedOrigins.includes(new URL(url).origin)) {
        throw new Error(`layer URL origin is not allowed for layer ${layer.id}`);
      }
      const response = await fetchWithRetry(this.fetch, url, signal);
      validateFinalHttpUrl(response, url, allowedOrigins, "layer");
      const declaredLength = declaredContentLength(response);
      if (declaredLength !== null && declaredLength > this.limits.max_layer_bytes) {
        throw new Error(`layer ${layer.id} exceeds the configured byte limit`);
      }
      if (!hasViewportParameters(request) && declaredLength !== null
          && declaredLength !== layer.byte_length) {
        throw new Error(`Arrow byte length does not match manifest for layer ${layer.id}`);
      }
      return readLimitedBytes(
        response, this.limits.max_layer_bytes, `layer ${layer.id}`,
      );
    }
  }

  class StaticSceneSource extends FetchSceneSource {
    constructor(options) {
      super(options);
      const pack = options.smallLayerPackV1;
      if (pack !== undefined && (typeof pack !== "string" || !/^layers-[0-9a-f]{64}[.]bin$/.test(pack))) {
        throw new Error("invalid static small-layer pack name");
      }
      this._smallLayerPack = pack;
    }

    async loadManifest(signal) {
      return this._manifest || this._fetchManifest(new URL("manifest.json", this.baseUrl).href, signal);
    }

    async _readLayer(layer, request, signal) {
      if (!this._smallLayerPack) return super._readLayer(layer, request, signal);
      const manifest = await this.loadManifest(signal);
      assertNotAborted(signal);
      if (!this._packSlices) {
        // V1 mirrors the exporter: files up to 4096 bytes are concatenated
        // in canonical manifest order, not paint or loading priority order.
        const slices = new Map();
        let end = 0;
        for (const member of manifest.layers) {
          if (member.byte_length < 1 || member.byte_length > 4096) continue;
          const start = end;
          end += member.byte_length;
          slices.set(member.id, [start, end]);
        }
        if (!slices.size || end > 4 * 1024 * 1024) throw new Error("invalid static small-layer pack size");
        this._packSlices = slices;
        this._packLength = end;
      }
      const slice = this._packSlices.get(layer.id);
      if (!slice) return super._readLayer(layer, request, signal);
      if (hasViewportParameters(request)) throw new Error("static small-layer packs do not support viewport queries");
      if (!this._packedBytes) {
        // A cancelled render cannot poison another render's read. Workers
        // of the same render share one fetch; a later failure can be retried.
        if (!this._packPending || this._packPending.signal !== signal) {
          const url = new URL(this._smallLayerPack, this.manifestUrl).href;
          this._packPending = { signal, promise: this._fetchSmallLayerPack(url, signal) };
        }
        const pending = this._packPending;
        try {
          this._packedBytes = await pending.promise;
        } finally {
          if (this._packPending === pending) this._packPending = null;
        }
      }
      assertNotAborted(signal);
      // BaseSceneSource still validates each canonical stream's exact bytes,
      // integrity, schema and rows; a failed slice has no loose-file fallback.
      return this._packedBytes.subarray(...slice);
    }

    async _fetchSmallLayerPack(url, signal) {
      const origin = new URL(this.manifestUrl).origin;
      const response = await fetchWithRetry(this.fetch, url, signal);
      assertNotAborted(signal);
      validateFinalHttpUrl(response, url, [origin], "small-layer pack");
      const declared = declaredContentLength(response);
      if (declared !== null && declared !== this._packLength) throw new Error("static small-layer pack length mismatch");
      const bytes = await readLimitedBytes(response, this._packLength, "Static small-layer pack");
      if (bytes.byteLength !== this._packLength) throw new Error("static small-layer pack length mismatch");
      return bytes;
    }
  }

  class RemoteSceneSource extends FetchSceneSource {
    constructor(options) {
      super(options);
      if (!options || typeof options.manifestUrl !== "string" || !options.manifestUrl) {
        throw new Error("manifestUrl is required");
      }
      this.remoteManifestUrl = new URL(options.manifestUrl, this.baseUrl).href;
    }

    async loadManifest(signal) {
      return this._manifest || this._fetchManifest(this.remoteManifestUrl, signal);
    }
  }

  class ApiSceneSource extends FetchSceneSource {
    async loadManifest(signal) {
      return this._manifest || this._fetchManifest(new URL("manifest", this.baseUrl).href, signal);
    }

    async loadObjectDetail(objectId, signal) {
      const manifest = await this.loadManifest(signal);
      if (!manifest.capabilities || !manifest.capabilities.catalog_detail) return null;
      if (typeof objectId !== "string" || !objectId
          || objectId === "." || objectId === ".." || /[/\\%]/.test(objectId)) {
        throw new Error("object detail ID must be one path segment");
      }
      const catalogBase = new URL(
        this.options.catalogBaseUrl || "../../catalog/objects/", this.baseUrl,
      );
      if (!catalogBase.pathname.endsWith("/")) catalogBase.pathname += "/";
      const manifestOrigin = new URL(this.manifestUrl || this.baseUrl).origin;
      const allowedOrigins = [...new Set([manifestOrigin, ...this.allowedDataOrigins])];
      if (!allowedOrigins.includes(catalogBase.origin)) {
        throw new Error("object detail URL origin is not allowed");
      }
      const url = new URL(encodeURIComponent(objectId), catalogBase);
      if (url.origin !== catalogBase.origin || !url.pathname.startsWith(catalogBase.pathname)) {
        throw new Error("object detail URL must stay inside the catalog endpoint");
      }
      const response = await fetchWithRetry(this.fetch, url.href, signal);
      const finalUrl = new URL(validateFinalHttpUrl(
        response, url.href, allowedOrigins, "object detail",
      ));
      if (!finalUrl.pathname.startsWith(catalogBase.pathname)) {
        throw new Error("object detail URL must stay inside the catalog endpoint");
      }
      const declaredLength = declaredContentLength(response);
      if (declaredLength !== null && declaredLength > this.limits.max_manifest_bytes) {
        throw new Error("object detail exceeds the configured byte limit");
      }
      const text = await readLimitedText(
        response, this.limits.max_manifest_bytes, "object detail",
      );
      return JSON.parse(text);
    }
  }

  async function collectLayerTable(source, layer, request, signal) {
    const batches = [];
    for await (const batch of source.loadLayer(layer, request, signal)) {
      assertNotAborted(signal);
      batches.push(batch);
    }
    return new (arrow().Table)(batches);
  }

  class ViewportRequestScheduler {
    // Debounce and atomically apply capability-negotiated layer replacements.

    constructor(options) {
      const { source, manifest, applyLayer, debounceMs = 150 } = options || {};
      if (!source || typeof source.loadLayer !== "function") throw new Error("source must implement loadLayer");
      if (!manifest || !manifest.capabilities || !manifest.capabilities.viewport_query) {
        this.enabled = false;
        return;
      }
      if (typeof applyLayer !== "function") throw new Error("applyLayer is required");
      this.enabled = true;
      this.source = source;
      this.manifest = manifest;
      this.applyLayer = applyLayer;
      this.debounceMs = debounceMs;
      this._setTimeout = options.setTimeout || global.setTimeout;
      this._clearTimeout = options.clearTimeout || global.clearTimeout;
      this._AbortController = options.AbortController || global.AbortController;
      if (typeof this._setTimeout !== "function" || typeof this._clearTimeout !== "function") {
        throw new Error("viewport scheduling requires timer functions");
      }
      if (typeof this._AbortController !== "function") throw new Error("viewport scheduling requires AbortController");
      this._states = new Map();
    }

    schedule(request) {
      if (!this.enabled || !hasViewportParameters(request)) return;
      for (const layer of this.manifest.layers) {
        if (layer.coordinate_space !== "data") continue;
        let state = this._states.get(layer.id);
        if (!state) {
          state = { generation: 0, controller: null, timer: null };
          this._states.set(layer.id, state);
        }
        state.generation += 1;
        const generation = state.generation;
        if (state.timer !== null) this._clearTimeout(state.timer);
        if (state.controller) state.controller.abort();
        state.timer = this._setTimeout(async () => {
          state.timer = null;
          const controller = new this._AbortController();
          state.controller = controller;
          try {
            const table = await collectLayerTable(this.source, layer, request, controller.signal);
            if (state.generation === generation && !controller.signal.aborted) {
              await this.applyLayer(layer, table, request);
            }
          } catch (error) {
            if (!(error && error.name === "AbortError")) throw error;
          } finally {
            if (state.controller === controller) state.controller = null;
          }
        }, this.debounceMs);
      }
    }

    cancel() {
      for (const state of this._states.values()) {
        if (state.timer !== null) this._clearTimeout(state.timer);
        if (state.controller) state.controller.abort();
      }
    }
  }

  global.StarplotScene = Object.assign(global.StarplotScene || {}, {
    BaseSceneSource,
    InlineSceneSource,
    StaticSceneSource,
    RemoteSceneSource,
    ApiSceneSource,
    ViewportRequestScheduler,
    collectLayerTable,
    validateManifest,
    assertBusinessMetadataContract,
  });
})(typeof window !== "undefined" ? window : globalThis);
