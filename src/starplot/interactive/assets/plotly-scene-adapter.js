(function (global) {
  "use strict";

  const KIND_TYPES = Object.freeze({
    scatter: "scattergl",
    line: "scatter",
    line_collection: "scattergl",
    polygon: "scatter",
    text: "scatter",
    gradient: "heatmap",
    info_table: "table",
  });
  const LINE_DASH = Object.freeze({
    solid: "solid", "-": "solid",
    dashed: "dash", "--": "dash",
    dotted: "dot", ":": "dot",
    dashdot: "dashdot", "-.": "dashdot",
  });
  const MARKER_SYMBOL = Object.freeze({
    point: "circle",
    circle: "circle",
    square: "square",
    star: "star",
    diamond: "diamond",
    triangle: "triangle-up",
    plus: "cross",
    circle_plus: "circle-cross",
    circle_cross: "circle-x",
    circle_dot: "circle-dot",
    comet: "star-diamond",
    star_4: "star-square",
    // Plotly has no native eight-ray glyph; retain starburst semantics with
    // the same supported filled-star approximation as the Python adapter.
    star_8: "star",
    // Plotly's public marker schema accepts named symbols, not SVG paths. The
    // rendered SVG circle is reshaped after Plotly draws it; see
    // _applyEllipseMarkerTransforms.
    ellipse: "circle",
    circle_crosshair: "circle-cross",
    circle_line: "circle",
    circle_dotted_edge: "circle",
    circle_dotted_rings: "circle-dot",
    square_stripes_diagonal: "square",
    sun: "star",
    ".": "circle",
    "o": "circle",
    "s": "square",
    "*": "star",
    "D": "diamond",
    "^": "triangle-up",
    "+": "cross",
  });
  const GROUP_NAMES = Object.freeze({
    "stars": "Stars",
    "constellations-line": "Constellations",
    "constellations-border": "Borders",
    "constellations-label-name": "Labels",
    "ecliptic-line": "Ecliptic",
    "celestial-equator-line": "Celestial Equator",
    "planet-marker": "Planets",
    "moon-marker": "Moon",
    "sun-marker": "Sun",
    "marker": "Markers",
    "dso": "DSOs",
    "dso_galaxy": "Galaxies",
    "dso_nebula": "Nebulae",
    "dso_open_cluster": "Open Clusters",
    "dso_globular_cluster": "Globular Clusters",
  });
  function traceName(layer, style) {
    let name = "";
    if (style && style.legend_label) {
      name = String(style.legend_label);
    } else {
      const group = String(layer.group_id || "");
      if (GROUP_NAMES[group]) {
        name = GROUP_NAMES[group];
      } else if (group) {
        name = group
          .replace(/[-_]/g, " ")
          .replace(/\b\w/g, (character) => character.toUpperCase());
      }
    }
    return escapePlotlyText(name);
  }
  const MAX_INTERACTIVE_HOVER_POINTS = 100000;
  // Above the per-row hover cap, identity still resolves through a bounded
  // spatial pick grid (_installGridPick) fed by the shared typed columns;
  // per-row customdata/text arrays are only skipped, never silently dropped.
  const gridEntryByTrace = new WeakMap();
  const MAX_SVG_ZORDER_POINTS = 100000;
  // Plotly ScatterGL spends most of its large-scene setup time materializing a
  // per-point colorscale.  Astronomy catalogs normally use a small discrete
  // palette, so split only genuinely dense, non-hoverable layers into a
  // bounded set of colour batches.  Coordinates, sizes, and opacities remain
  // per point; this changes neither Scene nor Arrow data.
  const MIN_DENSE_PALETTE_BATCH_ROWS = 100000;
  const MAX_DENSE_PALETTE_BATCHES = 64;
  const MIN_SCATTERGL_EDGE_ROWS = 1001;
  const layoutEffects = new WeakMap();
  const markerSourceByTrace = new WeakMap();
  const textStrokeByAnnotation = new WeakMap();

  function escapePlotlyText(value) {
    const text = String(value);
    // Most catalog identities and names contain no HTML metacharacters.
    // Avoid five replacement scans for every such hover field.
    if (!/[&<>"']/.test(text)) return text;
    return text
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function safePlotlyText(value) {
    return escapePlotlyText(value).replaceAll("\n", "<br>");
  }

  function layerFailureMessage(layer, error) {
    const message = error && error.message ? String(error.message) : "layer could not be loaded";
    return `Layer ${String(layer.id)} could not be loaded: ${message.replace(/https?:\/\/[^\s)]+/g, "remote data")}`;
  }

  function showLayerFailure(target, layer, error, retry, optional) {
    if (!target || !target.ownerDocument || typeof target.ownerDocument.createElement !== "function") return;
    const document = target.ownerDocument;
    const id = `starplot-layer-error-${String(layer.id).replace(/[^A-Za-z0-9_-]/g, "-")}`;
    let notice = document.getElementById(id);
    if (!notice) {
      notice = document.createElement("div"); notice.id = id; notice.setAttribute("role", "alert");
      notice.style.cssText = "position:absolute;left:1rem;right:1rem;bottom:1rem;padding:.75rem;background:#300;color:#fff;z-index:10";
      target.parentNode && target.parentNode.appendChild(notice);
    }
    notice.replaceChildren();
    const text = document.createElement("span");
    text.textContent = `${optional ? "Warning: " : "Error: "}${layerFailureMessage(layer, error)}`;
    notice.appendChild(text);
    if (typeof retry === "function") {
      const button = document.createElement("button"); button.type = "button"; button.textContent = "Retry";
      button.addEventListener("click", retry, { once: true }); notice.appendChild(document.createTextNode(" ")); notice.appendChild(button);
    }
  }

  function hiddenLayerTrace(layer) {
    if (traceTypeForLayer(layer) === "heatmap") {
      return { type: "heatmap", z: [[null]], hoverinfo: "skip", showscale: false, visible: false };
    }
    return {
      type: "scatter", x: [null], y: [null], mode: "markers",
      hoverinfo: "skip", showlegend: false, visible: false,
    };
  }

  function traceTypeForLayer(layer, forceSvgTracePlane = false, forceSvgMarker = false) {
    if (forceSvgTracePlane && ["scatter", "line_collection"].includes(layer.kind)) return "scatter";
    if (forceSvgMarker && layer.kind === "scatter") return "scatter";
    if (layer.kind === "scatter") {
      return (
        layer.group_id === "stars" || Number(layer.row_count || 0) > 1000
      ) ? "scattergl" : "scatter";
    }
    if (layer.kind === "info_table") return "scatter";
    return KIND_TYPES[layer.kind];
  }

  function column(table, name, required = true) {
    const value = table.getChild(name);
    if (!value) {
      if (required) throw new Error(`Arrow table is missing required column ${name}`);
      return null;
    }
    if (["size", "opacity"].includes(name) && value.type && value.type.dictionary) {
      if (String(value.type.dictionary) !== "Float32"
          || !/^(Int8|Int16)$/.test(String(value.type.indices))) {
        throw new Error(`Arrow numeric dictionary ${name} has unsupported type`);
      }
      const result = new Float32Array(value.length);
      let out = 0;
      for (const data of value.data) {
        if (data.nullCount || data.dictionary.nullCount) {
          throw new Error(`Arrow numeric dictionary ${name} cannot contain nulls`);
        }
        // Arrow slices already slice the indices buffer; data.offset is for
        // validity-bitmaps, not an additional offset into these values.
        const dictionary = data.dictionary.toArray();
        if (!data.values || data.values.length < data.length) {
          throw new Error(`Arrow numeric dictionary ${name} has invalid index buffer`);
        }
        for (let row = 0; row < data.length; row += 1) {
          const index = data.values[row];
          if (index < 0 || index >= dictionary.length || !Number.isFinite(dictionary[index])) {
            throw new Error(`Arrow numeric dictionary ${name} has invalid index or value`);
          }
          result[out++] = dictionary[index];
        }
      }
      return result;
    }
    return value.toArray();
  }

  // The spatial-pick grid only reads a field column when a pick lands, so
  // materializing every row up front (a million decoded strings for a
  // catalog-scale layer) costs time and heap the interaction never uses.
  // The proxy keeps the array-index access shape while the Arrow vector
  // decodes single rows on demand.
  function lazyColumn(table, name) {
    const vector = table.getChild(name);
    if (!vector) return null;
    return new Proxy(vector, {
      get(target, prop) {
        if (typeof prop === "string" && prop !== ""
            && String(Number(prop)) === prop) {
          return target.get(Number(prop));
        }
        const value = target[prop];
        return typeof value === "function" ? value.bind(target) : value;
      },
    });
  }

  // Only admitted business descriptors give Struct/nullable values meaning.
  // This proxy never materializes a row until a native pick asks for it.
  function metadataColumn(table, name, layer, manifest) {
    const declared = manifest.extensions?.business_metadata?.layers[layer.id]?.fields.find(field => field.name === name);
    if (!declared) return lazyColumn(table, name);
    const descriptor = Object.freeze({ ...declared, ...(declared.keys ? { keys: Object.freeze([...declared.keys]) } : {}) });
    const vector = table.getChild(name);
    if (!vector) throw new Error(`missing business column ${name}`);
    function valueAt(row) {
      const value = vector.get(row);
      if (value === null) {
        if (descriptor.nullable) return null;
        throw new Error("nonnullable business metadata is null");
      }
      if (descriptor.kind === "boolean-map") {
        const result = {};
        for (const key of descriptor.keys) {
          const child = value[key];
          if (typeof child !== "boolean") throw new Error("invalid business boolean-map value");
          Object.defineProperty(result, key, { value: child, enumerable: true, writable: true, configurable: true });
        }
        return Object.freeze(result);
      }
      if (descriptor.kind === "safe-integer") {
        const numeric = Number(value);
        if (!Number.isSafeInteger(numeric)) throw new Error("unsafe business integer");
        return numeric;
      }
      return value;
    }
    return new Proxy(vector, { get(target, prop) {
      if (typeof prop === "string" && prop !== "" && String(Number(prop)) === prop) return valueAt(Number(prop));
      const value = target[prop];
      return typeof value === "function" ? value.bind(target) : value;
    } });
  }

  function metadataTooltip(value) {
    if (value && typeof value === "object") return Object.keys(value).map(key => `${escapePlotlyText(key)}: ${value[key] ? "true" : "false"}`).join(", ");
    return escapePlotlyText(value);
  }

  function styleFor(layer, scene) {
    if (layer.style && typeof layer.style === "object") return layer.style;
    if (!layer.style_id) return {};
    const asset = (scene.styles || []).find((item) => item.id === layer.style_id);
    if (!asset) throw new Error(`unknown style id ${layer.style_id} for layer ${layer.id}`);
    return asset.value || {};
  }

  function plotlyColor(value, fallback) {
    return (value && String(value).toLowerCase() !== "none") ? value : fallback;
  }

  function plotlyFontFamily(value, weight) {
    const raw = String(value || "Inter").trim();
    return raw.includes(",") ? raw : `${raw}, Arial, sans-serif`;
  }

  function paletteFor(style, scene) {
    if (!style.palette_id) return [];
    const asset = (scene.palettes || []).find((item) => item.id === style.palette_id);
    if (!asset) throw new Error(`unknown palette id ${style.palette_id}`);
    return asset.colors || [];
  }

  function coordinateRefs(layer, style) {
    if (layer.coordinate_space === "data" && style.xref === "paper" && style.yref === "paper") {
      return ["paper", "paper"];
    }
    if (layer.coordinate_space === "axes") return ["x domain", "y domain"];
    if (layer.coordinate_space === "paper") return ["paper", "paper"];
    return ["x", "y"];
  }

  function clipFor(layer, scene) {
    if (!layer.clip_id) return null;
    const clips = Array.isArray(scene.clips)
      ? scene.clips
      : Object.entries(scene.clips || {}).map(([id, value]) => ({ id, ...value }));
    const clip = clips.find((value) => value.id === layer.clip_id);
    if (!clip) throw new Error(`unknown clip id ${layer.clip_id} for layer ${layer.id}`);
    return clip;
  }

  function decodeCoordinate(layer, table, name) {
    const values = column(table, name);
    const encoding = layer.coordinate_encoding && layer.coordinate_encoding[name];
    if (!encoding || encoding.kind === "absolute-f64"
        || (encoding.origin === 0 && encoding.scale === 1)) return values;
    const result = new Float64Array(values.length);
    for (let index = 0; index < values.length; index += 1) {
      result[index] = values[index] * encoding.scale + encoding.origin;
    }
    return result;
  }

  function pathCoordinates(layer, table) {
    const x = decodeCoordinate(layer, table, "x");
    const y = decodeCoordinate(layer, table, "y");
    const paths = column(table, "path_id");
    let breaks = 0;
    for (let index = 1; index < paths.length; index += 1) {
      if (paths[index] !== paths[index - 1]) breaks += 1;
    }
    if (!breaks) return { x, y };
    const XArray = x instanceof Float32Array && y instanceof Float32Array ? Float32Array : Float64Array;
    const resultX = new XArray(x.length + breaks);
    const resultY = new XArray(y.length + breaks);
    let target = 0;
    for (let index = 0; index < x.length; index += 1) {
      if (index && paths[index] !== paths[index - 1]) {
        resultX[target] = NaN;
        resultY[target] = NaN;
        target += 1;
      }
      resultX[target] = x[index];
      resultY[target] = y[index];
      target += 1;
    }
    return { x: resultX, y: resultY };
  }

  function plotlyLineDash(lineStyle) {
    if (Array.isArray(lineStyle)) return "dash";
    const raw = String(lineStyle || "solid").trim().toLowerCase();
    if (LINE_DASH[raw]) return LINE_DASH[raw];
    // Matplotlib serializes custom dash patterns obtained from an artist as
    // strings such as "(0, (1, 2))" or "(1, [2, 3])".  Plotly cannot
    // represent arbitrary dash arrays, but its named dash is the semantic
    // nearest supported stroke; treating it as solid loses the essential
    // visual distinction.
    if (/^\(.*,.*\)$/.test(raw)) return "dash";
    return "solid";
  }

  function lineStyle(style, strokeScale = 1) {
    const dash = plotlyLineDash(style.line_style);
    const rawWidth = style.width !== undefined ? style.width : (style.edge_width !== undefined ? style.edge_width : 1);
    const rawColor = style.color !== undefined ? style.color : (style.edge_color !== undefined ? style.edge_color : "#777777");
    const color = String(rawColor).toLowerCase() === "none" ? "rgba(0,0,0,0)" : rawColor;
    return {
      color,
      width: Math.max(0.25, Number(rawWidth || 1) * strokeScale),
      dash,
    };
  }

  function discreteColorscale(palette) {
    if (!palette.length) return [[0, "rgba(0,0,0,0)"], [1, "rgba(0,0,0,0)"]];
    if (palette.length === 1) return [[0, palette[0]], [1, palette[0]]];
    const result = [];
    for (let index = 0; index < palette.length; index += 1) {
      result.push([index / palette.length, palette[index]]);
      result.push([(index + 1) / palette.length, palette[index]]);
    }
    result[result.length - 1][0] = 1;
    return result;
  }

  function scatterTrace(layer, table, scene, style, forceSvgTracePlane, strokeScale = 1, markerScale = 1) {
    const palette = paletteFor(style, scene);
    const size = column(table, "size");
    const opacity = column(table, "opacity");
    const colorIndex = column(table, "color_index");
    const useWebgl = traceTypeForLayer(
      { ...layer, row_count: layer.row_count ?? table.numRows },
      forceSvgTracePlane,
      style.symbol === "ellipse",
    ) === "scattergl";
    const markerSize = new Float32Array(size.length);
    const markerOpacity = useWebgl ? new Float32Array(opacity.length) : opacity;
    for (let index = 0; index < size.length; index += 1) {
      const scaled = size[index] * markerScale;
      markerSize[index] = Math.max(scaled, useWebgl ? 1 : 1.5);
      if (useWebgl) {
        // ScatterGL rounds subpixel markers up to one physical pixel. Preserve
        // the Matplotlib marker's area through opacity rather than turning a
        // dense field of fractional stars into fully covered pixels. The 2.0
        // scale factor is the browser-specific empirical calibration; Kaleido
        // uses a different constant because its scattergl rasterizer blends
        // subpixel opacity differently.
        const coverage = Math.min(1, 2.0 * scaled * scaled);
        markerOpacity[index] = opacity[index] * coverage;
      }
    }
    const edgeWidth = useWebgl && Number(layer.row_count ?? table.numRows) < MIN_SCATTERGL_EDGE_ROWS
      ? 0
      : Math.max(0, Number(style.edge_width || 0) * strokeScale);
    const transparent = String(style.fill || "").toLowerCase() === "none";
    const hoverAllowed = layer.interactive
      && Number(layer.row_count ?? table.numRows) <= MAX_INTERACTIVE_HOVER_POINTS;
    const trace = {
      type: useWebgl ? "scattergl" : "scatter",
      x: decodeCoordinate(layer, table, "x"),
      y: decodeCoordinate(layer, table, "y"),
      mode: "markers",
      marker: {
        size: markerSize,
        color: transparent ? "rgba(0,0,0,0)" : colorIndex,
        opacity: markerOpacity,
        symbol: MARKER_SYMBOL[style.symbol || "circle"] || style.symbol || "circle",
        line: {
          color: plotlyColor(style.edge_color, "rgba(0,0,0,0)"),
          width: edgeWidth,
        },
        ...(transparent ? {} : {
          colorscale: discreteColorscale(palette),
          cmin: -0.5,
          cmax: Math.max(0.5, palette.length - 0.5),
          showscale: false,
        }),
      },
      hoverinfo: hoverAllowed ? "text" : "skip",
      name: traceName(layer, style),
      legendgroup: layer.group_id,
      showlegend: Boolean(traceName(layer, style)),
      meta: { starplot_marker_symbol: style.symbol || "circle", ...(style.marker_path ? {
        starplot_marker_path: style.marker_path,
        starplot_marker_path_scale: style.marker_path_scale,
      } : {}), ...(style.marker_edge_dash ? {
        starplot_marker_edge_dash: style.marker_edge_dash,
        starplot_marker_edge_dash_offset: style.marker_edge_dash_offset,
        starplot_marker_edge_width: style.edge_width,
      } : {}) },
    };
    if (hoverAllowed
        && layer.hover_fields && layer.hover_fields.length) {
      const values = layer.hover_fields.map((name) => {
        const result = column(table, name, false);
        if (!result) throw new Error(`interactive layer ${layer.id} is missing hover field ${name}`);
        return result;
      });
      trace.customdata = Array.from({ length: table.numRows }, (_, row) =>
        values.map((items) => typeof items[row] === "string" ? escapePlotlyText(items[row]) : items[row]));
      trace.hovertemplate = layer.hover_fields
        .map((name, index) => `${escapePlotlyText(name)}: %{customdata[${index}]}`)
        .join("<br>") + "<extra></extra>";
      trace.hoverinfo = "all";
    }
    markerSourceByTrace.set(trace, { size, opacity, webgl: useWebgl });
    if (!hoverAllowed && layer.interactive
        && Number(layer.row_count ?? table.numRows) <= NATIVE_MAX_IDENTITY_ROWS) {
      // Past the per-row hover cap the trace stays pick-inert; identity still
      // resolves through the bounded spatial pick grid over shared columns.
      gridEntryByTrace.set(trace, {
        layerId: layer.id, trace, x: trace.x, y: trace.y, size: markerSize,
        rows: null, names: layer.hover_fields || [],
        fieldColumns: (layer.hover_fields || []).map((name) => column(table, name, false)),
        symbol: MARKER_SYMBOL[style.symbol || "circle"] || style.symbol || "circle",
        lineWidth: edgeWidth, grid: null, maxRadiusPx: 0, curveNumber: null,
      });
    }
    if (!useWebgl) trace.zorder = Number(layer.zorder);
    return trace;
  }

  function densePaletteScatterTraces(layer, table, scene, style, forceSvgTracePlane, strokeScale = 1, markerScale = 1) {
    const rowCount = Number(layer.row_count ?? table.numRows);
    const palette = paletteFor(style, scene);
    const transparent = String(style.fill || "").toLowerCase() === "none";
    const useWebgl = traceTypeForLayer(
      { ...layer, row_count: layer.row_count ?? table.numRows },
      forceSvgTracePlane,
      style.symbol === "ellipse",
    ) === "scattergl";
    const hoverAllowed = layer.interactive
      && rowCount <= MAX_INTERACTIVE_HOVER_POINTS;
    const hasCustomdata = hoverAllowed
      && layer.hover_fields && layer.hover_fields.length;
    // SVG layers need their literal trace ordering, and sparse/hoverable data
    // benefits more from one trace than from a palette split.
    if (!useWebgl || transparent || hasCustomdata
        || rowCount < MIN_DENSE_PALETTE_BATCH_ROWS
        || table.numRows < MIN_DENSE_PALETTE_BATCH_ROWS || !palette.length
        || palette.length > MAX_DENSE_PALETTE_BATCHES) {
      return [scatterTrace(
        layer, table, scene, style, forceSvgTracePlane, strokeScale, markerScale,
      )];
    }

    const colorIndex = column(table, "color_index");
    const size = column(table, "size");
    const counts = new Uint32Array(palette.length);
    const maximumScaledSize = new Float64Array(palette.length);
    for (let index = 0; index < colorIndex.length; index += 1) {
      const color = colorIndex[index];
      if (color >= palette.length) {
        return [scatterTrace(
          layer, table, scene, style, forceSvgTracePlane, strokeScale, markerScale,
        )];
      }
      counts[color] += 1;
      maximumScaledSize[color] = Math.max(
        maximumScaledSize[color], size[index] * markerScale,
      );
    }
    const active = [];
    for (let color = 0; color < counts.length; color += 1) if (counts[color]) active.push(color);
    if (active.length < 2 || active.length > MAX_DENSE_PALETTE_BATCHES) {
      return [scatterTrace(
        layer, table, scene, style, forceSvgTracePlane, strokeScale, markerScale,
      )];
    }

    const x = column(table, "x");
    const y = column(table, "y");
    const opacity = column(table, "opacity");
    const xEncoding = layer.coordinate_encoding && layer.coordinate_encoding.x;
    const yEncoding = layer.coordinate_encoding && layer.coordinate_encoding.y;
    const decodeX = xEncoding && xEncoding.kind !== "absolute-f64"
      && (xEncoding.origin !== 0 || xEncoding.scale !== 1);
    const decodeY = yEncoding && yEncoding.kind !== "absolute-f64"
      && (yEncoding.origin !== 0 || yEncoding.scale !== 1);
    const XArray = decodeX ? Float64Array : x.constructor;
    const YArray = decodeY ? Float64Array : y.constructor;
    const offsets = new Uint32Array(counts.length);
    const buckets = new Array(palette.length);
    for (const color of active) {
      const length = counts[color];
      buckets[color] = {
        x: new XArray(length), y: new YArray(length),
        // Plotly accepts a scalar marker diameter.  Preserve subpixel
        // brightness in opacity, but avoid coercing and uploading a row-sized
        // array when every clamped diameter in this color bucket is exactly 1.
        size: maximumScaledSize[color] > 1 ? new Float32Array(length) : null,
        opacity: new Float32Array(length),
        sourceSize: new size.constructor(length),
        sourceOpacity: new opacity.constructor(length),
      };
    }
    for (let index = 0; index < colorIndex.length; index += 1) {
      const color = colorIndex[index];
      const bucket = buckets[color];
      const target = offsets[color];
      bucket.x[target] = decodeX
        ? x[index] * xEncoding.scale + xEncoding.origin : x[index];
      bucket.y[target] = decodeY
        ? y[index] * yEncoding.scale + yEncoding.origin : y[index];
      const scaled = size[index] * markerScale;
      if (bucket.size) bucket.size[target] = Math.max(scaled, 1);
      bucket.opacity[target] = opacity[index] * Math.min(1, 2.0 * scaled * scaled);
      bucket.sourceSize[target] = size[index];
      bucket.sourceOpacity[target] = opacity[index];
      offsets[color] += 1;
    }
    const edgeWidth = Math.max(0, Number(style.edge_width || 0) * strokeScale);
    const name = traceName(layer, style);
    return active.map((color, index) => {
      const bucket = buckets[color];
      const marker = {
        color: palette[color],
        size: bucket.size || 1,
        opacity: bucket.opacity,
        symbol: MARKER_SYMBOL[style.symbol || "circle"] || style.symbol || "circle",
        line: {
          color: plotlyColor(style.edge_color, "rgba(0,0,0,0)"),
          width: edgeWidth,
        },
      };
      const result = {
        type: "scattergl",
        x: bucket.x,
        y: bucket.y,
        mode: "markers",
        marker,
        hoverinfo: hoverAllowed ? "text" : "skip",
        name,
        legendgroup: layer.group_id,
        // A layer represents one legend item even when it is rendered by
        // several GPU batches.
        showlegend: index === 0 && Boolean(name),
        meta: { starplot_marker_symbol: style.symbol || "circle" },
      };
      if (index === 0 && !hoverAllowed && layer.interactive
          && rowCount <= NATIVE_MAX_IDENTITY_ROWS) {
        // The buckets reorder rows per color, so the pick grid indexes the
        // layer-level decoded columns where the pick index IS the row.
        const pickSize = new Float32Array(size.length);
        for (let i = 0; i < size.length; i += 1) {
          pickSize[i] = Math.max(size[i] * markerScale, 1);
        }
        gridEntryByTrace.set(result, {
          layerId: layer.id, trace: result,
          x: decodeCoordinate(layer, table, "x"),
          y: decodeCoordinate(layer, table, "y"),
          size: pickSize, rows: null, names: layer.hover_fields || [],
          fieldColumns: (layer.hover_fields || []).map(
            (field) => lazyColumn(table, field)),
          symbol: marker.symbol, lineWidth: edgeWidth,
          grid: null, maxRadiusPx: 0, curveNumber: null,
        });
      }
      markerSourceByTrace.set(result, {
        size: bucket.sourceSize, opacity: bucket.sourceOpacity, webgl: true,
      });
      return result;
    });
  }

  function lineTrace(layer, table, style, forceSvgTracePlane, strokePixelScale = 1) {
    const coordinates = pathCoordinates(layer, table);
    const type = traceTypeForLayer(layer, forceSvgTracePlane);
    const name = traceName(layer, style);
    let text = null;
    if (
      layer.interaction !== "none"
      && layer.hover_fields
      && layer.hover_fields.includes("name")
      && table.getChild("name")
    ) {
      const names = column(table, "name", false);
      const x = coordinates.x;
      text = [];
      let cursor = 0;
      for (let index = 0; index < x.length; index += 1) {
        if (Number.isNaN(x[index])) {
          text.push(null);
          continue;
        }
        text.push(escapePlotlyText(names[cursor]));
        cursor += 1;
      }
    }
    const trace = {
      type,
      x: coordinates.x,
      y: coordinates.y,
      mode: "lines",
      line: { ...lineStyle(style, strokePixelScale), simplify: false },
      // Plotly's default Douglas-Peucker simplification visibly turns dense
      // horizon/optic clip borders into polygons.  Scene coordinates are
      // already clipped and encoded within the manifest's pixel error budget,
      // so preserve every recorded vertex here.
      opacity: style.alpha === undefined ? 1 : Number(style.alpha),
      hoverinfo: text ? "text" : "none",
      text,
      name,
      legendgroup: layer.group_id,
      showlegend: Boolean(name),
    };
    if (type === "scatter") trace.zorder = Number(layer.zorder);
    return trace;
  }

  function polygonTrace(layer, table, style, strokeScale = 1) {
    const x = decodeCoordinate(layer, table, "x");
    const y = decodeCoordinate(layer, table, "y");
    const polygonIds = column(table, "polygon_id");
    const ringIds = column(table, "ring_id");
    const vertexIndices = column(table, "vertex_index");
    const polygons = new Map();
    for (let index = 0; index < polygonIds.length; index += 1) {
      let rings = polygons.get(polygonIds[index]);
      if (!rings) { rings = new Map(); polygons.set(polygonIds[index], rings); }
      let points = rings.get(ringIds[index]);
      if (!points) { points = []; rings.set(ringIds[index], points); }
      points.push({ x: x[index], y: y[index], vertex: vertexIndices[index] });
    }
    const orderedPolygons = [...polygons.entries()]
      .sort(([left], [right]) => Number(left) - Number(right))
      .map(([polygonId, rings]) => ({
        polygonId,
        rings: [...rings.entries()]
          .sort(([left], [right]) => Number(left) - Number(right))
          .map(([ringId, points], ringIndex) => {
            const ordered = points.sort((left, right) => Number(left.vertex) - Number(right.vertex));
            const area = ordered.reduce((sum, point, index) => {
              const next = ordered[(index + 1) % ordered.length];
              return sum + point.x * next.y - next.x * point.y;
            }, 0) / 2;
            const wantsPositive = ringIndex === 0;
            return {
              ringId,
              points: area !== 0 && (area > 0) !== wantsPositive ? [...ordered].reverse() : ordered,
            };
          }),
      }));
    const [xref, yref] = coordinateRefs(layer, style);
    if (xref !== "x" || yref !== "y") {
      // Keep axes-domain and paper-space polygons aligned with the static Plotly
      // adapter: "x domain"/"y domain" map the axes area, and x3/y3 map paper.
      const shapeXref = xref === "paper" ? "x3" : xref;
      const shapeYref = yref === "paper" ? "y3" : yref;
      const shapes = [];
      for (const polygon of orderedPolygons) {
        let path = "";
        for (const ring of polygon.rings) {
          if (ring.points.length >= 3) path += ` M ${ring.points.map((point) => `${point.x},${point.y}`).join(" L ")} Z`;
        }
        if (path) shapes.push({
          type: "path", path: path.trim(), xref: shapeXref, yref: shapeYref, fillrule: "evenodd",
          fillcolor: plotlyColor(style.fill_color, "rgba(0,0,0,0)"),
          line: { ...lineStyle(style, strokeScale), color: plotlyColor(style.edge_color, "rgba(0,0,0,0)") },
          opacity: style.alpha === undefined ? 1 : Number(style.alpha),
        });
      }
      const trace = hiddenLayerTrace(layer);
      layoutEffects.set(trace, { shapes });
      return trace;
    }
    const pointCount = orderedPolygons.reduce((total, polygon) =>
      total + polygon.rings.reduce((ringTotal, ring) => ringTotal + ring.points.length + 2, 0), 0);
    const resultX = new Float64Array(pointCount);
    const resultY = new Float64Array(pointCount);
    let target = 0;
    for (const polygon of orderedPolygons) {
      for (const ring of polygon.rings) {
        for (const point of ring.points) {
          resultX[target] = point.x; resultY[target] = point.y; target += 1;
        }
        if (ring.points.length) {
          resultX[target] = ring.points[0].x; resultY[target] = ring.points[0].y; target += 1;
        }
        resultX[target] = NaN; resultY[target] = NaN; target += 1;
      }
    }
    return {
      type: "scatter",
      x: resultX.subarray(0, target),
      y: resultY.subarray(0, target),
      mode: "lines",
      fill: style.fill_color && String(style.fill_color).toLowerCase() !== "none" ? "toself" : undefined,
      fillcolor: plotlyColor(style.fill_color, "rgba(0,0,0,0)"),
      line: {
        ...lineStyle(style, strokeScale),
        color: plotlyColor(style.edge_color, "rgba(0,0,0,0)"),
        simplify: false,
      },
      opacity: style.alpha === undefined ? 1 : Number(style.alpha),
      hoverinfo: "none",
      showlegend: false,
      zorder: Number(layer.zorder),
    };
  }

  function textTrace(layer, table, scene, style) {
    const text = Array.from(column(table, "text"), safePlotlyText);
    const x = decodeCoordinate(layer, table, "x");
    const y = decodeCoordinate(layer, table, "y");
    const xOffset = column(table, "x_offset");
    const yOffset = column(table, "y_offset");
    const rotation = column(table, "rotation");
    const styleIds = column(table, "style_id");
    const variants = Array.isArray(style.text_styles) && style.text_styles.length
      ? style.text_styles
      : [style];
    const [xref, yref] = coordinateRefs(layer, style);
    const settings = arguments[4] || {};
    const pointScale = Number(settings.fontPixelScale || 1);
    const annotations = [];
    for (let index = 0; index < text.length; index += 1) {
      const variant = variants[styleIds[index]];
      if (!variant) throw new Error(`text style_id ${styleIds[index]} is not defined for layer ${layer.id}`);
      const horizontal = variant.ha || style.ha || "center";
      const vertical = variant.va || style.va || "center";
      const weight = String(variant.font_weight || style.font_weight || "normal").toLowerCase();
      const fontWeight = ({ normal: 400, bold: 700, light: 300, medium: 500,
        semibold: 600, heavy: 800, "extra bold": 800, black: 900 })[weight]
        ?? (Number.isFinite(Number(weight)) ? Number(weight) : 400);
      const titleTop = Number(style.axes_domain_top);
      const titleY = layer.group_id === "title" && (scene.viewport || {}).margin
        && yref === "paper" && Number.isFinite(titleTop) && titleTop > 0
        ? y[index] / titleTop : y[index];
      annotations.push({
        x: x[index], y: (yref === "paper" && (layer.group_id === "horizon-bottom" || layer.group_id === "horizon-label" || style.footer)
          ? titleY + Number(settings.footerOffset || 0) : titleY), text: text[index],
        showarrow: false, xref, yref,
        xanchor: ["left", "right", "center"].includes(horizontal) ? horizontal : "center",
        yanchor: ({ center: "middle", baseline: "bottom", bottom: "bottom", top: "top" })[vertical] || "middle",
        xshift: Number(variant.xshift ?? style.xshift ?? xOffset[index]) * pointScale,
        yshift: Number(variant.yshift ?? style.yshift ?? yOffset[index]) * pointScale,
        textangle: -Number(rotation[index]),
        font: {
          size: Math.max(8, Number(variant.font_size || style.font_size || 12) * pointScale),
          color: variant.font_color || style.font_color || "#ffffff",
          family: plotlyFontFamily(variant.font_name || style.font_name, weight),
          weight: fontWeight,
          style: ["normal", "italic"].includes(variant.font_style || style.font_style)
            ? (variant.font_style || style.font_style) : "normal",
        },
        opacity: Number(variant.font_alpha ?? style.font_alpha ?? style.alpha ?? 1),
      });
      const strokeColor = variant.stroke_color || style.stroke_color || null;
      const strokeWidth = Number(variant.stroke_width ?? style.stroke_width ?? 0) * pointScale;
      if (strokeColor && strokeWidth > 0) {
        textStrokeByAnnotation.set(annotations[annotations.length - 1], { color: strokeColor, width: strokeWidth });
      }
    }
    const trace = hiddenLayerTrace(layer);
    layoutEffects.set(trace, { annotations });
    return trace;
  }

  function pointInClip(x, y, clip) {
    const points = clip.points || [];
    if (clip.kind === "rect") {
      const xs = points.map((point) => Number(point[0]));
      const ys = points.map((point) => Number(point[1]));
      return x >= Math.min(...xs) && x <= Math.max(...xs)
        && y >= Math.min(...ys) && y <= Math.max(...ys);
    }
    if (clip.kind !== "polygon" || points.length < 3) {
      throw new Error(`unsupported clip geometry kind ${clip.kind}`);
    }
    let inside = false;
    for (let index = 0, previous = points.length - 1; index < points.length; previous = index, index += 1) {
      const xi = Number(points[index][0]), yi = Number(points[index][1]);
      const xj = Number(points[previous][0]), yj = Number(points[previous][1]);
      if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) inside = !inside;
    }
    return inside;
  }

  function gradientTrace(layer, scene, style) {
    const bounds = (scene.viewport && scene.viewport.data_bounds) || {};
    const rawBounds = [bounds.x_min, bounds.x_max, bounds.y_min, bounds.y_max];
    if (rawBounds.some((value) => typeof value !== "number" || !Number.isFinite(value))) return null;
    const [xMin, xMax, yMin, yMax] = rawBounds;
    const direction = style.direction || "linear";
    if (!["linear", "radial", "mollweide"].includes(direction)) {
      throw new Error(`unsupported gradient direction: ${direction}`);
    }
    if (!Array.isArray(style.color_stops) || style.color_stops.length < 2) {
      throw new Error(`gradient layer ${layer.id} requires at least two color stops`);
    }
    const clip = clipFor(layer, scene);
    const radial = direction === "radial";
    const rows = direction === "linear" ? (clip ? 512 : 2000) : 512;
    const columns = direction === "linear" ? (clip ? 512 : 2) : 512;
    const x = new Float64Array(columns), y = new Float64Array(rows);
    for (let index = 0; index < columns; index += 1) x[index] = xMin + (xMax - xMin) * index / Math.max(1, columns - 1);
    for (let index = 0; index < rows; index += 1) y[index] = yMin + (yMax - yMin) * index / Math.max(1, rows - 1);
    const z = new Array(rows);
    for (let row = 0; row < rows; row += 1) {
      z[row] = new Float32Array(columns);
      for (let col = 0; col < columns; col += 1) {
        let value;
        let valid = true;
        if (radial) {
          const clipXs = clip ? clip.points.map((point) => Number(point[0])) : [xMin, xMax];
          const clipYs = clip ? clip.points.map((point) => Number(point[1])) : [yMin, yMax];
          const clipXMin = Math.min(...clipXs), clipXMax = Math.max(...clipXs);
          const clipYMin = Math.min(...clipYs), clipYMax = Math.max(...clipYs);
          const defaultCenter = [(clipXMin + clipXMax) / 2, (clipYMin + clipYMax) / 2];
          const defaultRadius = clip
            ? Math.min(clipXMax - clipXMin, clipYMax - clipYMin) / 2
            : Math.max(
              Math.abs(xMax - defaultCenter[0]), Math.abs(yMax - defaultCenter[1]),
            );
          const center = style.center || defaultCenter;
          const resolvedRadius = Math.max(
            Number(style.radius === undefined || style.radius === null ? defaultRadius : style.radius),
            1e-9,
          );
          const radiusSquared = ((x[col] - Number(center[0])) / resolvedRadius) ** 2
            + ((y[row] - Number(center[1])) / resolvedRadius) ** 2;
          value = Math.min(1, radiusSquared);
          // Match the Python adapter: an explicit clip is the radial mask.
          // Without a clip, the resolved radius defines the circular mask.
          valid = clip ? true : radiusSquared <= 1;
        } else if (direction === "mollweide") {
          const xNormalized = 2 * col / Math.max(1, columns - 1) - 1;
          const yNormalized = 2 * row / Math.max(1, rows - 1) - 1;
          const theta = Math.asin(Math.max(-1, Math.min(1, yNormalized)));
          const cosTheta = Math.cos(theta);
          const longitude = Math.abs(cosTheta) > 1e-12 ? Math.PI * xNormalized / cosTheta : Infinity;
          const latitude = Math.asin(Math.max(-1, Math.min(1, (2 * theta + Math.sin(2 * theta)) / Math.PI)));
          const cosLatitude = Math.cos(latitude);
          const equatorial = [
            cosLatitude * Math.cos(longitude),
            -cosLatitude * Math.sin(longitude),
            -Math.sin(latitude),
          ];
          const galacticZ = -0.8676661490190047 * equatorial[0]
            + -0.1980763734312015 * equatorial[1]
            + 0.4559837761750669 * equatorial[2];
          value = (Math.asin(Math.max(-1, Math.min(1, galacticZ))) + Math.PI / 2) / Math.PI;
          valid = Math.abs(yNormalized) <= 1 && Math.abs(longitude) <= Math.PI && Math.abs(cosTheta) > 1e-12;
        } else value = row / Math.max(1, rows - 1);
        if (clip && !pointInClip(x[col], y[row], clip)) valid = false;
        z[row][col] = valid ? value : NaN;
      }
    }
    let colorscale = style.color_stops.map((stop) => [Number(stop[0]), String(stop[1])]);
    if (radial) {
      const positions = colorscale.map((stop) => stop[0] / 2);
      positions[positions.length - 1] = 1;
      colorscale = colorscale.map((stop, index) => [1 - positions[index], stop[1]]).reverse();
    }
    return {
      type: "heatmap", x, y, z,
      colorscale,
      zmin: 0, zmax: 1, zsmooth: direction === "linear" ? false : "best",
      showscale: false, hoverinfo: "skip", showlegend: false,
    };
  }

  function infoTableTrace(layer, table, style, scene, settings) {
    const columns = Array.from(column(table, "column"), escapePlotlyText);
    const values = Array.from(column(table, "value"), escapePlotlyText);
    const widths = Array.from(column(table, "width"), (value) => Math.max(0, Number(value)));
    const count = Math.min(columns.length, values.length);
    if (!count) return hiddenLayerTrace(layer);
    const total = widths.slice(0, count).reduce((sum, value) => sum + value, 0);
    const normalized = widths.slice(0, count).map((value) => total > 0 ? value / total : 1 / count);
    const lineColor = style.line_color || "#999999";
    const background = style.background_color || (scene.viewport && scene.viewport.paper_background) || "#ffffff";
    const fontScale = (settings && settings.fontPixelScale) || 1;
    const baseSize = Number(style.font_size || 12);
    const headerSize = Math.max(11, baseSize * 1.2 * fontScale);
    const valueSize = Math.max(10, baseSize * fontScale);
    const shapes = [{ type: "rect", xref: "paper", yref: "paper", x0: 0, x1: 1, y0: -0.09, y1: -0.01, line: { color: lineColor, width: 1 }, fillcolor: background, layer: "above" }];
    const annotations = [];
    let left = 0;
    for (let index = 0; index < count; index += 1) {
      const right = left + normalized[index];
      if (index) shapes.push({ type: "line", xref: "paper", yref: "paper", x0: left, x1: left, y0: -0.09, y1: -0.01, line: { color: lineColor, width: 1 }, layer: "above" });
      for (const [text, y, size] of [[`<b>${columns[index]}</b>`, -0.03, headerSize], [values[index], -0.068, valueSize]]) {
        annotations.push({ x: (left + right) / 2, y, xref: "paper", yref: "paper", text, showarrow: false, xanchor: "center", yanchor: "middle", font: { size, color: style.font_color || "#111111", family: style.font_name || "Inter, Arial, sans-serif" }, opacity: Number(style.font_alpha ?? 1) });
      }
      left = right;
    }
    const trace = hiddenLayerTrace(layer);
    layoutEffects.set(trace, { shapes, annotations, marginBottom: 105 });
    return trace;
  }

  function layerToPlotlyTrace(layer, table, scene, options) {
    if (!KIND_TYPES[layer.kind]) throw new Error(`unsupported Scene kind: ${layer.kind}`);
    const settings = options || {};
    const style = styleFor(layer, scene);
    clipFor(layer, scene);
    let trace;
    if (layer.kind === "scatter") trace = scatterTrace(layer, table, scene, style, settings.forceSvgTracePlane, settings.strokePixelScale, settings.markerScale);
    else if (layer.kind === "line" || layer.kind === "line_collection") trace = lineTrace(layer, table, style, settings.forceSvgTracePlane, settings.strokePixelScale);
    else if (layer.kind === "polygon") trace = polygonTrace(layer, table, style, settings.strokePixelScale);
    else if (layer.kind === "text") trace = textTrace(layer, table, scene, style, settings);
    else if (layer.kind === "gradient") trace = gradientTrace(layer, scene, style) || hiddenLayerTrace(layer);
    else trace = infoTableTrace(layer, table, style, scene, settings);
    const [xref, yref] = coordinateRefs(layer, style);
    if (["scatter", "line", "line_collection", "polygon"].includes(layer.kind)
        && (xref !== "x" || yref !== "y")) {
      trace.xaxis = xref === "paper" ? "x3" : "x2";
      trace.yaxis = yref === "paper" ? "y3" : "y2";
      trace.cliponaxis = false;
    }
    trace.meta = {
      ...(trace.meta || {}),
      starplot_layer_id: layer.id,
      starplot_zorder: layer.zorder,
      xref,
      yref,
      clip_id: layer.clip_id || null,
    };
    return trace;
  }

  function layerToPlotlyTraces(layer, table, scene, options) {
    const settings = options || {};
    let traces;
    if (layer.kind === "scatter") {
      const style = styleFor(layer, scene);
      clipFor(layer, scene);
      const [xref, yref] = coordinateRefs(layer, style);
      traces = densePaletteScatterTraces(
        layer, table, scene, style, settings.forceSvgTracePlane, settings.strokePixelScale, settings.markerScale,
      ).map((trace) => {
        if (xref !== "x" || yref !== "y") {
          trace.xaxis = xref === "paper" ? "x3" : "x2";
          trace.yaxis = yref === "paper" ? "y3" : "y2";
          trace.cliponaxis = false;
        }
        trace.meta = {
          ...(trace.meta || {}), starplot_layer_id: layer.id,
          starplot_zorder: layer.zorder, xref, yref, clip_id: layer.clip_id || null,
        };
        return trace;
      });
    } else {
      traces = [layerToPlotlyTrace(layer, table, scene, options)];
    }

    // Normalize legend visibility so it matches the Python adapter: a named
    // trace appears once and only if its name is in the allowed label list.
    const viewport = scene.viewport || {};
    const legendLabels = (viewport.legend_labels || []).map(escapePlotlyText);
    const shown = settings.shownLegendNames;
    const allowLegend = Boolean(viewport.show_legend || viewport.showlegend);
    for (const trace of traces) {
      if (!allowLegend || !trace.showlegend) {
        trace.showlegend = false;
        continue;
      }
      const name = trace.name || "";
      if (!name || !legendLabels.includes(name) || (shown && shown.has(name))) {
        trace.showlegend = false;
      } else if (shown) {
        shown.add(name);
      }
    }
    return traces;
  }

  function placeholder(layer, forceSvgTracePlane) {
    return {
      type: traceTypeForLayer(layer, forceSvgTracePlane),
      visible: false,
      meta: { starplot_layer_id: layer.id, starplot_zorder: layer.zorder },
    };
  }

  function sceneLayout(scene, options = {}) {
    const viewport = scene.viewport || {};
    const bounds = viewport.data_bounds || {};
    const clips = Array.isArray(scene.clips)
      ? scene.clips
      : Object.entries(scene.clips || {}).map(([id, value]) => ({ id, ...value }));
    const plotClip = clips.find((c) => c.id === "plot");
    const axesBg = viewport.axes_background || "#ffffff";
    const shapes = [];
    const gradientOwnsPlotBackground = scene.layers.some((layer) =>
      layer.kind === "gradient" && layer.clip_id === "plot",
    );
    if (!gradientOwnsPlotBackground && plotClip && plotClip.points && plotClip.points.length >= 3) {
      // For non-rectangular clips, make the rectangular axes background
      // transparent and fill only the clip region with the axes color.  A
      // clipped gradient already paints that region.  Using a Plotly layout
      // shape underneath it creates a visibly faceted dark rim in circular
      // optic views, so do not duplicate the background in that case.
      const pts = plotClip.points;
      const ringPath = pts.map((p, i) =>
        (i === 0 ? "M" : "L") + Number(p[0]) + "," + Number(p[1])
      ).join(" ") + " Z";
      shapes.push({
        type: "path", path: ringPath, xref: "x", yref: "y",
        fillcolor: axesBg, line: { width: 0 }, layer: "below",
      });
    }
    const fontPixelScale = Number(options.fontPixelScale || 1);
    const scaledLegendFont = (value, fallback) => {
      const numeric = Number(value);
      return Math.max(8, (Number.isFinite(numeric) ? numeric : fallback) * fontPixelScale);
    };
    const legendFontColor = viewport.legend_font_color || "#ffffff";
    const legendTitle = viewport.legend_title == null
      ? null : escapePlotlyText(viewport.legend_title);
    const legend = {
      bgcolor: viewport.legend_background_color || "rgba(0,0,0,0.5)",
      bordercolor: viewport.legend_border_color || "rgba(255,255,255,0.2)",
      borderwidth: 1,
      font: {
        color: legendFontColor,
        size: scaledLegendFont(viewport.legend_font_size, 11),
        family: viewport.legend_font_name || "DejaVu Sans",
      },
      grouptitlefont: {
        color: legendFontColor,
        size: scaledLegendFont(viewport.legend_title_font_size, 11),
        family: viewport.legend_title_font_name || viewport.legend_font_name || "DejaVu Sans",
        weight: viewport.legend_title_font_weight || "normal",
        style: ["normal", "italic"].includes(viewport.legend_title_font_style) ? viewport.legend_title_font_style : "normal",
      },
    };
    if (viewport.magnitude_scale) {
      legend.tracegroupgap = Math.round(66 * fontPixelScale);
      legend.itemwidth = Math.max(30, Math.round(165 * fontPixelScale));
      legend.x = 1.026;
      legend.xanchor = "left";
    } else if (viewport.legend_position) {
      const position = viewport.legend_position;
      for (const key of ["x", "y"]) {
        if (typeof position[key] === "number" && Number.isFinite(position[key])) legend[key] = position[key];
      }
      if (["left", "center", "right"].includes(position.xanchor)) legend.xanchor = position.xanchor;
      if (["top", "middle", "bottom"].includes(position.yanchor)) legend.yanchor = position.yanchor;
      if (["h", "v"].includes(position.orientation)) legend.orientation = position.orientation;
    }
    if (legendTitle) {
      legend.title = {
        text: legendTitle,
        side: "top",
        font: { ...legend.grouptitlefont },
      };
    }
    return {
      // Matplotlib's transparent figure exports are composited against the
      // comparison page's white canvas.  Do the same instead of painting the
      // style's dark figure colour outside the projected axes.
      paper_bgcolor: viewport.transparent ? "#ffffff" : (viewport.paper_background || "#ffffff"),
      plot_bgcolor: plotClip ? "rgba(0,0,0,0)" : axesBg,
      xaxis: {
        range: bounds.x_min === undefined ? undefined : [bounds.x_min, bounds.x_max],
        showgrid: false, zeroline: false, scaleanchor: "y", scaleratio: 1, constrain: "domain", showticklabels: false, showline: false,
      },
      yaxis: {
        range: bounds.y_min === undefined ? undefined : [bounds.y_min, bounds.y_max],
        showgrid: false, zeroline: false, constrain: "domain", showticklabels: false, showline: false,
        domain: options.yDomain,
      },
      xaxis2: { range: [0, 1], overlaying: "x", visible: false, fixedrange: true },
      yaxis2: { range: [0, 1], overlaying: "y", visible: false, fixedrange: true },
      xaxis3: { range: [0, 1], domain: [0, 1], overlaying: "x", visible: false, fixedrange: true },
      yaxis3: { range: [0, 1], domain: [0, 1], overlaying: "y", visible: false, fixedrange: true },
      showlegend: Boolean(viewport.show_legend || viewport.showlegend),
      legend,
      margin: { autoexpand: false, ...(options.margin || viewport.margin || { l: 10, r: 10, t: 10, b: 10 }) },
      annotations: [],
      shapes,
    };
  }

  function magnitudeScaleTraces(scene, metrics = {}) {
    const viewport = scene.viewport || {};
    if (!Boolean(viewport.show_legend || viewport.showlegend)) return [];
    const scale = viewport.magnitude_scale;
    if (!scale || !Array.isArray(scale.labels) || !Array.isArray(scale.sizes)) return [];
    const count = Math.min(scale.labels.length, scale.sizes.length, 64);
    const fontPixelScale = Number(metrics.fontPixelScale || 1);
    const title = escapePlotlyText(scale.title || "Star Magnitude");
    const traces = [];
    for (let index = 0; index < count; index += 1) {
      const rawSize = Number(scale.sizes[index]);
      if (!Number.isFinite(rawSize) || rawSize < 0) continue;
      traces.push({
        type: "scatter",
        x: [null],
        y: [null],
        mode: "markers",
        marker: {
          symbol: "circle",
          size: [Math.max(1.5, rawSize * fontPixelScale)],
          color: scale.color || "#000000",
          line: { color: scale.edge_color || "#000000", width: 0 },
        },
        name: escapePlotlyText(scale.labels[index]),
        legendgroup: `star-magnitude-scale-${index}`,
        legendgrouptitle: index === 0 ? { text: title } : undefined,
        legendrank: 2000 + index,
        showlegend: true,
        hoverinfo: "skip",
        meta: { starplot_ui: "magnitude-scale" },
      });
    }
    return traces;
  }

  function _estimatedResponsiveAxesWidth(viewport, margin, target, yDomain) {
    if (!target || typeof target.getBoundingClientRect !== "function") return null;
    const rect = target.getBoundingClientRect();
    const availableWidth = Number(rect.width) - Number(margin.l || 0) - Number(margin.r || 0);
    const availableHeight = Number(rect.height) - Number(margin.t || 0) - Number(margin.b || 0);
    if (!(availableWidth > 0) || !(availableHeight > 0)) return null;
    const bounds = viewport.data_bounds || {};
    const xRange = Math.abs(Number(bounds.x_max) - Number(bounds.x_min));
    const yRange = Math.abs(Number(bounds.y_max) - Number(bounds.y_min));
    if (!(xRange > 0) || !(yRange > 0)) return availableWidth;
    const domain = yDomain || [0, 1];
    const domainHeight = availableHeight * Math.abs(Number(domain[1]) - Number(domain[0]));
    // xaxis is scale-anchored to y with scaleratio=1.  Plotly therefore uses
    // the smaller of the available paper width and the width implied by the
    // y-axis pixel scale.  Predict that width before constructing dense marker
    // arrays so the normal render does not resend them in a corrective restyle.
    return Math.min(availableWidth, domainHeight * xRange / yRange);
  }

  function renderingMetrics(scene, tables, target) {
    const viewport = scene.viewport || {};
    const hasRecordedViewportMargin = Boolean(viewport.margin);
    let footerOffset = 0;
    for (const layer of scene.layers) {
      if (layer.group_id !== "horizon-bottom" || !tables.has(layer.id)) continue;
      const table = tables.get(layer.id);
      const y = decodeCoordinate(layer, table, "y");
      for (const value of y) footerOffset = Math.max(footerOffset, -Number(value));
    }
    footerOffset = Math.max(0, footerOffset);
    const hasGridLabels = scene.layers.some((layer) => layer.group_id === "gridlines-label");
    const sideMargin = footerOffset && hasGridLabels ? 50 : 10;
    const dpi = Number(viewport.dpi || 100);
    // The Scene's target_axes_width is the Matplotlib source width by default
    // (the export does not know the browser container size).  For responsive
    // rendering, infer Plotly's scale-anchored axes width from the container,
    // margins, and data aspect ratio so fonts, strokes, and markers start at
    // the rendered scale instead of requiring a dense corrective restyle.
    const margin = footerOffset && !hasRecordedViewportMargin
      ? { l: sideMargin, r: sideMargin, t: 30, b: 10, autoexpand: false }
      : (viewport.margin || { l: 10, r: 10, t: 10, b: 10, autoexpand: false });
    let yDomain = footerOffset && !hasRecordedViewportMargin
      ? [footerOffset, 1]
      : undefined;
    const titleTops = scene.layers
      .filter((layer) => layer.group_id === "title")
      .map((layer) => Number(styleFor(layer, scene).axes_domain_top))
      .filter((top) => Number.isFinite(top) && top > 0 && top <= 1);
    if (titleTops.length && !hasRecordedViewportMargin) {
      const bottom = yDomain ? yDomain[0] : 0;
      const top = Math.min(yDomain ? yDomain[1] : 1, ...titleTops);
      if (top > bottom) yDomain = [bottom, top];
    }
    const sourceAxesWidth = Number(viewport.source_axes_width || viewport.reference_width || 1);
    const compiledTargetAxesWidth = Number(viewport.target_axes_width || sourceAxesWidth);
    // Explicit compile widths describe the compiled marker sizes, not the
    // final scale-anchored axis domain. For WebGL scatter-only scenes, source
    // marker arrays are retained for resize, so predict the actual width
    // before react. Decorated legacy scenes retain their compile-width
    // baseline: clamped annotation/legend/stroke sizes cannot be recovered
    // from a smaller predicted baseline when the window grows later.
    const targetsEqualSource = Math.abs(compiledTargetAxesWidth - sourceAxesWidth)
      <= Math.max(1e-6, 1e-6 * Math.max(Math.abs(compiledTargetAxesWidth), Math.abs(sourceAxesWidth)));
    const scatterOnly = scene.layers.every(layer => layer.kind === "scatter"
      && traceTypeForLayer(layer) === "scattergl" && styleFor(layer, scene).symbol !== "ellipse")
      && !viewport.show_legend && !viewport.showlegend;
    const estimatedAxesWidth = targetsEqualSource || scatterOnly
      ? _estimatedResponsiveAxesWidth(viewport, margin, target, yDomain) : null;
    const targetAxesWidth = estimatedAxesWidth > 0 ? estimatedAxesWidth : compiledTargetAxesWidth;
    const widthScale = (targetAxesWidth / sourceAxesWidth) || 1;
    // Scene text originates in a high-resolution Matplotlib canvas.  Convert
    // points to source pixels, then scale to the compiled browser viewport.
    const fontPixelScale = (dpi / 72) * widthScale;
    return {
      footerOffset: hasRecordedViewportMargin ? 0 : footerOffset,
      fontPixelScale,
      widthScale,
      margin,
      // Strokes and text are both specified in Matplotlib points.  The
      // source-to-viewport ratio is already included in fontPixelScale.
      strokePixelScale: fontPixelScale,
      // Marker sizes are calibrated to source axes pixels by the Scene
      // compiler, so they only need the source-to-viewport ratio (no
      // point-to-pixel conversion) to render at the compiled width.
      // Scatter sizes were already calibrated by SceneCompiler for
      // compiledTargetAxesWidth.  Scale from that compiled width to the
      // current rendered axes width; using sourceAxesWidth here applies the
      // explicit export-width ratio twice.
      markerScale: (targetAxesWidth / compiledTargetAxesWidth) || 1,
      yDomain,
    };
  }

  function restyleUpdate(trace) {
    const update = {};
    for (const [name, value] of Object.entries(trace)) update[name] = [value];
    update.visible = [trace.visible === false ? false : true];
    return update;
  }

  function assertNotAborted(signal) {
    if (signal && signal.aborted) {
      const error = new Error("The operation was aborted");
      error.name = "AbortError";
      throw signal.reason || error;
    }
  }

  function afterFinalPaint() {
    const frame = typeof global.requestAnimationFrame === "function"
      ? global.requestAnimationFrame.bind(global)
      : (callback) => callback();
    return new Promise((resolve) => frame(() => frame(resolve)));
  }

  function polygonTableHasHoles(table) {
    const polygonIds = column(table, "polygon_id");
    const ringIds = column(table, "ring_id");
    const firstRingByPolygon = new Map();
    for (let index = 0; index < polygonIds.length; index += 1) {
      const polygonId = polygonIds[index];
      if (!firstRingByPolygon.has(polygonId)) firstRingByPolygon.set(polygonId, ringIds[index]);
      else if (firstRingByPolygon.get(polygonId) !== ringIds[index]) return true;
    }
    return false;
  }

  function needsSvgZorderPlane(slots, svgOnlyLayerIds = new Set()) {
    const traceType = (layer) => traceTypeForLayer(
      layer, false, svgOnlyLayerIds.has(layer.id),
    );
    const glLayers = slots.filter((layer) => traceType(layer) === "scattergl");
    if (!glLayers.length) return false;
    // Plotly puts WebGL canvases on a separate paint plane.  A chart mixing
    // them with ordinary SVG geometry can hide SVG layers regardless of Scene
    // zorder (for example an optic-FOV circle below stars).  For charts small
    // enough for SVG, preserve the canonical one-plane ordering instead.
    const hasSvgGeometry = slots.some((layer) => ["scatter", "line", "polygon"].includes(layer.kind)
      && traceType(layer) !== "scattergl");
    const largestGlLayer = Math.max(...glLayers.map((layer) => Number(layer.row_count || 0)));
    return hasSvgGeometry && largestGlLayer <= MAX_SVG_ZORDER_POINTS;
  }

  function normalizeSvgZorders(slots, traces, enabled) {
    if (!enabled) return;
    // Plotly interprets a negative SVG zorder as a request to paint beneath
    // its canvas traces.  Scene uses large negative values for a gradient's
    // background, then grid/FOV geometry above it.  Re-rank only the SVG
    // plane so its relative Scene ordering survives without falling behind
    // the gradient canvas.
    let zorder = 0;
    for (const layer of slots) {
      const layerTraces = traces.get(layer.id) || [];
      for (const trace of layerTraces) if (trace.type === "scatter") trace.zorder = zorder;
      zorder += 1;
    }
  }

  // -- Scale-correction helpers ------------------------------------------------
  // Plotly's scaleanchor constrains the axes domain to keep axes square inside
  // a non-square container.  renderingMetrics uses the container width as a
  // proxy for the axes width, which overestimates for circular projections.
  // After Plotly.react, we measure the actual axes domain and restyle
  // fonts/markers/strokes to the corrected scale.  The same logic runs on
  // window resize via a debounced handler.

  function _actualAxesSize(fullLayout) {
    if (!fullLayout || !fullLayout.xaxis || !fullLayout.width) return null;
    const plotAreaWidth = fullLayout.width - (fullLayout.margin.l || 0) - (fullLayout.margin.r || 0);
    const plotAreaHeight = fullLayout.height - (fullLayout.margin.t || 0) - (fullLayout.margin.b || 0);
    const xDom = fullLayout.xaxis.domain || [0, 1];
    const yDom = fullLayout.yaxis.domain || [0, 1];
    const axesW = plotAreaWidth * (xDom[1] - xDom[0]);
    const axesH = plotAreaHeight * (yDom[1] - yDom[0]);
    return axesW;
  }

  function _collectTextStrokes(layout, orderedEffects) {
    // Build an array of { color, width } parallel to layout.annotations so
    // we can re-apply strokes after restyle without relying on the original
    // annotation object identity (which is lost when relayout replaces them).
    const strokes = new Array((layout.annotations || []).length).fill(null);
    let offset = 0;
    for (const effects of orderedEffects) {
      const anns = effects.annotations || [];
      for (let i = 0; i < anns.length; i++) {
        const stroke = textStrokeByAnnotation.get(anns[i]);
        if (stroke) strokes[offset + i] = stroke;
      }
      offset += anns.length;
    }
    return strokes;
  }

  function _polygonShapeIndices(layout, orderedEffects) {
    // Return indices into layout.shapes that came from polygon effects (so
    // we can relayout their line.width on scale correction).
    const indices = [];
    let offset = layout.shapes.length - orderedEffects.reduce(
      (sum, e) => sum + (e.shapes || []).length, 0,
    );
    for (const effects of orderedEffects) {
      const shapes = effects.shapes || [];
      for (let i = 0; i < shapes.length; i++) {
        if (shapes[i].line && typeof shapes[i].line.width === "number") {
          indices.push(offset + i);
        }
      }
      offset += shapes.length;
    }
    return indices;
  }

  function _applyAnnotationStrokes(target, correctionState) {
    const { layout, textStrokes, correctedFontPixelScale, metrics } = correctionState;
    if (!textStrokes || !textStrokes.length) return;
    const scaleRatio = correctedFontPixelScale != null && metrics.fontPixelScale > 0
      ? correctedFontPixelScale / metrics.fontPixelScale
      : 1;
    const nodes = target.querySelectorAll(".annotation-text");
    nodes.forEach((node, index) => {
      const stroke = textStrokes[index];
      if (!stroke || !stroke.color || stroke.width <= 0) return;
      node.style.stroke = stroke.color;
      node.style.strokeWidth = `${stroke.width * scaleRatio}px`;
      node.style.paintOrder = "stroke fill";
    });
  }

  function _applyEllipseMarkerTransforms(target) {
    if (!target || typeof target.querySelectorAll !== "function") return;
    const fullData = target._fullData || [];
    target.querySelectorAll("g.trace").forEach((traceNode) => {
      const traceIndex = traceNode.__data__ && traceNode.__data__[0]
        && traceNode.__data__[0].trace && traceNode.__data__[0].trace.index;
      const trace = fullData[traceIndex];
      if (!trace || !trace.meta || trace.meta.starplot_marker_symbol !== "ellipse"
          || trace.meta.starplot_marker_path) return;
      traceNode.querySelectorAll("path.point").forEach((point) => {
        const transform = point.getAttribute("transform");
        if (!transform) return;
        const baseTransform = transform.replace(/ rotate\(-?15\) scale\(1 0\.5\)$/, "");
        point.setAttribute("transform", `${baseTransform} rotate(-15) scale(1 0.5)`);
        point.setAttribute("vector-effect", "non-scaling-stroke");
      });
    });
  }

  function _applyLegendSymbolScale(target, scene) {
    if (!scene.viewport.magnitude_scale || !target || typeof target.querySelectorAll !== "function") return;
    const traces = new Map((target._fullData || []).filter((trace) => trace.showlegend)
      .map((trace) => [String(trace.name), trace]));
    target.querySelectorAll("g.legend g.traces").forEach((row) => {
      const label = row.querySelector("text.legendtext");
      const name = label && label.getAttribute("data-unformatted");
      const trace = traces.get(name);
      if (!trace || !trace.marker) return;
      const rawSize = Array.isArray(trace.marker.size) || ArrayBuffer.isView(trace.marker.size)
        ? Number(trace.marker.size[0]) : Number(trace.marker.size);
      if (!(rawSize > 0)) return;
      const desired = Math.min(80, rawSize * (trace.meta && trace.meta.starplot_ui === "magnitude-scale" ? 0.5 : 1));
      row.querySelectorAll("path.scatterpts").forEach((symbol) => {
        const box = symbol.getBBox();
        if (!(box.width > 0)) return;
        const base = symbol.dataset.starplotBaseTransform || symbol.getAttribute("transform") || "";
        symbol.dataset.starplotBaseTransform = base;
        const factor = desired / box.width;
        symbol.setAttribute("transform", `${base} scale(${factor})`);
        symbol.setAttribute("vector-effect", "non-scaling-stroke");
      });
    });
  }

  function markerPathString(path, scale = 1) {
    const commands = { 1: ["M", 2], 2: ["L", 2], 3: ["Q", 4], 4: ["C", 6], 79: ["Z", 2] };
    const segments = (path || []).map((segment) => {
      const command = commands[segment.code], points = segment.vertices;
      if (!command || !Array.isArray(points) || points.length !== command[1] || !points.every(Number.isFinite)) return null;
      return command[0] === "Z" ? "Z" : command[0] + points.map((point) => point * scale).join(",");
    });
    return segments.length && segments.every((segment) => segment != null) ? segments.join(" ") : null;
  }

  function _applyRecordedMarkerPaths(target) {
    if (!target || typeof target.querySelectorAll !== "function") return;
    const data = target._fullData || [];
    target.querySelectorAll("g.trace").forEach((node) => {
      const index = node.__data__?.[0]?.trace?.index;
      const trace = data[index], meta = trace && trace.meta;
      if (!meta || !trace.marker) return;
      const dash = meta.starplot_marker_edge_dash;
      if (Array.isArray(dash) && dash.length && dash.every((value) => Number.isFinite(value) && value >= 0)) {
        const ratio = Number(trace.marker.line?.width) / Number(meta.starplot_marker_edge_width);
        if (Number.isFinite(ratio) && ratio > 0) node.querySelectorAll("path.point").forEach((point) => {
          point.style.strokeDasharray = dash.map((value) => value * ratio).join(",");
          point.style.strokeDashoffset = `${Number(meta.starplot_marker_edge_dash_offset || 0) * ratio}px`;
        });
      }
      const path = markerPathString(meta.starplot_marker_path);
      const multiplier = Number(meta.starplot_marker_path_scale);
      if (!path || !Number.isFinite(multiplier) || multiplier <= 0) return;
      node.querySelectorAll("path.point").forEach((point, position) => {
        const row = Number.isInteger(point.__data__?.i) ? point.__data__.i : position;
        const sizes = trace.marker.size;
        const size = Number(Array.isArray(sizes) || ArrayBuffer.isView(sizes) ? sizes[row] : sizes);
        const translation = (point.getAttribute("transform") || "").match(/^translate\([^)]*\)/);
        if (!translation || !Number.isFinite(size) || size < 0) return;
        point.setAttribute("d", path);
        point.setAttribute("transform", `${translation[0]} scale(${size * multiplier})`);
        point.setAttribute("vector-effect", "non-scaling-stroke");
      });
    });
  }

  function _applyRecordedLegendLayout(target, scene, state) {
    const recorded = scene.viewport.legend_layout;
    if (!recorded) { _applyLegendSymbolScale(target, scene); return; }
    if (!target || typeof target.querySelectorAll !== "function") return;
    const full = target._fullLayout || {};
    const xaxis = full.xaxis || {}, yaxis = full.yaxis || {};
    const frame = recorded.frame || {};
    const width = Number(xaxis._length), height = Number(yaxis._length);
    if (![width, height, xaxis._offset, yaxis._offset, frame.x, frame.y, frame.width, frame.height].every(Number.isFinite)
        || width <= 0 || height <= 0 || frame.width <= 0 || frame.height <= 0) return;
    const fontScale = Number(state.correctedFontPixelScale || state.metrics?.fontPixelScale || 1);
    const texts = new Map((recorded.texts || []).map((item) => [String(item.text), item]));
    const markers = new Map((recorded.markers || []).map((item) => [String(item.label), item]));
    target.querySelectorAll("g.legend").forEach((legend) => {
      legend.setAttribute("transform", `translate(${xaxis._offset + frame.x * width},${yaxis._offset + (1 - frame.y) * height})`);
      legend.querySelectorAll("rect.bg").forEach((bg) => {
        bg.setAttribute("x", 0); bg.setAttribute("y", 0);
        bg.setAttribute("width", frame.width * width); bg.setAttribute("height", frame.height * width);
      });
      legend.querySelectorAll("g.groups, g.traces, g.legendpoints, g.legendlines, g.legendfill").forEach((group) => group.setAttribute("transform", "translate(0,0)"));
      // Native Plotly clip dimensions describe its old layout, not our recorded
      // frame. Every corrected entry is already bounded by the reference frame.
      legend.querySelectorAll("g.scrollbox").forEach((group) => {
        group.setAttribute("transform", "translate(0,0)");
        group.removeAttribute("clip-path");
      });
      legend.querySelectorAll("text").forEach((node) => {
        const item = texts.get(node.getAttribute("data-unformatted") || node.textContent);
        if (!item || ![item.x, item.y].every(Number.isFinite)) return;
        node.setAttribute("x", 0); node.setAttribute("y", 0); node.setAttribute("text-anchor", "start");
        node.removeAttribute?.("transform");
        if (Number.isFinite(item.font_size)) node.style.fontSize = `${item.font_size * fontScale}px`;
        if (item.font_color) node.style.fill = item.font_color;
        if (item.font_name) node.style.fontFamily = item.font_name;
        if (item.font_weight) node.style.fontWeight = item.font_weight;
        if (["normal", "italic", "oblique"].includes(item.font_style)) node.style.fontStyle = item.font_style;
        const box = node.getBBox();
        node.setAttribute("transform", `translate(${item.x * width - box.x},${item.y * width - box.y})`);
      });
      legend.querySelectorAll("g.traces").forEach((row) => {
        row.setAttribute("transform", "translate(0,0)");
        const label = row.querySelector("text.legendtext");
        const name = label && (label.getAttribute("data-unformatted") || label.textContent);
        const marker = markers.get(name);
        if (marker && [marker.x, marker.y].every(Number.isFinite)) {
          const path = markerPathString(marker.path, width);
          if (path) row.querySelectorAll("path.scatterpts").forEach((symbol) => {
            symbol.setAttribute("d", path);
            symbol.setAttribute("transform", `translate(${marker.x * width},${marker.y * width})`);
            symbol.setAttribute("vector-effect", "non-scaling-stroke");
            symbol.style.fill = marker.facecolor || "none";
            if (Array.isArray(marker.edge_dash) && marker.edge_dash.every(Number.isFinite)) {
              symbol.style.strokeDasharray = marker.edge_dash.map((value) => value * fontScale).join(",");
              symbol.style.strokeDashoffset = `${Number(marker.edge_dash_offset || 0) * fontScale}px`;
            }
            symbol.style.stroke = marker.edgecolor || "none";
            if (Number.isFinite(marker.edgewidth)) symbol.style.strokeWidth = `${marker.edgewidth * fontScale}px`;
            if (Number.isFinite(marker.alpha)) symbol.style.opacity = Math.max(0, Math.min(1, marker.alpha));
          });
        }
        const item = texts.get(name);
        if (item && Number.isFinite(item.y)) row.querySelectorAll("rect.legendtoggle").forEach((hit) => {
          // Individual columns must retain distinct click areas, not overlapping
          // full-frame rectangles that let the last entry steal every click.
          const padding = Math.max(2, width * 0.01);
          const left = Math.max(0, Math.min(item.x, marker ? marker.x : item.x) * width - padding);
          const right = item.x * width + label.getBBox().width + padding;
          hit.setAttribute("x", left); hit.setAttribute("y", item.y * width);
          hit.setAttribute("width", Math.max(1, Math.min(frame.width * width, right) - left));
          hit.setAttribute("height", Math.max(Number(item.font_size || 11) * fontScale, 1));
        });
      });
    });
  }

  async function _applyScaleCorrection(target, state, Plotly, isCurrent = () => true) {
    if (!isCurrent()) return;
    const { scene, slots, traces, layout, metrics } = state;
    const fullLayout = target._fullLayout;
    const actualAxes = _actualAxesSize(fullLayout);
    if (actualAxes == null || actualAxes <= 0) {
      state.correctedFontPixelScale = metrics.fontPixelScale;
      return;
    }
    const sourceAxesWidth = Number(
      scene.viewport.source_axes_width || scene.viewport.reference_width || 1,
    );
    const compiledTargetAxesWidth = Number(
      scene.viewport.target_axes_width || sourceAxesWidth,
    );
    const correctedWidthScale = actualAxes / sourceAxesWidth;
    state.correctedWidthScale = correctedWidthScale;
    const dpi = Number(scene.viewport.dpi || 100);
    const correctedFontPixelScale = (dpi / 72) * correctedWidthScale;
    state.correctedFontPixelScale = correctedFontPixelScale;
    const traceList = state.plotlyTraces
      || slots.flatMap((layer) => traces.get(layer.id) || []);
    if (!state.scaleBaseline) {
      state.scaleBaseline = {
        annotations: (layout.annotations || []).map((annotation) => ({
          ...annotation, font: { ...(annotation.font || {}) },
        })),
        lineWidths: traceList.map((trace) =>
          trace.line && typeof trace.line.width === "number"
            ? Number(trace.line.width)
            : null),
        markerLineWidths: traceList.map((trace) =>
          trace.marker && trace.marker.line
            && typeof trace.marker.line.width === "number"
            ? Number(trace.marker.line.width)
            : null),
        polygonShapeWidths: (state.polygonShapeIndices || []).map((index) => {
          const shape = layout.shapes[index];
          return shape && shape.line && typeof shape.line.width === "number"
            ? Number(shape.line.width)
            : null;
        }),
        legendFontSize: layout.legend && layout.legend.font
          ? Number(layout.legend.font.size) : null,
        legendTitleFontSize: layout.legend && layout.legend.title
          && layout.legend.title.font
          ? Number(layout.legend.title.font.size) : null,
        legendGroupTitleFontSize: layout.legend && layout.legend.grouptitlefont
          ? Number(layout.legend.grouptitlefont.size) : null,
      };
    }
    if (state.appliedWidthScale === undefined) state.appliedWidthScale = metrics.widthScale;
    if (Math.abs(correctedWidthScale - state.appliedWidthScale) <= 0.01) return;
    // Restyle marker sizes
    const scatterIndices = traceList
      .map((t, i) => (t.marker && t.marker.size ? i : -1))
      .filter((i) => i >= 0);
    if (scatterIndices.length) {
      const opacityUpdate = [];
      const sizeUpdate = scatterIndices.map((i) => {
        const trace = traceList[i];
        const source = (state.markerSources && state.markerSources.get(trace))
          || markerSourceByTrace.get(trace);
        const sizes = source ? source.size : trace.marker.size;
        const newSizes = new (sizes.constructor || Array)(sizes.length);
        const newOpacity = source && source.webgl
          ? new (source.opacity.constructor || Array)(source.opacity.length)
          : null;
        for (let j = 0; j < sizes.length; j += 1) {
          const scaled = source
            ? sizes[j] * (actualAxes / compiledTargetAxesWidth)
            : sizes[j] / metrics.markerScale * correctedWidthScale;
          newSizes[j] = Math.max(
            scaled, 1,
          );
          if (newOpacity) {
            const coverage = Math.min(1, 2.0 * scaled * scaled);
            newOpacity[j] = source.opacity[j] * coverage;
          }
        }
        opacityUpdate.push(newOpacity);
        return newSizes;
      });
      const update = { "marker.size": sizeUpdate };
      if (opacityUpdate.some(Boolean)) {
        update["marker.opacity"] = opacityUpdate.map((value, index) =>
          value || traceList[scatterIndices[index]].marker.opacity);
      }
      const markerLineWidths = state.scaleBaseline.markerLineWidths
        || traceList.map((trace) =>
          trace.marker && trace.marker.line
            && typeof trace.marker.line.width === "number"
            ? Number(trace.marker.line.width)
            : null);
      state.scaleBaseline.markerLineWidths = markerLineWidths;
      if (scatterIndices.some((index) => markerLineWidths[index] != null)) {
        update["marker.line.width"] = scatterIndices.map((index) => {
          const width = markerLineWidths[index];
          if (width == null) return 0;
          return Math.max(
            0,
            width / metrics.strokePixelScale * correctedFontPixelScale,
          );
        });
      }
      await Plotly.restyle(target, update, scatterIndices);
      if (!isCurrent()) return;
    }
    // Restyle line widths (line, polygon-as-trace)
    const lineWidthIndices = state.scaleBaseline.lineWidths
      .map((width, index) => (width == null ? -1 : index))
      .filter((i) => i >= 0);
    if (lineWidthIndices.length) {
      const widthUpdate = lineWidthIndices.map((i) => {
        const w = state.scaleBaseline.lineWidths[i];
        return Math.max(0.25, w / metrics.strokePixelScale * correctedFontPixelScale);
      });
      await Plotly.restyle(target, { "line.width": widthUpdate }, lineWidthIndices);
      if (!isCurrent()) return;
    }
    // Relayout polygon shape line widths (polygon-as-shape path)
    if (state.polygonShapeIndices && state.polygonShapeIndices.length) {
      const shapeWidthUpdate = state.polygonShapeIndices.map((_idx, index) => {
        const w = state.scaleBaseline.polygonShapeWidths[index];
        if (w == null) return undefined;
        return Math.max(0.25, w / metrics.strokePixelScale * correctedFontPixelScale);
      });
      const relayoutUpdate = {};
      state.polygonShapeIndices.forEach((idx, i) => {
        if (shapeWidthUpdate[i] !== undefined) {
          relayoutUpdate[`shapes[${idx}].line.width`] = shapeWidthUpdate[i];
        }
      });
      await Plotly.relayout(target, relayoutUpdate);
      if (!isCurrent()) return;
    }
    // Relayout annotation font sizes and shifts
    if (layout.annotations && layout.annotations.length) {
      const baseAnnotations = state.scaleBaseline.annotations;
      if (baseAnnotations.length) {
        const newAnnotations = baseAnnotations.map((ann) => ({
          ...ann,
          font: {
            ...ann.font,
            size: Math.max(8, Number(ann.font.size) / metrics.fontPixelScale * correctedFontPixelScale),
          },
          xshift: Number(ann.xshift || 0) / metrics.fontPixelScale * correctedFontPixelScale,
          yshift: Number(ann.yshift || 0) / metrics.fontPixelScale * correctedFontPixelScale,
        }));
        await Plotly.relayout(target, { annotations: newAnnotations });
        if (!isCurrent()) return;
      }
    }
    const legendUpdate = {};
    const legendScale = correctedFontPixelScale / metrics.fontPixelScale;
    if (state.scaleBaseline.legendFontSize != null) {
      legendUpdate["legend.font.size"] = Math.max(
        8, state.scaleBaseline.legendFontSize * legendScale,
      );
    }
    if (state.scaleBaseline.legendTitleFontSize != null) {
      legendUpdate["legend.title.font.size"] = Math.max(
        8, state.scaleBaseline.legendTitleFontSize * legendScale,
      );
    }
    if (state.scaleBaseline.legendGroupTitleFontSize != null) {
      legendUpdate["legend.grouptitlefont.size"] = Math.max(
        8, state.scaleBaseline.legendGroupTitleFontSize * legendScale,
      );
    }
    if (Object.keys(legendUpdate).length) {
      await Plotly.relayout(target, legendUpdate);
      if (!isCurrent()) return;
    }
    state.appliedWidthScale = correctedWidthScale;
  }

  function _ensureDrawHandler(target, state) {
    if (!target || typeof target.on !== "function") return;
    target._starplotDrawState = state;
    if (target._starplotDrawHandler) return;
    const handler = () => {
      const current = target._starplotDrawState;
      if (!current) return;
      // DOM-only: never call Plotly here, which would emit afterplot recursively.
      _applyRecordedMarkerPaths(target);
      _applyEllipseMarkerTransforms(target);
      _applyRecordedLegendLayout(target, current.scene, current);
      _applyAnnotationStrokes(target, current);
    };
    target.on("plotly_afterplot", handler);
    target._starplotDrawHandler = handler;
  }

  function _ensureResizeHandler(target, state, Plotly) {
    if (!target || (typeof target !== "object" && typeof target !== "function")) return;
    target._starplotResizeContext = { state, Plotly };
    if (target._starplotResizeHandler) return;
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    let timer = null;
    const handler = () => {
      if (target._starplotResizeHandler !== handler) return;
      if (timer) clearTimeout(timer);
      timer = setTimeout(async () => {
        timer = null;
        // Re-measure and re-correct after Plotly's responsive resize settles.
        const context = target._starplotResizeContext;
        const isCurrent = () => target._starplotResizeHandler === handler
          && context === target._starplotResizeContext;
        if (!context || !isCurrent()) return;
        await _applyScaleCorrection(target, context.state, context.Plotly, isCurrent);
        if (!isCurrent()) return;
        _applyRecordedMarkerPaths(target);
        _applyEllipseMarkerTransforms(target);
        _applyRecordedLegendLayout(target, context.state.scene, context.state);
        _applyAnnotationStrokes(target, context.state);
      }, 150);
    };
    window.addEventListener("resize", handler);
    target._starplotResizeHandler = handler;
    target._starplotResizeCancel = () => {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      window.removeEventListener?.("resize", handler);
    };
  }

  function _retireLegacyPresentation(target) {
    // Installed Plotly callbacks can survive react; keep their guard, but
    // release the retired scene and its global window listener immediately.
    target._starplotDrawState = null;
    target._starplotResizeContext = null;
    target._starplotResizeCancel?.();
    target._starplotResizeCancel = null;
    target._starplotResizeHandler = null;
  }

  // ---------------------------------------------------------------------------
  // Native-display renderer (P2b3b): the full leaf model.  Interactive marker
  // batches stay Plotly scatter traces (the data layer); every other leaf -
  // text, polylines, polygons, circle/ellipse glyphs, decorative markers on
  // the paper plane - renders as a verbatim injected SVG element so native
  // paint semantics (dash, caps, joins, gradients, group opacity, compound
  // fills) are preserved exactly instead of approximated.  A single
  // data-bound clipPath polygon governs clipped leaves, and a transparent
  // shield path covers everything outside the clip so invisible pixels
  // cannot be hovered or clicked.
  // ---------------------------------------------------------------------------

  const NATIVE_HTML_MAX_MARKER_ROWS = 1000;
  // Native circle primitives avoid subpixel arc-path coverage loss for
  // moderate translucent starfields. Bound the additional DOM by total
  // scene scatter rows, not by an independently repeatable per-layer cap.
  const NATIVE_EXACT_CIRCLE_SCENE_ROWS = 8192;

  // Maximum marker subpaths inside one dense paint-chunk path element.
  // Chrome silently stops rasterizing pathological path data (~1M
  // subpaths), so big chunks split into sibling paths at this bound.
  const NATIVE_DENSE_PATH_CHUNK = 16384;
  // Order-exact chunking emits one <path> element per paint chunk; a
  // pathological conflict graph degenerates into per-row paths, so bound
  // the element count and fail closed instead of hanging the tab.
  const NATIVE_MAX_DENSE_PATHS = 65536;
  // Absolute cap on per-row interactive identity: the compiler suppresses
  // metadata outright past this bound (mirrors NATIVE_MAX_IDENTITY_ROWS in
  // native_html.py), so a compliant scene never reaches the grid pick beyond
  // it - the check below stays as defence against hand-built manifests.
  const NATIVE_MAX_IDENTITY_ROWS = 4000000;
  // One bounded SVG path candidate per identity-bearing native polygon leaf.
  // The aggregate vertex rows share NATIVE_MAX_IDENTITY_ROWS.
  const NATIVE_MAX_INTERACTIVE_PATH_LEAVES = 65536;
  function _countNativeInteractivePathBudget(budget, rows) {
    if (rows <= 0) return null;
    budget.leaves += 1;
    budget.rows += rows;
    if (budget.leaves > NATIVE_MAX_INTERACTIVE_PATH_LEAVES) {
      return "interactive path leaf budget";
    }
    if (budget.rows > NATIVE_MAX_IDENTITY_ROWS) {
      return "interactive path identity row budget";
    }
    return null;
  }
  // Below this marker radius (CSS px) Chrome rasterizes arc subpaths inside
  // a compound <path> with systematically less coverage than a <circle>
  // element (measured -5..-30% pixel brightness at r<1.4), which dimmed the
  // dense catalog layer vs the native SVG.  Emit an equal-area
  // axis-aligned rect instead: exact coverage, shape unresolvable at this
  // scale.  Threshold only - no planner or mirror change.
  const _DENSE_SUBPIXEL_RADIUS_PX = 1.25;
  // Equal-area rect half-side as a multiple of radius: sqrt(pi)/2.
  const _DENSE_EQUAL_AREA_HALF = Math.sqrt(Math.PI) / 2;
  // The schema's full presentation attribute set; injected leaves carry them
  // verbatim, so no attribute is silently dropped.
  const NATIVE_DISPLAY_ATTRS = new Set([
    "opacity", "fill-opacity", "stroke-opacity", "stroke-width", "font-size",
    "stroke-miterlimit", "pathLength", "letter-spacing",
    "fill", "stroke", "clip-path",
    "font-family", "font-weight", "font-style", "text-anchor",
    "dominant-baseline", "alignment-baseline",
    "stroke-linecap", "stroke-linejoin", "fill-rule", "paint-order",
    "stroke-dasharray",
  ]);
  const NATIVE_MARKER_SYMBOLS = new Set(["circle", "square"]);
  function nativeBasicMarker(node, plane, effective) {
    return node.kind === "markers" && !node.geometry.pick_only
      && plane === "data" && NATIVE_MARKER_SYMBOLS.has(node.geometry.symbol || "circle")
      && (effective.stroke || "none") !== "none"
      && Number(effective["stroke-width"] === undefined ? 1 : effective["stroke-width"]) > 0
      && effective["stroke-dasharray"] !== undefined
      && effective["stroke-dasharray"] !== ""
      && effective["stroke-dasharray"] !== "none";
  }
  const NATIVE_PATH_KINDS = new Set(["line", "polyline", "polygon", "rect"]);
  const NATIVE_FIXED_GLYPH_KINDS = new Set([...NATIVE_PATH_KINDS, "circle", "ellipse"]);
  const NATIVE_GLYPH_KINDS = new Set(["text", "circle", "ellipse"]);
  // Kinds whose flip*rotation matrix still renders exactly: paths bake the
  // rotation into wire points, text/ellipse rotate the glyph about its own
  // anchor, circles are rotation invariant, groups propagate to children.
  const NATIVE_ROTATABLE_KINDS = new Set([
    "text", "ellipse", "circle", "group", "image",
    "line", "polyline", "polygon", "rect",
  ]);
  const NATIVE_BACKGROUND_KINDS = new Set(["rect", "polygon"]);
  const NATIVE_GRADIENT_KINDS = new Set(["linearGradient", "radialGradient"]);
  const NATIVE_LAYER_KIND = Object.freeze({
    markers: "scatter", circle: "scatter", ellipse: "scatter",
    line: "line", polyline: "line",
    polygon: "polygon", rect: "polygon", text: "text", image: "image",
  });
  // Matches native_display.REF exactly: digit-leading ids are legal.
  const NATIVE_PAINT_REF = /^url\(#([A-Za-z0-9_][A-Za-z0-9_.:-]*)\)$/;
  const NATIVE_NAMED_RGB = Object.freeze({
    black: [0, 0, 0], white: [255, 255, 255], red: [255, 0, 0],
    green: [0, 128, 0], blue: [0, 0, 255], yellow: [255, 255, 0],
    cyan: [0, 255, 255], magenta: [255, 0, 255], gray: [128, 128, 128],
    grey: [128, 128, 128], orange: [255, 165, 0], purple: [128, 0, 128],
    brown: [165, 42, 42], pink: [255, 192, 203], lime: [0, 255, 0],
    navy: [0, 0, 128], teal: [0, 128, 128], silver: [192, 192, 192],
    maroon: [128, 0, 0], olive: [128, 128, 0], aqua: [0, 255, 255],
    fuchsia: [255, 0, 255], rebeccapurple: [102, 51, 153],
  });

  function _nativeFail(node, feature, clip) {
    throw new Error(
      `native-display ${feature} cannot be rendered as Plotly HTML `
      + `(node=${node.id}, layer=${node.layer}, clip=${clip === undefined ? null : clip}, `
      + `source=${node.source_id === undefined ? null : node.source_id})`,
    );
  }

  function _nativePaint(value) {
    if (typeof value !== "string") throw new Error("native-display paint must be a string");
    const raw = value.trim().toLowerCase();
    if (raw === "none" || raw === "transparent") return null;
    if (Object.prototype.hasOwnProperty.call(NATIVE_NAMED_RGB, raw)) {
      return { rgb: NATIVE_NAMED_RGB[raw], alpha: 1 };
    }
    let match = /^#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/.exec(raw);
    if (match) {
      let hex = match[1];
      if (hex.length <= 4) hex = [...hex].map((c) => c + c).join("");
      const rgb = [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16));
      const alpha = hex.length === 8 ? parseInt(hex.slice(6, 8), 16) / 255 : 1;
      return { rgb, alpha };
    }
    match = /^rgba?\(\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)(?:\s*,\s*([0-9]+(?:\.[0-9]+)?))?\s*\)$/.exec(raw);
    // Alpha must pair with the rgba() name, matching the loader and Python
    // gates - all three accept exactly the same bounded paint set.
    if (match && (match[4] === undefined) === raw.startsWith("rgb(")
        && match.slice(1, 4).every((v) => Number(v) <= 255)
        && (match[4] === undefined || Number(match[4]) <= 1)) {
      return { rgb: match.slice(1, 4).map(Number), alpha: match[4] === undefined ? 1 : Number(match[4]) };
    }
    throw new Error("native-display paint is not a bounded CSS color");
  }

  // Leaf-plane paint accepts a bounded flat color or a url(#id) reference to
  // an emitted gradient definition; anything else throws like _nativePaint.
  function nativeGlyphPaintOk(display, paint) {
    const ref = NATIVE_PAINT_REF.exec(String(paint));
    if (ref && display.definitions && display.definitions[ref[1]]
        && NATIVE_GRADIENT_KINDS.has(display.definitions[ref[1]].kind)) return;
    _nativePaint(String(paint));
  }

  function nativeCssColor(value) {
    const paint = _nativePaint(value);
    return paint ? paint.rgb : null;
  }

  function _nativeRgba(value, alpha) {
    const paint = _nativePaint(value);
    if (!paint) return "rgba(0,0,0,0)";
    // Float32 opacity columns carry ~1e-8 noise; quantize so emitted CSS
    // stays stable instead of echoing binary float tails.
    const a = Math.round(paint.alpha * alpha * 1e6) / 1e6;
    return `rgba(${paint.rgb[0]},${paint.rgb[1]},${paint.rgb[2]},${a})`;
  }

  function _nativePoints(node) {
    const geometry = node.geometry || {};
    let values;
    if (node.kind === "rect") {
      const { x, y, width, height } = geometry;
      values = [[x, y], [x + width, y], [x + width, y + height], [x, y + height]];
    } else {
      values = geometry.points || [];
    }
    const tx = node.matrix[4], ty = node.matrix[5];
    return values.map(([x, y]) => [x + tx, ty - y]);
  }

  function _nativeIsRectangle(points, bounds) {
    const pts = points.map((p) => [p[0], p[1]]);
    if (pts.length && pts[0][0] === pts[pts.length - 1][0]
        && pts[0][1] === pts[pts.length - 1][1]) pts.pop();
    if (pts.length !== 4) return false;
    const expected = new Set([
      `${bounds[0]},${bounds[1]}`, `${bounds[2]},${bounds[1]}`,
      `${bounds[2]},${bounds[3]}`, `${bounds[0]},${bounds[3]}`,
    ]);
    if (!pts.every((p) => expected.has(`${p[0]},${p[1]}`))) return false;
    // A bowtie ordering shares the corner set; require axis-aligned edges.
    for (let i = 0; i < 4; i += 1) {
      const a = pts[i], b = pts[(i + 1) % 4];
      if ((a[0] === b[0]) === (a[1] === b[1])) return false;
    }
    return true;
  }

  function _nativeAttrsEqual(left, right) {
    const keys = Object.keys(left);
    if (keys.length !== Object.keys(right).length) return false;
    return keys.every((key) => right[key] === left[key]);
  }

  function preflightNativeManifest(manifest) {
    const display = manifest.extensions && manifest.extensions.native_display;
    if (!display) throw new Error("native-display descriptor is required");
    const envelope = ["version", "nodes", "definitions",
      ...(display.version >= 3 ? ["paint_surface"] : [])];
    if (typeof display !== "object" || Array.isArray(display)
        || ![1, 2, 3, 4].includes(display.version) || !Number.isInteger(display.version)
        || Object.keys(display).length !== envelope.length
        || !envelope.every(key => Object.prototype.hasOwnProperty.call(display, key))
        || (display.version === 3 && display.paint_surface !== "unified-leaf")
        || (display.version === 4 && !["classic", "unified-leaf"].includes(display.paint_surface))) {
      throw new Error("invalid native-display envelope/paint surface");
    }
    const fixedLane = display.version === 4;
    const unified = display.paint_surface === "unified-leaf";
    const images = (display.nodes || []).filter(node => node.kind === "image");
    if (images.length && (images.length > 4 || (!fixedLane && manifest.minimum_loader_version !== "1.6"))) {
      throw new Error("native-display image overlay budget or minimum loader version 1.6");
    }
    if (fixedLane) {
      if (manifest.minimum_loader_version !== "1.7") {
        throw new Error("native-display version 4 requires minimum loader version 1.7");
      }
    } else if (unified) {
      const minimum = /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$/.exec(manifest.minimum_loader_version);
      const expectedFloor = images.length ? 6 : manifest.extensions.business_metadata ? 5 : 4;
      if (!minimum || Number(minimum[1]) !== 1 || Number(minimum[2]) !== expectedFloor) {
        throw new Error("native-display version 3 requires compatible minimum loader version 1.4");
      }
    }
    const nodes = display.nodes || [];
    if (!nodes.length) throw new Error("native-display requires a root viewport");
    if (!Array.isArray(manifest.layers)) throw new Error("native-display requires a layers list");
    const viewport = manifest.viewport || {};
    const width = viewport.reference_width, height = viewport.reference_height;
    const db = viewport.data_bounds || {};
    const bounds = { x0: db.x_min, y0: db.y_min, x1: db.x_max, y1: db.y_max };
    const root = nodes[0];
    const rootRect = [bounds.x0, bounds.y0, bounds.x1, bounds.y1];
    const axesWidth = bounds.x1 - bounds.x0;
    const near = (a, b) => Math.abs(Number(a) - b) <= 1e-6;
    if (root.kind !== "svg" || !root.geometry
        || root.geometry.width !== width || root.geometry.height !== height
        || !near(viewport.source_axes_width, axesWidth)
        || !near(viewport.target_axes_width, axesWidth)) {
      _nativeFail(root, "rescaled/nonpixel viewport", null);
    }
    const layers = new Map(manifest.layers.map((layer) => [layer.id, layer]));
    const inherited = new Map(), clips = new Map();
    const clipDefs = new Map();      // clip ref -> figure-space polygon points
    const clipRefNodes = new Map();  // clip ref -> first node carrying it
    const opacityGroups = new Map(); // node id -> nearest ancestor opacity group
    const leaves = [], groups = [], gradients = [];
    const backgrounds = new Set();
    const interactivePathBudget = { leaves: 0, rows: 0 };
    let paperColor = "rgba(0,0,0,0)";
    const axesColor = "rgba(0,0,0,0)";
    let seenPaint = false, seenPaper = false;
    for (const [order, node] of nodes.entries()) {
      const inheritedClip = clips.get(node.parent);
      const clip = inheritedClip === undefined ? null : inheritedClip;
      const fail = (feature) => _nativeFail(node, feature, clip);
      const attrs = node.attrs || {};
      const extra = Object.keys(attrs).filter((key) => !NATIVE_DISPLAY_ATTRS.has(key));
      if (extra.length) fail(`CSS attributes ${extra.sort().join(",")}`);
      // Group opacity isolates its subtree; marker traces cannot join an SVG
      // group element, so a clipped marker batch inside an isolated group is
      // refused rather than partially reproduced.
      if (node.kind === "svg" && attrs.opacity !== undefined && attrs.opacity !== 1) {
        fail("isolated svg opacity");
      }
      if (!Array.isArray(node.matrix) || node.matrix.length !== 6
          || !node.matrix.every(Number.isFinite)) {
        fail("scaled/rotated transform");
      }
      // The walker folds each element's own transform into the matrix.  A
      // pure flip*rotation still renders exactly for the kinds that carry it:
      // text/ellipse rotate about their own anchor (rotate(angle, x, y)), so
      // the anchor coordinates on the wire are the rotation origin; path kinds
      // bake the rotation into their emitted points; circles are rotation
      // invariant; groups propagate to children that enforce their own rules.
      // Scales, skews, and rotations on svg/marker-batch nodes (except a
      // rotation-invariant circle batch) stay refused.
      let nodeRotation = 0;
      if (node.matrix[0] !== 1 || node.matrix[1] !== 0
          || node.matrix[2] !== 0 || node.matrix[3] !== -1) {
        const [a, b, c, d] = node.matrix;
        const flipRotated = Math.abs(a + d) <= 1e-9 && Math.abs(b - c) <= 1e-9
          && Math.abs(a * a + b * b - 1) <= 1e-9;
        const markerSymbol = (node.geometry || {}).symbol;
        const rotatable = NATIVE_ROTATABLE_KINDS.has(node.kind)
          || (node.kind === "markers"
            && (markerSymbol === undefined || markerSymbol === "circle"));
        if (!flipRotated || !rotatable) fail("scaled/rotated transform");
        // flip*R: a=cos, b=-sin -> the recorded SVG angle in degrees.
        nodeRotation = Math.atan2(-b, a) * 180 / Math.PI;
      }
      const effective = { ...(inherited.get(node.parent) || {}) };
      for (const [key, value] of Object.entries(attrs)) {
        if (key !== "opacity" && key !== "clip-path") effective[key] = value;
      }
      inherited.set(node.id, effective);
      let resolved = clip;
      if (attrs["clip-path"] !== undefined) {
        const refMatch = NATIVE_PAINT_REF.exec(String(attrs["clip-path"]));
        const definition = refMatch && display.definitions
          ? display.definitions[refMatch[1]] : undefined;
        if (!definition || definition.kind !== "clip"
            || !definition.geometry
            || !Array.isArray(definition.geometry.points)
            || definition.geometry.points.length < 3) {
          fail(`invalid clip ${attrs["clip-path"]}`);
        }
        const ref = refMatch[1];
        // Clip definitions are authored in the referencing node's local
        // space; fold the full node matrix (flip, translation, and the
        // rotation a text node may carry) into figure-space points.
        const [ma, mb, mc, md, mtx, mty] = node.matrix;
        const points = definition.geometry.points
          .map(([x, y]) => [ma * x + mc * y + mtx, mb * x + md * y + mty]);
        if (!clipDefs.has(ref)) {
          clipDefs.set(ref, points);
          clipRefNodes.set(ref, node);
        } else {
          // The same clip id must fold to the same silhouette everywhere it
          // is referenced; a divergent transform would silently clip wrong.
          const prior = clipDefs.get(ref);
          const same = prior.length === points.length
            && prior.every(([px, py], i) =>
              Math.abs(px - points[i][0]) <= 1e-6
              && Math.abs(py - points[i][1]) <= 1e-6);
          if (!same) fail("inconsistent clip geometry");
        }
        if (resolved !== null && resolved !== ref) fail("nested differing clips");
        resolved = ref;
      }
      clips.set(node.id, resolved);
      const hasFixedAnchor = Object.prototype.hasOwnProperty.call(node.geometry || {}, "fixed_anchor");
      if (hasFixedAnchor && (!fixedLane || !NATIVE_FIXED_GLYPH_KINDS.has(node.kind)
          || resolved === null || node.layer === null || node.layer === undefined
          || !Array.isArray(node.geometry.fixed_anchor) || node.geometry.fixed_anchor.length !== 2
          || !node.geometry.fixed_anchor.every(Number.isFinite))) {
        fail("invalid fixed glyph anchor/version/plane");
      }
      const inheritedAncestor = opacityGroups.get(node.parent);
      let opacityAncestor = inheritedAncestor;
      if (node.kind === "group" && attrs.opacity !== undefined && attrs.opacity !== 1) {
        opacityAncestor = node.id;
        groups.push({
          id: node.id, parent: node.parent, order,
          opacity: Number(attrs.opacity), clip: resolved,
          opacityAncestor: inheritedAncestor === undefined ? null : inheritedAncestor,
        });
      }
      opacityGroups.set(node.id, opacityAncestor === undefined ? null : opacityAncestor);
      // url(#...) paint is allowed only when it resolves to a native gradient
      // definition; injected leaves then paint it verbatim in the DOM.
      for (const value of Object.values(effective)) {
        if (typeof value === "string") {
          const ref = NATIVE_PAINT_REF.exec(value);
          if (ref && !(display.definitions && display.definitions[ref[1]]
            && NATIVE_GRADIENT_KINDS.has(display.definitions[ref[1]].kind))) {
            fail("unresolved paint server reference");
          }
        }
      }
      // Leaf fill/stroke paints stay within the bounded CSS set so the export
      // and browser gates accept the same scenes (markers revalidate the same
      // channels below; gradient refs were checked just above).
      for (const key of ["fill", "stroke"]) {
        const value = effective[key];
        if (value === undefined || NATIVE_PAINT_REF.test(String(value))) continue;
        try {
          _nativePaint(value);
        } catch {
          fail(`${key} paint`);
        }
      }
      if (node.kind === "svg") {
        const g = node.geometry;
        const rect = [node.matrix[4], node.matrix[5] - g.height,
          node.matrix[4] + g.width, node.matrix[5]];
        const equals = (a, b) => a.every((v, i) => v === b[i]);
        if (!equals(rect, [0, 0, width, height]) && !equals(rect, rootRect)) {
          fail("nested SVG viewport");
        }
      }
      if (node.layer === null || node.layer === undefined) continue;
      const layer = layers.get(node.layer);
      if (!layer) fail("unknown layer reference");
      const style = styleFor(layer, manifest);
      if (layer.coordinate_space !== "data" || layer.clip_id !== resolved
          || !_nativeAttrsEqual(style.native_attrs || {}, effective)
          || style.source_units !== "svg_pixels"
          || NATIVE_LAYER_KIND[node.kind] !== layer.kind) {
        fail("inconsistent native layer/style/clip");
      }
      if (node.kind === "image") {
        const g = node.geometry;
        if (!g || ![g.x, g.y, g.width, g.height].every(Number.isFinite)
            || g.width < 0 || g.height < 0 || Object.keys(g).length !== 4
            || !layer.required || !Number.isSafeInteger(layer.row_count)
            || layer.row_count < 57 || layer.row_count > 10_000_000
            || layer.byte_length > 10_000_000 + 65536) fail("invalid PNG overlay");
      }
      let strokeWidth = effective["stroke-width"] !== undefined ? effective["stroke-width"] : 1;
      if ((effective.stroke || "none") === "none") strokeWidth = 0;
      if (strokeWidth < 0) fail("negative stroke width");
      // A background can only fold into a Plotly background color when the
      // clip fully covers it; otherwise it must stay a clipped leaf so the
      // visible silhouette matches native output exactly.
      const clipIsBoundsRect = resolved !== null
        && _nativeIsRectangle(clipDefs.get(resolved) || [], rootRect);
      let retainedAxesBacking = false;
      if (!hasFixedAnchor && NATIVE_BACKGROUND_KINDS.has(node.kind)
          && layer.interaction === "none" && strokeWidth === 0 && !seenPaint
          && attrs.opacity === undefined && opacityGroups.get(node.id) === null) {
        const points = _nativePoints(node);
        const which = resolved === null && _nativeIsRectangle(points, [0, 0, width, height]) ? "paper"
          : clipIsBoundsRect && _nativeIsRectangle(points, rootRect) ? "axes" : null;
        if (which && !backgrounds.has(which)) {
          if (which === "paper" && backgrounds.has("axes")) {
            fail("paper background after axes background");
          }
          // Only the paper backing is fixed. The axes backing shares the
          // data clip, even when their initial rect matches Plotly's domain.
          backgrounds.add(which);
          let flat = true;
          try {
            _nativePaint(effective.fill || "black");
          } catch {
            flat = false;
          }
          if (flat) {
            if (which === "paper") {
              paperColor = _nativeRgba(effective.fill || "black",
                effective["fill-opacity"] !== undefined ? effective["fill-opacity"] : 1);
              continue;
            }
            // Retain the early-backing ordering checks without folding
            // away this data-plane leaf.
            retainedAxesBacking = true;
          }
        }
      }
      if (!retainedAxesBacking) seenPaint = true;
      const plane = resolved !== null ? "data" : "paper";
      if (node.geometry.attachment !== undefined) {
        if (resolved !== null || layer.interaction !== "none" || layer.interactive) {
          fail("data text attachment requires unclipped noninteractive text");
        }
        if (node.matrix[0] !== 1 || node.matrix[1] !== 0
            || node.matrix[2] !== 0 || node.matrix[3] !== -1) fail("data text attachment transform");
        if (layer.row_count !== 1) fail("data text attachment requires one text row");
      }
      if (!unified && plane === "data" && seenPaper) {
        // The overlay plane always paints above the data plane in the browser;
        // reordering would be a silent change, so refuse instead.
        fail("interleaved paint planes");
      }
      if (plane === "paper") seenPaper = true;
      const isMarker = node.kind === "markers";
      if (isMarker && node.geometry.pick_only) {
        // Pick-only markers emit a transparent pick trace and no paint, so
        // paint gates do not apply; paper-plane leaves stay non-interactive.
        if (plane !== "data"
            && (layer.interaction !== "none" || layer.interactive)) {
          fail("interactive paper markers");
        }
      } else if (isMarker) {
        const symbol = node.geometry.symbol === undefined ? "circle" : node.geometry.symbol;
        if (!NATIVE_MARKER_SYMBOLS.has(symbol)) fail(`compound/unsupported symbol ${symbol}`);
        // Plotly marker.line has no dash/join channel; the trace would drop
        // them silently.
        if (strokeWidth && (effective["stroke-linejoin"] || "miter") !== "miter") {
          fail("marker stroke join");
        }
        const basic = nativeBasicMarker(node, plane, effective);
        if (strokeWidth && effective["stroke-dasharray"] !== undefined
            && effective["stroke-dasharray"] !== "none" && !basic) {
          fail("marker stroke dash");
        }
        if (basic && effective.pathLength !== undefined) fail("marker pathLength");
        // Marker fill comes from the palette, but the stroke paint is the
        // leaf's own color; reject unparseable paint before any fetch.
        // Only a sparse data-plane batch becomes a Plotly marker trace, which
        // needs flat colors; dense batches and paper-plane glyph rows paint
        // through the leaf plane where url() gradient fills resolve.
        const dense = node.geometry.dense === true
            || (plane === "data"
                && Number(layer.row_count || 0) > NATIVE_HTML_MAX_MARKER_ROWS);
        if (unified && plane === "data" && !dense && !basic) {
          fail("unified-leaf visible sparse marker trace");
        }
        const paintOk = plane === "data" && !dense && !basic
            ? (paint) => _nativePaint(String(paint))
            : (paint) => nativeGlyphPaintOk(display, paint);
        try {
          const palette = paletteFor(styleFor(layer, manifest), manifest);
          if (!palette.length) throw new Error("empty");
          palette.forEach(paintOk);
          if (strokeWidth) _nativePaint(effective.stroke);
        } catch { fail("marker paint"); }
        if (plane === "data") {
          // A sparse marker leaf is a single Plotly trace element and cannot
          // paint inside an SVG opacity group; dense batches paint through
          // the leaf plane which does join the group.
          if (!dense && !basic && opacityGroups.get(node.id) !== null) {
            fail("markers inside an isolated opacity group");
          }
        } else if (layer.interaction !== "none" || layer.interactive) {
          // Paper-plane markers render as plain SVG glyphs and cannot carry
          // interactive identity.
          fail("interactive paper markers");
        }
      } else if (layer.interaction !== "none" || layer.interactive) {
        if (!NATIVE_PATH_KINDS.has(node.kind)
            || (node.kind !== "polygon" && node.kind !== "rect")) {
          fail(`${node.kind} interaction requires a trace`);
        }
        if (plane !== "data" || !layer.interactive || layer.interaction === "none"
            || !Array.isArray(layer.hover_fields)
            || !layer.hover_fields.length
            || !layer.hover_fields.includes("object_id")) {
          fail("interactive path identity fields/plane");
        }
        const rows = Number(layer.row_count || 0);
        if (!Number.isSafeInteger(rows) || rows < 0) fail("interactive path row count");
        if (rows > 0) {
          const budgetError = _countNativeInteractivePathBudget(interactivePathBudget, rows);
          if (budgetError) fail(budgetError);
        }
      }
      if (node.kind === "circle" || node.kind === "ellipse") {
        // Glyph leaves paint per-row palette entries verbatim through the
        // leaf plane, which supports url() gradient fills; entries that are
        // neither bounded flat paint nor gradient refs fail up front like
        // the marker gate does instead of mid-decode.
        try {
          const palette = paletteFor(style, manifest);
          if (!palette.length) throw new Error("empty");
          for (const paint of palette) nativeGlyphPaintOk(display, paint);
        } catch { fail("glyph palette"); }
      }
      leaves.push({
        node, layer, kind: node.kind, plane, clip: resolved, effective, order,
        ...(hasFixedAnchor ? { fixedAnchor: node.geometry.fixed_anchor.slice() } : {}),
        rotation: nodeRotation,
        localOpacity: attrs.opacity === undefined ? null : Number(attrs.opacity),
        opacityGroup: opacityGroups.get(node.id),
      });
    }
    // A single clip id governs every clipped leaf; mixing clips would need
    // multiple pick regions.
    if (clipRefNodes.size > 1) {
      const node = [...clipRefNodes.values()][1];
      _nativeFail(node, "multiple distinct clip regions", node.attrs["clip-path"]);
    }
    const clipRef = clipRefNodes.size ? [...clipRefNodes.keys()][0] : null;
    const clip = clipRef === null ? null
      : { ref: clipRef, points: clipDefs.get(clipRef) };
    for (const [id, definition] of Object.entries(display.definitions || {})) {
      if (definition && NATIVE_GRADIENT_KINDS.has(definition.kind)) {
        gradients.push({ id, kind: definition.kind, geometry: definition.geometry || {} });
      }
    }
    const opacityGroupById = new Map(groups.map((group) => [group.id, group]));
    for (const leaf of leaves) {
      let opacity = 1;
      let groupId = leaf.opacityGroup;
      const seen = new Set();
      for (let depth = 0; groupId !== null && depth < opacityGroupById.size; depth += 1) {
        if (seen.has(groupId)) _nativeFail(leaf.node, "opacity group cycle", leaf.clip);
        seen.add(groupId);
        const group = opacityGroupById.get(groupId);
        if (!group) _nativeFail(leaf.node, "unknown opacity group", leaf.clip);
        opacity *= group.opacity;
        groupId = group.opacityAncestor;
      }
      if (groupId !== null) _nativeFail(leaf.node, "opacity group depth", leaf.clip);
      leaf.ancestorOpacity = opacity;
    }
    return { leaves, groups, clip, gradients, paperColor, axesColor, bounds, width, height, viewport,
      paintSurface: unified ? "unified-leaf" : null };
  }

  function nativeGradientPaintVisible(paint, scene) {
    const match = NATIVE_PAINT_REF.exec(String(paint).trim());
    if (!match) return null;
    const definitions = scene.extensions && scene.extensions.native_display
      && scene.extensions.native_display.definitions || {};
    const definition = definitions[match[1]];
    if (!definition || !NATIVE_GRADIENT_KINDS.has(definition.kind)) return false;
    const stops = definition.geometry && definition.geometry.stops || [];
    return stops.some((stop) => {
      const stopOpacity = stop[2] === undefined ? 1 : Number(stop[2]);
      try {
        return Number.isFinite(stopOpacity) && stopOpacity > 0
          && _nativePaint(stop[1]).alpha > 0;
      } catch { return false; }
    });
  }

  function _quantize(value, precision) {
    const scale = 10 ** precision;
    return Math.round(value * scale) / scale;
  }

  function nativeMarkerTrace(leaf, table, manifest, pathIdentityMode = false) {
    const node = leaf.node, layer = leaf.layer;
    const fail = (feature) => _nativeFail(node, feature, leaf.clip);
    if (Number(table.numRows) > NATIVE_HTML_MAX_MARKER_ROWS) {
      fail("dense marker batch exceeds the sparse ceiling");
    }
    const size = column(table, "size");
    const colorIndex = column(table, "color_index");
    const opacity = column(table, "opacity");
    const x = decodeCoordinate(layer, table, "x");
    const y = decodeCoordinate(layer, table, "y");
    const symbol = node.geometry.symbol === undefined ? "circle" : node.geometry.symbol;
    const precision = node.geometry.precision === undefined ? 4 : node.geometry.precision;
    const style = styleFor(layer, manifest);
    const palette = paletteFor(style, manifest);
    if (!palette.length) fail("missing/gradient marker palette");
    const effective = leaf.effective;
    const rows = [];
    for (let index = 0; index < size.length; index += 1) {
      const diameter = size[index];
      if (!Number.isFinite(diameter) || diameter < 0) fail("invalid pixel diameter");
      if (colorIndex[index] < 0 || colorIndex[index] >= palette.length) {
        fail("palette index out of range");
      }
      // Zero geometry is invisible in native SVG even with a stroke; dropping
      // it also removes the phantom hover target it would otherwise leave.
      if (diameter > 0) rows.push(index);
    }
    if (!rows.length) return null;
    const tx = node.matrix[4], ty = node.matrix[5];
    const X = [], Y = [], S = [], colors = [];
    const fillOpacity = effective["fill-opacity"] !== undefined ? effective["fill-opacity"] : 1;
    for (const index of rows) {
      let xv = x[index], yv = y[index], diameter = size[index];
      if (symbol === "circle") {
        diameter = 2 * _quantize(diameter / 2, precision);
      } else {
        // Emulate the recorded SVG rect path: corners quantized at the batch
        // precision, then mapped back to the marker center.
        xv = _quantize(xv - tx - diameter / 2, precision) + diameter / 2 + tx;
        yv = ty - _quantize(ty - yv - diameter / 2, precision) - diameter / 2;
      }
      X.push(xv); Y.push(yv); S.push(diameter);
      colors.push(_nativeRgba(palette[colorIndex[index]],
        opacity[index] === 1 ? fillOpacity : opacity[index]));
    }
    const strokeWidth = (effective.stroke || "none") === "none" ? 0
      : (effective["stroke-width"] !== undefined ? effective["stroke-width"] : 1);
    const trace = {
      type: "scatter",
      mode: "markers",
      // cliponaxis must stay off: the native clip is data-bound, so under pan
      // it can extend past the axes box.  Plotly's axes clip would hide glyph
      // extents the native clip still shows; _installNativeDecorations applies
      // the data-bound clip instead.
      cliponaxis: false,
      x: X, y: Y,
      name: layer.group_id || undefined,
      legendgroup: layer.group_id || undefined,
      showlegend: false,
      meta: {
        starplot_layer_id: layer.id,
        starplot_native_node: node.id,
        starplot_source_rows: rows.slice(),
      },
      marker: {
        size: S, sizemode: "diameter", sizeref: 1, sizemin: 0,
        symbol, color: colors, opacity: 1,
        line: {
          color: _nativeRgba(effective.stroke || "none",
            effective["stroke-opacity"] !== undefined ? effective["stroke-opacity"] : 1),
          width: strokeWidth,
        },
      },
      hoverinfo: "skip",
    };
    // A leaf-level opacity attr becomes the trace group's opacity, matching
    // the native paint.
    if (leaf.localOpacity !== null && leaf.localOpacity !== 1) {
      trace.opacity = leaf.localOpacity;
    }
    if (pathIdentityMode && leaf.ancestorOpacity !== 1) {
      trace.opacity = (trace.opacity === undefined ? 1 : trace.opacity)
        * leaf.ancestorOpacity;
    }
    if (layer.interactive && layer.interaction !== "none" && !pathIdentityMode) {
      const fields = layer.hover_fields || [];
      const fieldColumns = fields.map((name) => metadataColumn(table, name, layer, manifest));
      trace.customdata = rows.map((index) =>
        fields.map((_, field) => (fieldColumns[field] ? fieldColumns[field][index] : null)));
      trace.text = rows.map((index) =>
        fields.map((name, field) => `${escapePlotlyText(name)}: ${metadataTooltip(
          fieldColumns[field] ? fieldColumns[field][index] : "",
        )}`).join("<br>"));
      trace.hovertemplate = "%{text}<extra></extra>";
      trace.hoverinfo = "all";
    }
    if (layer.interactive && layer.interaction !== "none" && pathIdentityMode) {
      const fields = layer.hover_fields || [];
      const fieldColumns = fields.map((name) => metadataColumn(table, name, layer, manifest));
      const groupVisible = trace.opacity === undefined || trace.opacity > 0;
      const strokePaint = strokeWidth > 0 ? _nativePaint(trace.marker.line.color) : null;
      const paintVisible = rows.map((_, index) => groupVisible
        && (_nativePaint(colors[index]).alpha > 0 || (strokePaint && strokePaint.alpha > 0)));
      const entry = {
        layerId: layer.id, trace, x: trace.x, y: trace.y,
        size: trace.marker.size, rows, names: fields, fieldColumns,
        paintVisible,
        symbol, lineWidth: trace.marker.line.width,
        squareCapPick: false, grid: null, maxRadiusPx: 0, curveNumber: null,
        paintOrder: leaf.order,
      };
      leaf.gridEntry = entry;
      gridEntryByTrace.set(trace, entry);
    }
    return trace;
  }

  // A dense batch's interactive surface: real x/y data and identity through a
  // scattergl trace with fully transparent markers.  Paint comes from the
  // injected leaf-plane compound paths, so this trace must paint nothing -
  // below the per-row hover cap it exists so Plotly's pick machinery resolves
  // real rows, and past it the bounded pick grid resolves them instead.
  function nativeDensePickTrace(leaf, table, manifest, pathIdentityMode = false) {
    const node = leaf.node, layer = leaf.layer;
    if (!layer.interactive || layer.interaction === "none") return null;
    // The dense leaf spec already decoded these axes for the same node;
    // reuse its columns and visible source rows rather than paying a second
    // 1M-row decode/filter pass and boxing every source index.
    const shared = leaf.spec && (leaf.spec.kind === "markers-dense"
      || leaf.spec.kind === "markers-basic") ? leaf.spec : null;
    const size = shared ? shared.size : column(table, "size");
    const x = shared ? shared.x : decodeCoordinate(layer, table, "x");
    const y = shared ? shared.y : decodeCoordinate(layer, table, "y");
    const symbol = node.geometry.symbol === undefined ? "circle" : node.geometry.symbol;
    const precision = node.geometry.precision === undefined ? 4 : node.geometry.precision;
    const tx = node.matrix[4], ty = node.matrix[5];
    let rows = shared ? shared.rows : null;
    if (rows === null) {
      let visible = 0;
      for (let index = 0; index < size.length; index += 1) {
        if (size[index] !== 0) visible += 1;
      }
      rows = new Array(visible);
      let out = 0;
      for (let index = 0; index < size.length; index += 1) {
        if (size[index] === 0) continue;
        rows[out] = index;
        out += 1;
      }
    }
    const visible = rows.length;
    if (!visible) return null;
    let paintVisible;
    function getPaintVisible() {
      if (paintVisible) return paintVisible;
      const colorIndex = column(table, "color_index");
      const opacity = column(table, "opacity");
      const palette = paletteFor(styleFor(layer, manifest), manifest);
      const fillOpacity = leaf.effective["fill-opacity"] === undefined
        ? 1 : Number(leaf.effective["fill-opacity"]);
      const strokeWidth = (leaf.effective.stroke || "none") === "none" ? 0
        : Number(leaf.effective["stroke-width"] === undefined
          ? 1 : leaf.effective["stroke-width"]);
      const strokePaint = strokeWidth > 0 ? _nativePaint(leaf.effective.stroke) : null;
      const strokeAlpha = strokePaint
        ? strokePaint.alpha * Number(leaf.effective["stroke-opacity"] === undefined
          ? 1 : leaf.effective["stroke-opacity"])
        : 0;
      const groupOpacity = leaf.ancestorOpacity
        * (leaf.localOpacity === null ? 1 : leaf.localOpacity);
      const groupVisible = groupOpacity > 0;
      const paletteAlpha = palette.map(paintValue => {
        try {
          return _nativePaint(paintValue).alpha;
        } catch {
          return nativeGradientPaintVisible(paintValue, manifest) ? 1 : 0;
        }
      });
      paintVisible = rows.map((row) => {
        const rowOpacity = opacity[row] === 1 ? fillOpacity : opacity[row];
        const fillAlpha = paletteAlpha[colorIndex[row]] * rowOpacity;
        return groupVisible && (fillAlpha > 0 || strokeAlpha > 0);
      });
      return paintVisible;
    }
    if (pathIdentityMode) getPaintVisible();
    let X, Y, S;
    if (symbol === "circle" && visible === size.length) {
      X = x; Y = y; S = size;
    } else {
      X = new Float64Array(visible);
      Y = new Float64Array(visible);
      S = new Float32Array(visible);
      for (let out = 0; out < visible; out += 1) {
        const index = rows[out];
        const diameter = size[index];
        let xv = x[index], yv = y[index];
        if (symbol === "square") {
          // Same corner-quantization as the sparse trace so the pick center
          // agrees with the painted rect.
          xv = _quantize(xv - tx - diameter / 2, precision) + diameter / 2 + tx;
          yv = ty - _quantize(ty - yv - diameter / 2, precision) - diameter / 2;
        }
        X[out] = xv; Y[out] = yv; S[out] = diameter;
      }
    }
    const trace = {
      type: "scattergl",
      mode: "markers",
      cliponaxis: false,
      x: X, y: Y,
      name: layer.group_id || undefined,
      legendgroup: layer.group_id || undefined,
      showlegend: false,
      meta: {
        starplot_layer_id: layer.id,
        starplot_native_node: node.id,
        starplot_source_rows: shared ? rows : Uint32Array.from(rows),
        starplot_square_cap_pick: Boolean(leaf.basic && symbol === "circle"
          && leaf.effective["stroke-linecap"] === "square"),
      },
      marker: {
        size: S, sizemode: "diameter", sizeref: 1, sizemin: 0,
        symbol,
        // Fully transparent: the leaf plane owns the paint.  The pick radius
        // must still match the visible glyph so clip-edge vetoes agree, so
        // the width carries the leaf's real stroke width.
        color: "rgba(0,0,0,0)",
        opacity: 0,
        line: {
          color: "rgba(0,0,0,0)",
          width: (leaf.effective.stroke || "none") === "none" ? 0
            : (leaf.effective["stroke-width"] !== undefined
              ? leaf.effective["stroke-width"] : 1),
        },
      },
      hoverinfo: "skip",
    };
    const fields = layer.hover_fields || [];
    // Per-row customdata/text arrays would dominate the JS heap at this
    // scale: identity resolves through the bounded spatial pick grid over
    // the shared columns instead, and the trace stays pick-inert.
    if (rows.length > NATIVE_MAX_IDENTITY_ROWS) {
      if (manifest.extensions?.business_metadata?.layers[layer.id]) throw new Error("business metadata exceeds native identity budget");
      return trace;
    }
    // The leaf plane owns the paint, so the pick trace only exists to
    // anchor the data slot its synthesized events point at.  Keeping it
    // invisible skips the GL upload entirely -- an invisible trace never
    // paints, never hovers natively, and the axes carry explicit ranges,
    // so the axes, emitted event payloads, and curveNumber resolution are
    // unchanged.  Identity always resolves through the bounded spatial
    // grid, not Plotly's own GL pick: the grid converts pointer pixels
    // through the *live* axis transforms, while a transparent scattergl
    // surface can resolve clicks against a stale pick pass after a zoom
    // and emit a neighbouring row -- the grid is data-space, so it is
    // transform-current at every zoom level.
    trace.visible = false;
    leaf.gridEntry = {
      layerId: layer.id, trace, x: X, y: Y, size: S, rows,
      names: fields,
      fieldColumns: fields.map((name) => metadataColumn(table, name, layer, manifest)),
      // The carrier is transparent, but these candidates represent the
      // source rows' real leaf-plane fill/palette/opacity and stroke paint.
      // No-path picking keeps the established marker policy unchanged.
      paintVisible,
      getPaintVisible,
      symbol,
      squareCapPick: Boolean(leaf.basic && symbol === "circle"
        && leaf.effective["stroke-linecap"] === "square"),
      lineWidth: trace.marker.line.width, grid: null, maxRadiusPx: 0,
      curveNumber: null,
      paintOrder: leaf.order,
    };
    return trace;
  }

  // Grouping helper: ordered runs of equal keys become subpaths/rings.  The
  // compiler emits contiguous runs ordered by vertex_index.
  function _nativeRuns(ids, second) {
    const runs = [];
    for (let index = 0; index < ids.length; index += 1) {
      const key = second === null ? ids[index] : `${ids[index]}:${second[index]}`;
      if (!runs.length || runs[runs.length - 1].key !== key) {
        runs.push({ key, rows: [] });
      }
      runs[runs.length - 1].rows.push(index);
    }
    return runs;
  }

  // Order-exact dense marker paint plan.  A compound <path> rasterizes all
  // of its subpaths in a single fill pass followed by a single stroke pass,
  // so rows may share a path only when no painted-extent overlap could
  // expose the batching:
  //   * flat opaque rows of one (color,opacity) key may overlap freely --
  //     a same-colour union is pixel-identical to sequential paints;
  //   * translucent or stroked rows must additionally stay pairwise
  //     disjoint inside the chunk: otherwise later fills would not cover
  //     earlier stroke rings, and translucent overlaps would composite
  //     once instead of once per row;
  //   * url(#) gradient fills never merge -- objectBoundingBox resolves
  //     against the whole path's bounds, so each glyph needs its own path.
  //
  // Rows are leveled by the overlap DAG: level(r) is one deeper than the
  // deepest overlapping predecessor (rows inserted earlier in source
  // order).  Two rows at the same level can never overlap -- an overlap
  // would force the later one a level deeper -- so translucent/stroked
  // rows chunk by (style key, level): members are pairwise disjoint for
  // free, and emitting chunks in level order paints every overlapping
  // predecessor strictly first, the exact sequential native order.
  // Flat rows only order against DIFFERENT-key overlappers: each gets a
  // window [level, cap), where cap is the shallowest deeper different-key
  // overlapping successor, and fewest shared chunk positions are found
  // by interval point cover -- so a single flat key collapses to one
  // chunk even when its rows pile up, while alternating keys still fan
  // out per level.  sx/sy are the px-per-data scale used to inflate
  // screen-px extents into data space; the plan stays valid at any
  // larger scale and must be rebuilt when zooming out past it.
  function _denseMarkerPlan(spec, sx, sy, fail) {
    const rows = spec.rows;
    const strokeWidth = Number(spec.attrs["stroke-width"] || 0);
    const stroked = (spec.attrs.stroke || "none") !== "none" && strokeWidth > 0;
    const strokePaint = stroked ? _nativePaint(spec.attrs.stroke) : null;
    const strokeOpacity = spec.attrs["stroke-opacity"] === undefined
      ? 1 : Number(spec.attrs["stroke-opacity"]);
    const visibleStroke = strokePaint !== null && strokePaint.alpha * strokeOpacity > 0;
    // A compound <path> shares one fill-rule across all its subpaths:
    // under evenodd, coincident glyphs cancel to holes where the native
    // per-element output stays painted, so opaque union batching is only
    // valid under the nonzero default.  Level chunking stays exact either
    // way because same-level members are pairwise disjoint.
    const evenodd = (spec.attrs["fill-rule"] || "nonzero") === "evenodd";
    // Inflate every marker's painted extent by the stroke extent plus a
    // subpixel antialiasing margin so reported overlaps are a superset of
    // the rasterized ones.
    const pad = (stroked ? strokeWidth / 2 : 0) + 0.5;
    const count = rows.length;
    const rx = new Float64Array(count);
    const ry = new Float64Array(count);
    let maxR = 0;
    for (let r = 0; r < count; r += 1) {
      const index = rows[r];
      rx[r] = (spec.size[index] / 2 + pad) / sx;
      ry[r] = (spec.size[index] / 2 + pad) / sy;
      if (rx[r] > maxR) maxR = rx[r];
      if (ry[r] > maxR) maxR = ry[r];
    }
    const cell = maxR * 2 || 1;
    // Cell bounds decide the grid's storage: a dense Array wins on
    // catalog-scale scenes (millions of probes), while a sparse nested Map
    // keeps degenerate spreads from allocating a huge dense grid.  A
    // colliding bucket can only over-report overlaps -- extra chunks,
    // never wrong paint -- but the Array keeps even that case exact.
    let xMin = Infinity, xMax = -Infinity;
    let yMin = Infinity, yMax = -Infinity;
    for (let r = 0; r < count; r += 1) {
      const index = rows[r];
      const x = spec.x[index], y = spec.y[index];
      if (x < xMin) xMin = x;
      if (x > xMax) xMax = x;
      if (y < yMin) yMin = y;
      if (y > yMax) yMax = y;
    }
    const grid = new Map();
    let cells = null, cellCount = 0, cellSpan = 0, cellX0 = 0, cellY0 = 0;
    if (Number.isFinite(xMin)) {
      const cxLo = Math.floor((xMin - maxR) / cell);
      const cxHi = Math.floor((xMax + maxR) / cell);
      const cyLo = Math.floor((yMin - maxR) / cell);
      const cyHi = Math.floor((yMax + maxR) / cell);
      const wide = cxHi - cxLo + 1, high = cyHi - cyLo + 1;
      if (wide * high <= 4_000_000) {
        cellCount = wide * high;
        cellSpan = high;
        cellX0 = cxLo;
        cellY0 = cyLo;
      }
    }
    // One pass folds the per-row string work away: style keys become dense
    // integer ids keyed by the (color, opacity) pair, url() gradients get
    // their unique-per-row key directly, and the flat/gradient predicates
    // precompute against memoized palette checks.
    const keyIds = new Int32Array(count);
    const alphaOf = new Float64Array(count);
    const flatFlags = new Uint8Array(count);
    const gradientRows = new Uint8Array(count);
    const invisible = new Uint8Array(count);
    const colorOf = new Uint32Array(count);
    const keyIdByColor = new Map();
    const paintByColor = new Map();
    let nextKeyId = 0;
    for (let r = 0; r < count; r += 1) {
      const index = rows[r];
      const colorIndex = spec.colorIndex[index];
      colorOf[r] = colorIndex;
      let paint = paintByColor.get(colorIndex);
      if (paint === undefined) {
        const value = String(spec.palette[colorIndex]);
        const gradient = value.startsWith("url(");
        // url() fills keep their own gradient machinery; bounded flat
        // colors contribute their intrinsic alpha to the row's effective
        // alpha (a none/transparent paint contributes none at all).
        const flat = gradient ? null : _nativePaint(value);
        paint = {
          gradient,
          alpha: flat === null ? (gradient ? 1 : 0) : flat.alpha,
        };
        paintByColor.set(colorIndex, paint);
      }
      const alpha = spec.opacity[index] === 1
        ? spec.fillOpacity : spec.opacity[index];
      // alphaOf stays the emitted fill-opacity: the paint's intrinsic
      // alpha already lives inside the palette fill string, so folding it
      // into the emitted attribute would double-composite.
      alphaOf[r] = alpha;
      // Fill-opacity never suppresses the independent stroke channel.
      // Overall opacity stays on the isolated SVG group rather than each
      // row's paint. Only rows with neither visible fill nor stroke may be
      // omitted from the paint graph; picking still retains their identity.
      const effectiveAlpha = alpha * paint.alpha;
      invisible[r] = effectiveAlpha <= 0 && !visibleStroke ? 1 : 0;
      if (paint.gradient) {
        gradientRows[r] = 1;
        keyIds[r] = nextKeyId;
        nextKeyId += 1;
      } else {
        const opacity = spec.opacity[index];
        let byOpacity = keyIdByColor.get(colorIndex);
        if (byOpacity === undefined) {
          byOpacity = new Map();
          keyIdByColor.set(colorIndex, byOpacity);
        }
        let id = byOpacity.get(opacity);
        if (id === undefined) {
          id = nextKeyId;
          nextKeyId += 1;
          byOpacity.set(opacity, id);
        }
        keyIds[r] = id;
      }
      // Flat opaque paint needs no inside-chunk disjointness: members may
      // overlap as long as the chunk sits inside every member's window.
      // Under evenodd the union merge is never valid, and an
      // alpha-bearing paint (rgba/hex-alpha) can never join an opaque
      // union either.
      flatFlags[r] =
        (!paint.gradient && !stroked && !evenodd && effectiveAlpha >= 1) ? 1 : 0;
    }
    // Qualify before building any levels/chunks. Counts become live insertion
    // cursors after the prefix sum, so only three cell arrays and M row slots
    // coexist (including the offsets sentinel) within the 64 MiB budget.
    const qualifyCompact = () => {
      const intMax = 2_147_483_647;
      const budget = 64 * 1024 * 1024;
      if (count < 10_000 || count > intMax || !Number.isFinite(cell) || cell <= 0
          || !Number.isFinite(sx) || sx <= 0 || !Number.isFinite(sy) || sy <= 0
          || !Number.isSafeInteger(cellCount) || cellCount <= 0
          || !Number.isSafeInteger(cellSpan) || cellSpan <= 0
          || !Number.isSafeInteger(cellX0) || !Number.isSafeInteger(cellY0)
          || !Number.isSafeInteger(cellX0 + cellCount / cellSpan - 1)
          || !Number.isSafeInteger(cellY0 + cellSpan - 1)
          || 4 * (3 * cellCount + 1) > budget) return null;
      const cursors = new Int32Array(cellCount);
      let memberships = 0;
      for (let r = 0; r < count; r += 1) {
        const index = rows[r];
        const x = spec.x[index], y = spec.y[index];
        if (!Number.isSafeInteger(index) || index < 0
            || !Number.isFinite(x) || !Number.isFinite(y)
            || !Number.isFinite(rx[r]) || rx[r] <= 0
            || !Number.isFinite(ry[r]) || ry[r] <= 0) return null;
        if (invisible[r]) continue;
        const cx0 = Math.floor((x - rx[r]) / cell);
        const cx1 = Math.floor((x + rx[r]) / cell);
        const cy0 = Math.floor((y - ry[r]) / cell);
        const cy1 = Math.floor((y + ry[r]) / cell);
        const wide = cx1 - cx0 + 1, high = cy1 - cy0 + 1;
        if (!Number.isSafeInteger(cx0) || !Number.isSafeInteger(cx1)
            || !Number.isSafeInteger(cy0) || !Number.isSafeInteger(cy1)
            || wide < 1 || wide > 2 || high < 1 || high > 2
            || wide * high > 4) return null;
        memberships += wide * high;
        if (memberships > intMax || 4 * (3 * cellCount + 1 + memberships) > budget) return null;
        for (let cx = cx0; cx <= cx1; cx += 1) {
          for (let cy = cy0; cy <= cy1; cy += 1) {
            const ci = (cx - cellX0) * cellSpan + (cy - cellY0);
            if (!Number.isSafeInteger(ci) || ci < 0 || ci >= cellCount
                || cy < cellY0 || cy >= cellY0 + cellSpan
                || ++cursors[ci] > 64) return null;
          }
        }
      }
      const offsets = new Int32Array(cellCount + 1);
      for (let ci = 0; ci < cellCount; ci += 1) {
        offsets[ci + 1] = offsets[ci] + cursors[ci];
        cursors[ci] = offsets[ci];
      }
      return {
        offsets, cursors, members: new Int32Array(memberships),
        maxLevel: new Int32Array(cellCount),
      };
    };
    const compact = qualifyCompact();
    if (!compact && cellCount) cells = new Array(cellCount);
    const chunks = [];
    const chunksByKey = new Map();
    // Per-row plan state: the overlap level, the shallowest level a
    // different-key neighbour may occupy (caps a flat row's window), and
    // the flat-row windows deferred for the post-pass interval cover.
    const levels = new Int32Array(count);
    const caps = new Float64Array(count).fill(Infinity);
    const flatWindows = new Map();
    const square = spec.symbol === "square";
    const specX = spec.x, specY = spec.y;
    const cellAt = (cx, cy) => cells !== null
      ? cells[(cx - cellX0) * cellSpan + (cy - cellY0)]
      : (grid.get(cx) || undefined) && grid.get(cx).get(cy);
    // A cell keeps its rows bucketed by level so the overlap probe can
    // start at the deepest bucket and stop as soon as one bucket yields
    // an overlap -- a coincident pile then costs O(1) per row instead of
    // scanning the whole cell population.  Each bucket also tracks the
    // union box of its member extents, so the probe rejects a whole level
    // with four compares instead of an ellipse test per entry; extents
    // always cover the true painted region, so no real overlap is missed.
    // Buckets store planner-row positions; keyIds and flatFlags already
    // hold each row's style state.
    const newCell = () => ({ buckets: [], hasFlat: false });
    const insertEntry = (cx, cy, r, level, flat, x0, y0, x1, y1) => {
      let cellEntry;
      if (cells !== null) {
        const ci = (cx - cellX0) * cellSpan + (cy - cellY0);
        cellEntry = cells[ci];
        if (!cellEntry) {
          cellEntry = newCell();
          cells[ci] = cellEntry;
        }
      } else {
        let col = grid.get(cx);
        if (!col) {
          col = new Map();
          grid.set(cx, col);
        }
        cellEntry = col.get(cy);
        if (!cellEntry) {
          cellEntry = newCell();
          col.set(cy, cellEntry);
        }
      }
      cellEntry.hasFlat = cellEntry.hasFlat || flat;
      const buckets = cellEntry.buckets;
      let lo = 0, hi = buckets.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (buckets[mid].level < level) lo = mid + 1;
        else hi = mid;
      }
      let bucket = buckets[lo];
      if (!bucket || bucket.level !== level) {
        bucket = { level, rows: [], x0, y0, x1, y1 };
        buckets.splice(lo, 0, bucket);
      } else {
        if (x0 < bucket.x0) bucket.x0 = x0;
        if (y0 < bucket.y0) bucket.y0 = y0;
        if (x1 > bucket.x1) bucket.x1 = x1;
        if (y1 > bucket.y1) bucket.y1 = y1;
      }
      bucket.rows.push(r);
    };
    for (let r = 0; r < count; r += 1) {
      if (invisible[r]) continue;
      const index = rows[r];
      const x = specX[index], y = specY[index];
      const keyId = keyIds[r];
      const flat = flatFlags[r] === 1;
      const rxr = rx[r], ryr = ry[r];
      const ex0 = x - rxr, ex1 = x + rxr;
      const ey0 = y - ryr, ey1 = y + ryr;
      let best = 0;
      let cx0 = 0, cy0 = 0, cx1 = -1, cy1 = -1;
      if (Number.isFinite(x) && Number.isFinite(y)) {
        cx0 = Math.floor(ex0 / cell);
        cy0 = Math.floor(ey0 / cell);
        cx1 = Math.floor(ex1 / cell);
        cy1 = Math.floor(ey1 / cell);
        for (let cx = cx0; cx <= cx1; cx += 1) {
          for (let cy = cy0; cy <= cy1; cy += 1) {
            if (compact) {
              const ci = (cx - cellX0) * cellSpan + (cy - cellY0);
              if (compact.maxLevel[ci] <= best) continue;
              // Entries are source-ordered, not level-ordered: only stop
              // once the cell's actual maximum has been witnessed.
              for (let e = compact.offsets[ci]; e < compact.cursors[ci]; e += 1) {
                const m = compact.members[e];
                if (levels[m] <= best) continue;
                const i = rows[m];
                const dx = x - specX[i], dy = y - specY[i];
                const hit = square
                  ? Math.abs(dx) <= rxr + rx[m] && Math.abs(dy) <= ryr + ry[m]
                  : (dx / (rxr + rx[m])) ** 2 + (dy / (ryr + ry[m])) ** 2 <= 1;
                if (hit) {
                  best = levels[m];
                  if (best === compact.maxLevel[ci]) break;
                }
              }
              continue;
            }
            const cellEntry = cellAt(cx, cy);
            if (!cellEntry) continue;
            const buckets = cellEntry.buckets;
            // best already names a witnessed predecessor; an equal level
            // cannot improve it, even if that row also spans another cell.
            if (!buckets.length || buckets[buckets.length - 1].level <= best) {
              continue;
            }
            for (let l = buckets.length - 1; l >= 0; l -= 1) {
              const bucket = buckets[l];
              if (bucket.level <= best) break;
              if (ex0 > bucket.x1 || ex1 < bucket.x0
                  || ey0 > bucket.y1 || ey1 < bucket.y0) {
                continue;
              }
              const bucketRows = bucket.rows;
              for (let e = 0; e < bucketRows.length; e += 1) {
                const m = bucketRows[e];
                const i = rows[m];
                const dx = x - specX[i];
                const dy = y - specY[i];
                const hit = square
                  ? Math.abs(dx) <= rxr + rx[m]
                    && Math.abs(dy) <= ryr + ry[m]
                  : (dx / (rxr + rx[m])) ** 2
                    + (dy / (ryr + ry[m])) ** 2 <= 1;
                if (hit) {
                  best = bucket.level;
                  break;
                }
              }
            }
          }
        }
      }
      const level = best + 1;
      levels[r] = level;
      if (flat) {
        let windows = flatWindows.get(keyId);
        if (!windows) {
          windows = { colorIndex: colorOf[r], alpha: alphaOf[r], rows: [] };
          flatWindows.set(keyId, windows);
        }
        windows.rows.push(r);
      } else {
        let byLevel = chunksByKey.get(keyId);
        if (!byLevel) {
          byLevel = new Map();
          chunksByKey.set(keyId, byLevel);
        }
        // url() rows never share a chunk: their unique key isolates them.
        let target = byLevel.get(gradientRows[r] ? r : level);
        if (!target) {
          if (chunks.length >= NATIVE_MAX_DENSE_PATHS) {
            fail("marker paint chunks");
          }
          target = {
            colorIndex: colorOf[r], alpha: alphaOf[r],
            pos: level, rows: [], seq: chunks.length,
          };
          byLevel.set(gradientRows[r] ? r : level, target);
          chunks.push(target);
        }
        target.rows.push(index);
      }
      for (let cx = cx0; cx <= cx1; cx += 1) {
        for (let cy = cy0; cy <= cy1; cy += 1) {
          if (compact) {
            const ci = (cx - cellX0) * cellSpan + (cy - cellY0);
            compact.members[compact.cursors[ci]++] = r;
            if (level > compact.maxLevel[ci]) compact.maxLevel[ci] = level;
          } else {
            insertEntry(cx, cy, r, level, flat, ex0, ey0, ex1, ey1);
          }
        }
      }
    }
    // Flat windows close via cell neighbours rather than per-pair updates:
    // cap(r) is the shallowest level above level(r) any different-key row
    // sharing a cell reaches -- a superset of the painted-extent overlaps,
    // so the window is tighter than strictly required but never wrong.
    if (compact) {
      for (let ci = 0; ci < cellCount; ci += 1) {
        const start = compact.offsets[ci], end = compact.cursors[ci];
        for (let e = start; e < end; e += 1) {
          const r = compact.members[e];
          if (!flatFlags[r]) continue;
          for (let n = start; n < end; n += 1) {
            const m = compact.members[n];
            if (levels[m] > levels[r] && keyIds[m] !== keyIds[r]
                && levels[m] < caps[r]) caps[r] = levels[m];
          }
        }
      }
    } else {
      const allCells = cells !== null
        ? cells
        : Array.from(grid.values()).flatMap((col) => Array.from(col.values()));
      for (const cellEntry of allCells) {
        if (!cellEntry || !cellEntry.hasFlat) continue;
        // Descending insertions only lower minima: retain the winning key
        // and the smallest level of any other key, not a per-key Map.
        // Query the whole level before inserting its rows so peers never cap.
        let minKey = null;
        let minLevel = Infinity;
        let otherLevel = Infinity;
        const buckets = cellEntry.buckets;
        for (let l = buckets.length - 1; l >= 0; l -= 1) {
          const bucket = buckets[l];
          const batchLevel = bucket.level;
          const bucketRows = bucket.rows;
          for (const entryRow of bucketRows) {
            if (!flatFlags[entryRow]) continue;
            const entryKey = keyIds[entryRow];
            const candidate = entryKey === minKey ? otherLevel : minLevel;
            if (candidate < caps[entryRow]) caps[entryRow] = candidate;
          }
          for (let e = bucketRows.length - 1; e >= 0; e -= 1) {
            const entryKey = keyIds[bucketRows[e]];
            if (entryKey !== minKey) otherLevel = minLevel;
            minKey = entryKey;
            minLevel = batchLevel;
          }
        }
      }
    }
    // Interval point cover per flat key: fewest chunk positions hitting
    // every member's [level, cap) window.  Positions sort with the
    // disjoint chunks; an infinite cap floats to the end, which is safe
    // because it means no different-key successor overlaps at all.
    for (const windows of flatWindows.values()) {
      windows.rows.sort((a, b) => caps[a] - caps[b]);
      let covered = -Infinity;
      let target = null;
      for (const r of windows.rows) {
        if (levels[r] > covered) {
          if (chunks.length >= NATIVE_MAX_DENSE_PATHS) {
            fail("marker paint chunks");
          }
          covered = caps[r] - 1;
          target = {
            colorIndex: windows.colorIndex, alpha: windows.alpha,
            pos: covered, rows: [], seq: chunks.length,
          };
          chunks.push(target);
        }
        target.rows.push(rows[r]);
      }
    }
    // DOM order follows the position ordering, not creation order: a new
    // style key first appearing at a deep level creates its chunk before
    // a shallower chunk of another key that starts later.
    chunks.sort((a, b) => (a.pos - b.pos) || (a.seq - b.seq));
    return chunks;
  }

  const DENSE_ATLAS_PHASES = 16;
  const DENSE_ATLAS_BYTES = 32 * 1024 * 1024;
  const DENSE_ATLAS_MAX_FRAME_PIXELS = 48_000_000;
  const DENSE_ATLAS_ATTRS = new Set([
    "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
    "stroke-linejoin", "fill-rule", "paint-order",
  ]);

  // Native circles rasterize differently from equivalent SVG arc paths at
  // subpixel sizes. Cache their actual raster samples at device-pixel phases
  // rather than altering geometry, brightness or source rows. Only one
  // bounded flat-stroked circle batch per plan uses this paint surface.
  function _denseAtlasLayout(spec, dpr, cap = DENSE_ATLAS_BYTES) {
    if (spec.symbol !== "circle" || spec.rows.length < 100_000
        || ![1, 2].includes(dpr)
        || Object.keys(spec.attrs).some(key => !DENSE_ATLAS_ATTRS.has(key))
        || (spec.attrs["paint-order"] || "normal") !== "normal") return null;
    const strokeWidth = Number(spec.attrs["stroke-width"] || 0);
    const strokeOpacity = Number(spec.attrs["stroke-opacity"] ?? 1);
    if (!(strokeWidth > 0 && strokeWidth <= 2)
        || !(strokeOpacity >= 0 && strokeOpacity <= 1)) return null;
    try {
      if (!_nativePaint(spec.attrs.stroke)) return null;
      for (const color of spec.palette) _nativePaint(color);
    } catch (_) {
      return null;
    }
    if (spec.rows.length >= cap) return null;
    const styles = [], bySize = new Map(), bins = new Uint8Array(spec.rows.length);
    const phases = DENSE_ATLAS_PHASES;
    let width = 0, height = 0;
    for (let i = 0; i < spec.rows.length; i += 1) {
      const row = spec.rows[i], size = spec.size[row];
      const colorIndex = spec.colorIndex[row];
      const alpha = spec.opacity[row] === 1 ? Number(spec.fillOpacity) : spec.opacity[row];
      if (!(size > 0 && size <= 32) || !(alpha >= 0 && alpha <= 1)
          || colorIndex >= spec.palette.length || colorIndex < 0) return null;
      let byColor = bySize.get(size);
      if (!byColor) bySize.set(size, byColor = new Map());
      let byAlpha = byColor.get(colorIndex);
      if (!byAlpha) byColor.set(colorIndex, byAlpha = new Map());
      let index = byAlpha.get(alpha);
      if (index === undefined) {
        if (styles.length >= 64) return null;
        const radius = _quantize(size / 2, spec.precision);
        const pad = Math.ceil((radius + strokeWidth / 2) * dpr) + 1;
        const tile = 2 * pad + 1, side = phases * tile;
        index = styles.length;
        const style = {radius, pad, tile, offset: width, color: spec.palette[colorIndex], alpha};
        width += side;
        height = Math.max(height, side);
        if (width > 8192 || height > 8192 || width * height * 4 + bins.byteLength > cap) return null;
        byAlpha.set(alpha, index);
        styles.push(style);
      }
      bins[i] = index;
    }
    return {width, height, styles, bins, dpr, phases, bytes: width * height * 4 + bins.byteLength};
  }

  async function _densePrepareAtlas(spec, document, budget) {
    if (!document?.defaultView || !budget || budget.bytes) return null;
    const view = document.defaultView;
    let atlas;
    try {
      atlas = _denseAtlasLayout(spec, view.devicePixelRatio);
      if (!atlas) return null;
      // All colors passed the bounded CSS color parser above, so these
      // generated SVG attributes cannot contain arbitrary markup or URLs.
      const circles = [];
      for (const {radius, pad, tile, offset, color, alpha} of atlas.styles) {
        for (let y = 0; y < atlas.phases; y += 1) {
          for (let x = 0; x < atlas.phases; x += 1) {
            circles.push(`<circle cx="${offset + tile * x + pad + x / atlas.phases}" cy="${tile * y + pad + y / atlas.phases}" r="${radius * atlas.dpr}" fill="${color}" fill-opacity="${alpha}"/>`);
          }
        }
      }
      const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${atlas.width}" height="${atlas.height}"><g stroke="${spec.attrs.stroke}" stroke-width="${Number(spec.attrs["stroke-width"]) * atlas.dpr}" stroke-opacity="${Number(spec.attrs["stroke-opacity"] ?? 1)}">${circles.join("")}</g></svg>`;
      const url = view.URL.createObjectURL(new view.Blob([svg], {type: "image/svg+xml"}));
      try {
        const image = new view.Image();
        image.src = url;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = atlas.width;
        canvas.height = atlas.height;
        const ctx = canvas.getContext("2d");
        if (!ctx) return null;
        ctx.drawImage(image, 0, 0);
        atlas.source = ctx.getImageData(0, 0, atlas.width, atlas.height).data;
        // Reuse readback as premultiplied pixels; source-over must occur in
        // original row order, independently of the vector chunk planner.
        for (let p = 0; p < atlas.source.length; p += 4) {
          const alpha = atlas.source[p + 3] / 255;
          for (let k = 0; k < 3; k += 1) atlas.source[p + k] = Math.round(atlas.source[p + k] * alpha);
        }
        canvas.width = canvas.height = 0;
      } finally {
        view.URL.revokeObjectURL(url);
      }
      budget.bytes = atlas.bytes;
      return atlas;
    } catch (_) {
      return null;
    }
  }

  function _denseAtlasCompose(spec, atlas, frame, matrix, originX, originY) {
    const {width, height, data: dst} = frame;
    const {phases, dpr, source, bins, styles} = atlas;
    dst.fill(0);
    for (let i = 0; i < spec.rows.length; i += 1) {
      const row = spec.rows[i], style = styles[bins[i]], t = style.tile;
      const xp = Math.round(((matrix.a * spec.x[row] + matrix.e) - originX) * dpr * phases);
      const yp = Math.round(((matrix.d * spec.y[row] + matrix.f) - originY) * dpr * phases);
      const x = Math.floor(xp / phases) - style.pad;
      const y = Math.floor(yp / phases) - style.pad;
      if (x + t <= 0 || y + t <= 0 || x >= width || y >= height) continue;
      const tx = style.offset + t * ((xp % phases + phases) % phases);
      const ty = t * ((yp % phases + phases) % phases);
      const j0 = Math.max(0, -y), j1 = Math.min(t, height - y);
      const i0 = Math.max(0, -x), i1 = Math.min(t, width - x);
      for (let j = j0; j < j1; j += 1) {
        let s = ((ty + j) * atlas.width + tx + i0) * 4;
        let d = ((y + j) * width + x + i0) * 4;
        for (let k = i0; k < i1; k += 1, s += 4, d += 4) {
          const alpha = source[s + 3];
          if (!alpha) continue;
          const keep = (255 - alpha) / 255;
          dst[d] = source[s] + dst[d] * keep;
          dst[d + 1] = source[s + 1] + dst[d + 1] * keep;
          dst[d + 2] = source[s + 2] + dst[d + 2] * keep;
          dst[d + 3] = alpha + dst[d + 3] * keep;
        }
      }
    }
    // putImageData takes straight-alpha pixels, not premultiplied channels.
    for (let d = 0; d < dst.length; d += 4) {
      const alpha = dst[d + 3];
      if (!alpha || alpha === 255) continue;
      const inv = 255 / alpha;
      dst[d] *= inv;
      dst[d + 1] *= inv;
      dst[d + 2] *= inv;
    }
  }

  function _densePaintAtlas(item, root, document) {
    const atlas = item.leaf.spec.atlas;
    const fallback = () => {
      if (item.atlasPaint) {
        item.atlasPaint.canvas.width = item.atlasPaint.canvas.height = 0;
        item.atlasPaint.host.remove();
        item.atlasPaint = null;
        item.plan = item.planScale = item.lastScale = null;
      }
      return false;
    };
    const view = document.defaultView;
    if (!atlas || !view || view.devicePixelRatio !== atlas.dpr) return fallback();
    try {
      // Canvas glyphs use device-pixel samples. A CSS-scaled embedding or
      // transformed SVG root would change the vector glyph's screen radius;
      // retain vector paint rather than silently cancel that scale.
      const outer = root.getScreenCTM();
      if (!outer || Math.abs(outer.a - 1) > 1e-9 || Math.abs(outer.d - 1) > 1e-9
          || outer.b !== 0 || outer.c !== 0) return fallback();
      const m = item.el.getScreenCTM();
      if (!m || m.b !== 0 || m.c !== 0 || m.a === 0 || m.d === 0
          || ![m.a, m.d, m.e, m.f].every(Number.isFinite)) return fallback();
      const rect = root.getBoundingClientRect(), dpr = atlas.dpr;
      const originX = Math.floor(rect.left * dpr) / dpr;
      const originY = Math.floor(rect.top * dpr) / dpr;
      const width = Math.ceil(rect.right * dpr) - Math.floor(rect.left * dpr);
      const height = Math.ceil(rect.bottom * dpr) - Math.floor(rect.top * dpr);
      if (!(width > 0 && height > 0 && width <= 16384 && height <= 16384
          && width * height <= DENSE_ATLAS_MAX_FRAME_PIXELS)) return fallback();
      const key = [m.a, m.d, m.e - originX, m.f - originY, width, height, dpr].join("|");
      let paint = item.atlasPaint;
      if (!paint) {
        const host = _nativeEl(document, "foreignObject", {"pointer-events": "none", x: 0, y: 0});
        const canvas = document.createElementNS("http://www.w3.org/1999/xhtml", "canvas");
        canvas.style.cssText = "display:block;pointer-events:none";
        host.appendChild(canvas);
        const ctx = canvas.getContext("2d");
        if (!ctx) return fallback();
        item.el.replaceChildren(host);
        item.atlasPaint = paint = {host, canvas, ctx, frame: null, key: null};
        item.plan = item.planScale = item.lastScale = null;
      }
      // Cancel the leaf's data-space transform for the raster only. The
      // leaf-local clip and every surrounding group/opacity remain SVG-native.
      paint.host.setAttribute("transform", `matrix(${1/m.a},0,0,${1/m.d},${(originX-m.e)/m.a},${(originY-m.f)/m.d})`);
      if (key === paint.key) return true;
      if (!paint.frame || paint.canvas.width !== width || paint.canvas.height !== height) {
        paint.canvas.width = width;
        paint.canvas.height = height;
        paint.canvas.style.width = `${width / dpr}px`;
        paint.canvas.style.height = `${height / dpr}px`;
        paint.host.setAttribute("width", width / dpr);
        paint.host.setAttribute("height", height / dpr);
        paint.frame = paint.ctx.createImageData(width, height);
      }
      _denseAtlasCompose(item.leaf.spec, atlas, paint.frame, m, originX, originY);
      paint.ctx.putImageData(paint.frame, 0, 0);
      paint.key = key;
      return true;
    } catch (_) {
      return fallback();
    }
  }

  // Rebuild a dense leaf's chunk elements for the current px-per-data
  // scale: wipe the stale paths, emit one path per chunk (split at the
  // subpath bound), then fill every path's geometry.
  function _denseBuildLeaf(item, sx, sy, doc, ns) {
    const spec = item.leaf.spec;
    const chunks = _denseMarkerPlan(
      spec, sx, sy,
      (feature) => _nativeFail(item.leaf.node, feature, item.leaf.clip),
    );
    const stroked = (spec.attrs.stroke || "none") !== "none"
      && Number(spec.attrs["stroke-width"] || 0) > 0;
    const solid = !spec.attrs["stroke-dasharray"]
      || spec.attrs["stroke-dasharray"] === "none";
    const strokeWidth = Number(spec.attrs["stroke-width"] || 0);
    const strokePaint = stroked ? _nativePaint(spec.attrs.stroke) : null;
    const strokeOpaque = strokePaint !== null && strokePaint.alpha
      * (spec.attrs["stroke-opacity"] === undefined ? 1 : Number(spec.attrs["stroke-opacity"])) >= 1;
    const order = String(spec.attrs["paint-order"] || "normal").trim().toLowerCase().split(/\s+/);
    const strokeFirst = order.indexOf("stroke") >= 0
      && (order.indexOf("fill") < 0 || order.indexOf("stroke") < order.indexOf("fill"));
    let emittedPaths = 0;
    for (const chunk of chunks) {
      chunk.outline = spec.symbol === "circle" && stroked && solid
        && chunk.rows.some((row) => strokeWidth >= spec.size[row]);
      chunk.omitFill = chunk.outline && strokeOpaque && !strokeFirst
        && chunk.rows.every((row) => strokeWidth >= spec.size[row]);
      const slices = Math.ceil(chunk.rows.length / NATIVE_DENSE_PATH_CHUNK);
      emittedPaths += slices * (chunk.outline && !chunk.omitFill ? 2 : 1);
      if (emittedPaths > NATIVE_MAX_DENSE_PATHS) {
        _nativeFail(item.leaf.node, "marker paint chunks", item.leaf.clip);
      }
    }
    item.el.replaceChildren();
    for (const chunk of chunks) {
      const pathAttrs = {};
      for (const [key, value] of Object.entries(spec.attrs)) {
        pathAttrs[key] = nativeLocalizePaint(value, ns);
      }
      pathAttrs.fill = nativeLocalizePaint(spec.palette[chunk.colorIndex], ns);
      if (chunk.alpha !== 1) pathAttrs["fill-opacity"] = chunk.alpha;
      if (stroked) pathAttrs["vector-effect"] = "non-scaling-stroke";
      // Chromium's generic path stroker leaves an inner hole when a
      // closed circle is over-stroked; native <circle> paints the entire
      // disc instead. A filled annulus preserves that silhouette without
      // creating one DOM circle per catalog row. Disjoint chunk members
      // can share these fill/stroke passes without changing paint order.
      const strokeAttrs = chunk.outline ? {
        fill: nativeLocalizePaint(spec.attrs.stroke, ns),
        "fill-opacity": spec.attrs["stroke-opacity"] === undefined
          ? 1 : spec.attrs["stroke-opacity"],
        "fill-rule": "evenodd", stroke: "none",
      } : null;
      if (chunk.outline) {
        pathAttrs.stroke = "none";
        delete pathAttrs["vector-effect"];
      }
      const count = Math.ceil(chunk.rows.length / NATIVE_DENSE_PATH_CHUNK);
      chunk.els = [];
      chunk.strokeEls = [];
      for (let c = 0; c < count; c += 1) {
        const path = chunk.omitFill ? null : _nativeEl(doc, "path", pathAttrs);
        const outline = chunk.outline ? _nativeEl(doc, "path", strokeAttrs) : null;
        if (outline && strokeFirst) item.el.appendChild(outline);
        if (path) item.el.appendChild(path);
        if (outline && !strokeFirst) item.el.appendChild(outline);
        chunk.els.push(path);
        if (outline) chunk.strokeEls.push(outline);
      }
    }
    item.plan = chunks;
    item.planScale = { sx, sy };
    _denseFillPaths(item, sx, sy);
  }

  // Rewrite every chunk path's d for the current scale; marker size is a
  // fixed screen-px measure so each radius is compensated per row.
  function _denseFillPaths(item, sx, sy) {
    const spec = item.leaf.spec;
    const square = spec.symbol === "square";
    const stroked = (spec.attrs.stroke || "none") !== "none"
      && Number(spec.attrs["stroke-width"] || 0) > 0;
    const parts = [];
    const strokeParts = [];
    const ellipse = (cx, cy, rx, ry) => {
      if (!Number.isFinite(rx * 2) || !Number.isFinite(ry * 2)) {
        _nativeFail(item.leaf.node, "native dense radius is not finite", item.leaf.clip);
      }
      return `M${cx - rx},${cy}a${rx},${ry} 0 1 0 ${2 * rx},0`
        + `a${rx},${ry} 0 1 0 ${-2 * rx},0Z`;
    };
    // Catalog palettes reuse a handful of diameters: the quantized radius
    // pair and the whole trailing command depend only on size and scale,
    // so memoize them per size value instead of rebuilding them per row.
    const radiusBySize = new Map();
    const tailBySize = new Map();
    for (const chunk of item.plan) {
      for (let c = 0; c < chunk.els.length; c += 1) {
        const start = c * NATIVE_DENSE_PATH_CHUNK;
        const end = Math.min(start + NATIVE_DENSE_PATH_CHUNK, chunk.rows.length);
        parts.length = 0;
        strokeParts.length = 0;
        for (let r = start; r < end; r += 1) {
          const index = chunk.rows[r];
          const diameter = spec.size[index];
          let rr = radiusBySize.get(diameter);
          if (rr === undefined) {
            // Precision belongs to the source pixel glyph, not the zoomed
            // data frame. Rounding after scale compensation can collapse a
            // fixed-size marker to radius zero at high magnification.
            const radius = _quantize(diameter / 2, spec.precision);
            rr = [radius / sx, radius / sy];
            if (!Number.isFinite(rr[0] * 2) || !Number.isFinite(rr[1] * 2)) {
              _nativeFail(item.leaf.node, "native dense radius is not finite", item.leaf.clip);
            }
            radiusBySize.set(diameter, rr);
          }
          const rx = rr[0], ry = rr[1];
          const cx = spec.x[index], cy = spec.y[index];
          if (chunk.outline) {
            const halfStroke = Number(spec.attrs["stroke-width"]) / 2;
            strokeParts.push(ellipse(cx, cy,
              _quantize(diameter / 2 + halfStroke, spec.precision) / sx,
              _quantize(diameter / 2 + halfStroke, spec.precision) / sy));
            if (diameter / 2 > halfStroke) {
              const innerRadius = _quantize(diameter / 2 - halfStroke, spec.precision);
              const innerX = innerRadius / sx;
              const innerY = innerRadius / sy;
              if (innerX > 0 && innerY > 0) strokeParts.push(ellipse(cx, cy, innerX, innerY));
            }
          }
          if (chunk.omitFill) continue;
          if (square) {
            parts.push(
              `M${cx - rx},${cy - ry}h${2 * rx}v${2 * ry}h${-2 * rx}Z`);
          } else if (!stroked && diameter / 2 < _DENSE_SUBPIXEL_RADIUS_PX) {
            // Chrome rasterizes arc subpaths with measurably less coverage
            // than <circle> elements at subpixel radii (verified ~-5..-30%
            // by pixel sum below r<1.4).  Below this radius the circular
            // silhouette is unresolvable anyway, so emit an equal-area
            // axis-aligned rect - exact pixel coverage, same rasterized
            // brightness as the native circle, and cheaper to flatten.
            const half = rx * _DENSE_EQUAL_AREA_HALF;
            const halfY = ry * _DENSE_EQUAL_AREA_HALF;
            let tail = tailBySize.get(diameter);
            if (tail === undefined) {
              tail = `h${2 * half}v${2 * halfY}h${-2 * half}Z`;
              tailBySize.set(diameter, tail);
            }
            parts.push(`M${cx - half},${cy - halfY}${tail}`);
          } else {
            let tail = tailBySize.get(diameter);
            if (tail === undefined) {
              tail = `a${rx},${ry} 0 1 0 ${2 * rx},0`
                + `a${rx},${ry} 0 1 0 ${-2 * rx},0Z`;
              tailBySize.set(diameter, tail);
            }
            parts.push(`M${cx - rx},${cy}${tail}`);
          }
        }
        if (chunk.els[c]) chunk.els[c].setAttribute("d", parts.join(""));
        if (chunk.outline) chunk.strokeEls[c].setAttribute("d", strokeParts.join(""));
      }
    }
  }

  // A marker row becomes a plain SVG glyph (paper-plane decorative markers).
  function _nativeGlyphFor(symbol, size) {
    if (symbol === "square") {
      return {
        tag: "rect",
        attrs: { x: -size / 2, y: -size / 2, width: size, height: size },
      };
    }
    return { tag: "circle", attrs: { cx: 0, cy: 0, r: size / 2 } };
  }

  // Only the PNG bytes are on the wire, never a URL. Check bounds before
  // handing compressed input to the browser or creating a data URI.
  function nativeImageHref(table, layer, fail) {
    const png = column(table, "png");
    if (Object.prototype.toString.call(png) !== "[object Uint8Array]"
        || png.length !== layer.row_count || png.length < 57 || png.length > 10_000_000
        || table.getChild("png").nullCount) fail("invalid PNG byte column");
    const view = new DataView(png.buffer, png.byteOffset, png.byteLength);
    if (view.getUint32(0) !== 0x89504e47 || view.getUint32(4) !== 0x0d0a1a0a
        || view.getUint32(8) !== 13 || view.getUint32(12) !== 0x49484452) fail("invalid PNG header");
    const w = view.getUint32(16), h = view.getUint32(20);
    if (!(w && h && w <= 8192 && h <= 8192 && w * h <= 4096 ** 2)
        || png[24] !== 8 || ![2, 6].includes(png[25]) || png[26] || png[27] || png[28]) {
      fail("unsupported PNG dimensions or format");
    }
    let offset = 33;
    while (offset + 12 <= png.length && view.getUint32(offset + 4) === 0x49444154) {
      offset += 12 + view.getUint32(offset);
    }
    if (offset === 33 || offset + 12 !== png.length || view.getUint32(offset) !== 0
        || view.getUint32(offset + 4) !== 0x49454e44 || view.getUint32(offset + 8) !== 0xae426082) {
      fail("invalid PNG content");
    }
    const parts = ["data:image/png;base64,"];
    const block = 3 * 8192;
    for (let i = 0; i < png.length; i += block) {
      parts.push(global.btoa(String.fromCharCode(...png.subarray(i, i + block))));
    }
    return parts.join("");
  }

  // Decode a non-marker leaf into a DOM-ready spec: verbatim attrs plus path
  // or glyph rows in figure-space y-up coordinates.  Pure - no DOM access.
  function nativeLeafData(leaf, table, manifest) {
    const node = leaf.node, layer = leaf.layer;
    const fail = (feature) => _nativeFail(node, feature, leaf.clip);
    const attrs = { ...leaf.effective };
    if (leaf.kind === "image") {
      const { x, y, width, height } = node.geometry;
      return { kind: "image", attrs, image: {
        x, y, width, height, preserveAspectRatio: "none",
        transform: "matrix(" + node.matrix.join(",") + ")",
        href: nativeImageHref(table, layer, fail),
      } };
    }
    const x = decodeCoordinate(layer, table, "x");
    const y = decodeCoordinate(layer, table, "y");
    if (NATIVE_PATH_KINDS.has(leaf.kind)) {
      const isPoly = leaf.kind === "polygon" || leaf.kind === "rect";
      const first = column(table, isPoly ? "polygon_id" : "path_id");
      const rings = isPoly ? column(table, "ring_id") : null;
      const order = column(table, "vertex_index");
      void order; // ordering is implicit in row order
      const paths = _nativeRuns(first, rings).map((run) => ({
        points: run.rows.map((index) => [x[index], y[index]]),
        closed: isPoly,
      }));
      return { kind: leaf.kind, paths, attrs };
    }
    if (leaf.kind === "text") {
      const text = column(table, "text");
      const rotation = column(table, "rotation");
      const xo = column(table, "x_offset");
      const yo = column(table, "y_offset");
      const styles = column(table, "style_id");
      for (let index = 1; index < styles.length; index += 1) {
        if (styles[index] !== styles[0]) fail("per-row text styles");
      }
      if (node.geometry.attachment !== undefined) {
        if ([text, x, y, rotation, xo, yo, styles].some(values => values.length !== 1)) {
          fail("data text attachment requires one text row");
        }
        if (rotation[0] !== 0 || xo[0] !== 0 || yo[0] !== 0) fail("data text attachment legacy offset/rotation");
        if (text[0] !== node.geometry.text) fail("data text attachment content mismatch");
        const [a, b, c, d, tx, ty] = node.matrix;
        const origin = [a * node.geometry.x + c * node.geometry.y + tx,
          b * node.geometry.x + d * node.geometry.y + ty];
        for (const [index, axis] of ["x", "y"].entries()) {
          const actual = index === 0 ? x[0] : y[0];
          const tolerance = (layer.coordinate_encoding[axis].max_error_pixels || 0) + 1e-6;
          if (!Number.isFinite(actual) || Math.abs(actual - origin[index]) > tolerance) fail("data text attachment origin mismatch");
        }
        const [ax, ay] = node.geometry.attachment.anchor;
        const anchor = [a * ax + c * ay + tx, b * ax + d * ay + ty];
        if (![...origin, ...anchor].every(Number.isFinite)) fail("data text attachment coordinates");
        return { kind: "text", attrs, glyphs: [{ tag: "text", text: text[0],
          x: origin[0], y: origin[1], attachment: { anchor,
            offset: [origin[0] - anchor[0], origin[1] - anchor[1]] } }] };
      }
      return {
        kind: "text",
        glyphs: Array.from({ length: text.length }, (_, index) => ({
          tag: "text", text: String(text[index]),
          x: x[index], y: y[index],
          // The native rotation lives in the node's flip*rotation matrix; the
          // column only carries the recording-canvas convention (always 0 here).
          rotation: leaf.rotation || (Number(rotation[index]) || 0),
          dx: Number(xo[index]) || 0, dy: Number(yo[index]) || 0,
        })),
        attrs,
      };
    }
    // circle / ellipse leaves and paper-plane marker batches: one glyph per
    // row, filled by palette and stroked by the leaf's own attrs.
    const size = column(table, "size");
    const colorIndex = column(table, "color_index");
    const opacity = column(table, "opacity");
    const palette = paletteFor(styleFor(layer, manifest), manifest);
    if (!palette.length) fail("missing/gradient glyph palette");
    const strokeOpacity = Number(attrs["stroke-opacity"] ?? 1);
    const exactCircles = leaf.kind === "markers" && leaf.plane === "data"
      && (node.geometry.symbol || "circle") === "circle"
      && size.length > NATIVE_HTML_MAX_MARKER_ROWS && size.length <= NATIVE_EXACT_CIRCLE_SCENE_ROWS
      && size.length === Number(layer.row_count)
      && attrs.pathLength === undefined
      && (attrs.stroke || "none") !== "none" && Number(attrs["stroke-width"] ?? 1) > 0
      && strokeOpacity > 0 && strokeOpacity < 1
      && palette.every(paint => !NATIVE_PAINT_REF.test(String(paint)))
      && manifest.layers.reduce((rows, candidate) => rows
        + (candidate.kind === "scatter" ? Number(candidate.row_count) : 0), 0) <= NATIVE_EXACT_CIRCLE_SCENE_ROWS;
    // This chooses a more faithful paint implementation for an already
    // admitted dense leaf. Its flat palette and scene-wide row cap stay
    // within the existing preflight element budget, without new schema or
    // interaction semantics. Larger catalogs keep the bounded dense path.
    const basic = nativeBasicMarker(node, leaf.plane, attrs) || exactCircles;
    if (leaf.kind === "markers" && leaf.plane === "data"
        && (basic || size.length > NATIVE_HTML_MAX_MARKER_ROWS
            || node.geometry.dense === true)) {
      // Dense batch: per-row columns are kept verbatim and the leaf paints
      // them through order-exact paint chunks (see _denseMarkerPlan): rows
      // only share a compound path when no painted-extent overlap could
      // expose the batching, so source paint order, alpha compositing,
      // stroke rings, and per-glyph gradient bounds stay exact.  Chunk
      // boundaries depend on screen-px extents, so sync() recomputes the
      // plan whenever the px-per-data scale shrinks past the planned one.
      const symbol = node.geometry.symbol === undefined ? "circle" : node.geometry.symbol;
      const precision = node.geometry.precision === undefined ? 4 : node.geometry.precision;
      let visible = 0;
      for (let index = 0; index < size.length; index += 1) {
        const diameter = size[index];
        if (!Number.isFinite(diameter) || diameter < 0) fail("invalid pixel diameter");
        if (colorIndex[index] < 0 || colorIndex[index] >= palette.length) {
          fail("palette index out of range");
        }
        if (diameter === 0) continue;   // invisible, as in native SVG
        // Non-finite coordinates (e.g. a back-facing orthographic point)
        // never paint in native output either; keeping them would write
        // NaN into a shared path's d and truncate its later subpaths.
        if (!Number.isFinite(x[index]) || !Number.isFinite(y[index])) continue;
        visible += 1;
      }
      const rows = new Uint32Array(visible);
      let out = 0;
      for (let index = 0; index < size.length; index += 1) {
        const diameter = size[index];
        if (diameter === 0 || !Number.isFinite(x[index]) || !Number.isFinite(y[index])) {
          continue;
        }
        rows[out] = index;
        out += 1;
      }
      const { fill: _f, "fill-opacity": _fo, ...rest } = attrs;
      void _f;
      if (basic) {
        const refs = new Set();
        for (const row of rows) {
          const match = /^url\(#([^)]*)\)$/.exec(String(palette[colorIndex[row]]));
          if (match) refs.add(match[1]);
        }
        const definitions = manifest.extensions.native_display.definitions || {};
        // Count the leaf wrapper and both emitted definitions (the shared
        // y-up definition plus this mode's native-y-down variant) and stops.
        let overhead = 1;
        for (const ref of refs) {
          const gradient = definitions[ref];
          if (!gradient || !NATIVE_GRADIENT_KINDS.has(gradient.kind)) fail("marker paint");
          overhead += 2 * (1 + (gradient.geometry.stops || []).length);
        }
        if (visible + overhead > NATIVE_MAX_DENSE_PATHS) fail("native basic glyph budget");
        return {
          kind: "markers-basic", symbol, precision, x, y,
          size, colorIndex, opacity, rows, palette, attrs: rest,
          fillOpacity: _fo === undefined ? 1 : _fo, gradientRefs: refs,
        };
      }
      return {
        kind: "markers-dense", symbol, precision, x, y,
        size, colorIndex, opacity, rows,
        palette, attrs: rest,
        // Leaf fill-opacity applies to rows that do not set their own
        // (native: attribute absent -> inherits the batch-level value).
        fillOpacity: _fo === undefined ? 1 : _fo,
      };
    }
    const kind = leaf.kind === "markers"
      ? (node.geometry.symbol === undefined ? "circle" : node.geometry.symbol)
      : leaf.kind;
    // Leaf attrs minus the channels the per-row palette carries; the leaf's
    // fill-opacity stays the fallback for rows that do not set their own
    // (same contract as the dense-bucket fillOpacity above).
    const { fill, "fill-opacity": leafFillOpacity, ...rest } = attrs;
    void fill;
    const glyphs = [];
    for (let index = 0; index < size.length; index += 1) {
      const diameter = size[index];
      if (!Number.isFinite(diameter) || diameter < 0) fail("invalid pixel diameter");
      if (colorIndex[index] < 0 || colorIndex[index] >= palette.length) {
        fail("palette index out of range");
      }
      if (diameter === 0) continue;   // invisible, as in native SVG
      let glyph;
      if (kind === "ellipse") {
        const g = node.geometry || {};
        glyph = {
          tag: "ellipse",
          attrs: { cx: 0, cy: 0, rx: g.rx, ry: g.ry },
        };
      } else {
        glyph = _nativeGlyphFor(kind, diameter);
      }
      glyph.x = x[index];
      glyph.y = y[index];
      // Ellipse symbols carry rotate(angle, cx, cy) - folded into the node
      // matrix - so the glyph must reapply the recorded angle about its
      // center anchor.
      if (leaf.rotation) glyph.rotation = leaf.rotation;
      const rowOpacity = opacity[index] === 1 ? leafFillOpacity : opacity[index];
      glyph.attrs = {
        ...glyph.attrs,
        fill: palette[colorIndex[index]],
        "fill-opacity": rowOpacity === undefined ? undefined : rowOpacity,
      };
      glyphs.push(glyph);
    }
    return { kind: leaf.kind, glyphs, attrs: rest };
  }

  // Serialize grouped points to an SVG path d (figure-space y-up data).
  function nativePathData(paths) {
    return paths.map((path) => `M${path.points.map((p) => `${p[0]},${p[1]}`).join("L")}${path.closed ? "Z" : ""}`).join("");
  }

  function nativeInteractivePathEntry(leaf, table) {
    const { node, layer } = leaf;
    const fail = (feature) => _nativeFail(node, feature, leaf.clip);
    const fields = layer.hover_fields || [];
    if (!fields.includes("object_id")) fail("interactive path missing object identity");
    const fieldColumns = fields.map((name) => {
      const values = column(table, name, false);
      if (!values) fail(`interactive path missing ${name} column`);
      if (values.length !== Number(table.numRows)) {
        fail(`interactive path invalid ${name} column length`);
      }
      return values;
    });
    const objectColumn = fieldColumns[fields.indexOf("object_id")];
    if (!objectColumn.length) return null;
    const objectId = objectColumn[0];
    // object_id is an existing string-wire column in Arrow transport; do not
    // invent a numeric-only HTML identity representation.
    const validObjectId = typeof objectId === "string"
      && objectId.length > 0 && !/\s/.test(objectId);
    if (!validObjectId) {
      fail("interactive path invalid object identity");
    }
    for (let field = 0; field < fieldColumns.length; field += 1) {
      const values = fieldColumns[field], first = values[0];
      for (let row = 1; row < values.length; row += 1) {
        const value = values[row];
        const equal = value === first || (Number.isNaN(value) && Number.isNaN(first));
        if (!equal) fail(`interactive path mixes ${fields[field]} values`);
      }
    }
    const indexGeometry = nativePathIndexGeometry(leaf);
    if (!indexGeometry) return null;
    const attrs = leaf.effective;
    const stroke = (attrs.stroke || "none") !== "none"
      && Number(attrs["stroke-width"] === undefined ? 1 : attrs["stroke-width"]) > 0;
    const miterLimit = Number(attrs["stroke-miterlimit"] || 4);
    const strokeExtentPx = stroke
      ? Number(attrs["stroke-width"] === undefined ? 1 : attrs["stroke-width"])
        * Math.max(1, miterLimit) / 2
      : 0;
    return {
      kind: "path", layerId: layer.id, nodeId: node.id, leaf,
      paintOrder: leaf.order, names: fields, fieldColumns, row: 0,
      x: null, y: null, size: null, rows: null,
      ...indexGeometry, strokeExtentPx,
      trace: {
        type: "starplot-native-path",
        meta: { starplot_layer_id: layer.id, starplot_native_node: node.id },
      },
      pathElement: null,
    };
  }

  function nativePathBounds(leaf) {
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const path of leaf.spec.paths || []) for (const [x, y] of path.points) {
      minX = Math.min(minX, x); minY = Math.min(minY, y);
      maxX = Math.max(maxX, x); maxY = Math.max(maxY, y);
    }
    const bounds = [minX, minY, maxX, maxY];
    return bounds.every(Number.isFinite) ? bounds : null;
  }

  // Fixed glyph vertices are stored at their original source positions, but
  // their offsets from the shared world anchor are *screen pixels*, not data
  // distances after navigation. Index the anchor and expand conservatively
  // by the largest offset before asking the actual SVG fill/stroke APIs.
  function nativePathIndexGeometry(leaf) {
    const bounds = nativePathBounds(leaf);
    if (!bounds) return null;
    if (!leaf.fixedAnchor) return { bounds, fixedExtentPx: 0 };
    const [x, y] = leaf.fixedAnchor;
    const fixedExtentPx = Math.max(Math.abs(bounds[0] - x), Math.abs(bounds[2] - x),
      Math.abs(bounds[1] - y), Math.abs(bounds[3] - y));
    if (!Number.isFinite(fixedExtentPx)) _nativeFail(leaf.node, "fixed glyph extent", leaf.clip);
    return { bounds: [x, y, x, y], fixedExtentPx };
  }

  function nativeOpaqueFill(leaf, definitions) {
    if (leaf.plane !== "data" || (leaf.kind !== "polygon" && leaf.kind !== "rect")
        || leaf.layer.interactive || leaf.ancestorOpacity !== 1
        || (leaf.localOpacity !== null && leaf.localOpacity !== 1)
        || Number(leaf.effective["fill-opacity"] ?? 1) !== 1) return false;
    const fill = leaf.effective.fill;
    if (!fill || fill === "none") return false;
    const ref = NATIVE_PAINT_REF.exec(String(fill));
    try {
      if (!ref) return _nativePaint(fill)?.alpha === 1;
      const def = definitions[ref[1]];
      const stops = def?.geometry?.stops;
      return NATIVE_GRADIENT_KINDS.has(def?.kind) && Array.isArray(stops) && stops.length > 0
        && stops.every(stop => Number(stop[2] ?? 1) === 1 && _nativePaint(stop[1])?.alpha === 1);
    } catch { return false; }
  }

  // Packed balanced AABB BVH: one entry per path leaf and at most 2N-1 nodes.
  // It is a candidate selector only; exact DOM fill/stroke APIs decide hits.
  function nativePathIndex(entries) {
    if (!entries.length) return null;
    const ordered = entries.slice().sort((a, b) => a.paintOrder - b.paintOrder);
    const capacity = 2 * ordered.length - 1;
    const bounds = new Float64Array(capacity * 4);
    const left = new Int32Array(capacity).fill(-1);
    const right = new Int32Array(capacity).fill(-1);
    const entryAt = new Int32Array(capacity).fill(-1);
    const maxOrder = new Float64Array(capacity);
    const pixelExtent = new Float64Array(capacity);
    let next = 0;
    function build(start, end) {
      const id = next++;
      const offset = id * 4;
      if (end - start === 1) {
        const entryIndex = start, entry = ordered[entryIndex];
        bounds[offset] = entry.bounds[0]; bounds[offset + 1] = entry.bounds[1];
        bounds[offset + 2] = entry.bounds[2]; bounds[offset + 3] = entry.bounds[3];
        entryAt[id] = entryIndex;
        maxOrder[id] = entry.paintOrder;
        pixelExtent[id] = (entry.fixedExtentPx || 0) + entry.strokeExtentPx;
        return id;
      }
      const middle = start + ((end - start) >> 1);
      const l = build(start, middle), r = build(middle, end);
      left[id] = l; right[id] = r;
      bounds[offset] = Math.min(bounds[l * 4], bounds[r * 4]);
      bounds[offset + 1] = Math.min(bounds[l * 4 + 1], bounds[r * 4 + 1]);
      bounds[offset + 2] = Math.max(bounds[l * 4 + 2], bounds[r * 4 + 2]);
      bounds[offset + 3] = Math.max(bounds[l * 4 + 3], bounds[r * 4 + 3]);
      maxOrder[id] = Math.max(maxOrder[l], maxOrder[r]);
      pixelExtent[id] = Math.max(pixelExtent[l], pixelExtent[r]);
      return id;
    }
    build(0, ordered.length);
    let maxStrokeExtentPx = 0;
    for (const entry of ordered) {
      maxStrokeExtentPx = Math.max(maxStrokeExtentPx, entry.strokeExtentPx);
    }
    return { entries: ordered, bounds, left, right, entryAt, maxOrder, pixelExtent,
      maxStrokeExtentPx, nodeCount: next };
  }

  // Re-anchor url(#id) paints to this target's namespaced defs.
  function nativeLocalizePaint(value, namespace) {
    if (typeof value !== "string") return value;
    return value.replace(/url\(#([^)]*)\)/g, (_, id) => `url(#${namespace}-${id})`);
  }

  function nativeSceneLayout(manifest, plan) {
    const { bounds } = plan;
    // Plotly rounds the plot area to integer device px; emitting fractional
    // figure sizes silently stretches the axes box (91.5 -> 92 broke the axes
    // width by ~0.5px).  Round here and derive domains from the rounded size
    // so the axes box lands on exact figure pixels.
    const width = Math.round(plan.width), height = Math.round(plan.height);
    // The y axis domain positions the box from the *top* of the rounded graph
    // ((1 - domain[1]) * height).  Dividing raw figure-space bounds by the
    // rounded height therefore shifts the whole box by the rounding
    // remainder (2401.6706 -> 2402 moved every marker up ~0.33px, which
    // visibly dims subpixel starfields against the native SVG).  Express the
    // domain as top/bottom margin offsets of the rendered size so the axes
    // box lands on the exact fractional margins instead.
    const yTop = plan.height - bounds.y1, yBottom = plan.height - bounds.y0;
    // Written as (H_rendered - margin_offset)/H_rendered so the integer-size
    // case reduces to bounds/height exactly (no floating-point drift).
    const yDomain = [(height - yBottom) / height, (height - yTop) / height];
    const layout = {
      width, height,
      autosize: false,
      margin: { l: 0, r: 0, t: 0, b: 0, autoexpand: false },
      paper_bgcolor: plan.paperColor,
      plot_bgcolor: plan.axesColor,
      showlegend: false,
      dragmode: "pan",
      hovermode: "closest",
      xaxis: {
        domain: [bounds.x0 / width, bounds.x1 / width],
        range: [bounds.x0, bounds.x1],
        visible: false, autorange: false, fixedrange: false,
      },
      // Layer coordinates are figure-space pixels with y growing upward (the
      // compiler applies one root flip), so an ascending range maps y0 to the
      // axes bottom: l2p() then gives the axes-local px offset from its top.
      yaxis: {
        domain: yDomain,
        range: [bounds.y0, bounds.y1],
        visible: false, autorange: false, fixedrange: false,
      },
    };
    return layout;
  }

  // Map a figure-space clip polygon to subplot pixels.  The clip is
  // data-bound: under pan it can extend past the axes box, and every clipped
  // leaf/marker uses it (not the axes rect) for both paint and pick masks.
  function nativeClipGeometry(points, xaxis, yaxis) {
    const px = points.map(([x, y]) => [xaxis.l2p(x), yaxis.l2p(y)]);
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const [vx, vy] of px) {
      x0 = Math.min(x0, vx); x1 = Math.max(x1, vx);
      y0 = Math.min(y0, vy); y1 = Math.max(y1, vy);
    }
    return { points: px, bbox: { x: x0, y: y0, width: x1 - x0, height: y1 - y0 } };
  }

  // Nonzero winding point-in-polygon (clipPath default fill rule).
  function _nativePointInPolygon(x, y, points) {
    let winding = 0;
    for (let i = 0; i + 1 < points.length; i += 1) {
      const [ax, ay] = points[i], [bx, by] = points[i + 1];
      if (ay <= y) {
        if (by > y && (bx - ax) * (y - ay) - (x - ax) * (by - ay) > 0) winding += 1;
      } else if (by <= y && (bx - ax) * (y - ay) - (x - ax) * (by - ay) < 0) {
        winding -= 1;
      }
    }
    return winding !== 0;
  }

  function _nativeSegDist(px, py, ax, ay, bx, by) {
    const dx = bx - ax, dy = by - ay;
    const length2 = dx * dx + dy * dy;
    const t = length2 ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / length2)) : 0;
    return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
  }

  function _nativeDistToPolygon(px, py, points) {
    let dist = Infinity;
    for (let i = 0; i + 1 < points.length; i += 1) {
      dist = Math.min(dist,
        _nativeSegDist(px, py, points[i][0], points[i][1], points[i + 1][0], points[i + 1][1]));
    }
    return dist;
  }

  function _nativeSegmentsCross(ax, ay, bx, by, cx, cy, dx, dy) {
    const side = (px, py, qx, qy, rx, ry) => (qx - px) * (ry - py) - (qy - py) * (rx - px);
    const d1 = side(cx, cy, dx, dy, ax, ay);
    const d2 = side(cx, cy, dx, dy, bx, by);
    const d3 = side(ax, ay, bx, by, cx, cy);
    const d4 = side(ax, ay, bx, by, dx, dy);
    return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0))
      && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
  }

  // Does the axis-aligned square glyph centered at (x,y) intersect the clip?
  function _nativeSquareVisible(x, y, radius, points) {
    const corners = [
      [x - radius, y - radius], [x + radius, y - radius],
      [x + radius, y + radius], [x - radius, y + radius],
    ];
    if (corners.some((corner) => _nativePointInPolygon(corner[0], corner[1], points))) {
      return true;
    }
    if (points.some((pt) => pt[0] >= x - radius && pt[0] <= x + radius
      && pt[1] >= y - radius && pt[1] <= y + radius)) {
      return true;
    }
    for (let i = 0; i + 1 < points.length; i += 1) {
      const [ax, ay] = points[i], [bx, by] = points[i + 1];
      for (let edge = 0; edge < 4; edge += 1) {
        const [cx, cy] = corners[edge], [dx, dy] = corners[(edge + 1) % 4];
        if (_nativeSegmentsCross(ax, ay, bx, by, cx, cy, dx, dy)) return true;
      }
    }
    return false;
  }

  function nativePointHidden(x, y, radius, clip, symbol = "circle") {
    const bbox = clip.bbox;
    if (x + radius < bbox.x || x - radius > bbox.x + bbox.width
        || y + radius < bbox.y || y - radius > bbox.y + bbox.height) {
      return true;
    }
    if (symbol === "square") return !_nativeSquareVisible(x, y, radius, clip.points);
    // A circle's bounding box may reach both sides of an edge while the disk
    // itself paints no pixels inside the native clip polygon.
    return !_nativePointInPolygon(x, y, clip.points)
      && _nativeDistToPolygon(x, y, clip.points) > radius;
  }

  // ---- Bounded spatial pick for layers past the per-row hover cap --------
  // A uniform data-space grid resolves the nearest painted row straight from
  // the shared typed columns instead of per-row JS pick payloads, then
  // replays the standard plotly_hover/plotly_unhover/plotly_click surface so
  // consumers (and the clip veto above) cannot tell the difference.  Memory
  // stays O(rows) in typed arrays. Completed indexes visit matching cells;
  // while an index warms cooperatively, an exact O(rows) scan answers picks.
  // Pan/zoom need no rebuild: the index lives in data space and the hit test
  // converts through the live axis transforms.
  const GRID_PICK_TOLERANCE_PX = 1;
  function nativePickRadius(size, lineWidth, squareCapCircle = false) {
    const radius = (size + lineWidth) / 2;
    if (!squareCapCircle) return radius;
    // A square-capped dash on a circle can extend half a stroke-width along
    // the tangent as well as half-width beyond the circular outline. The
    // farthest cap corner is therefore outside the ordinary stroked radius.
    const cap = lineWidth / 2;
    return Math.hypot(radius, cap);
  }
  const GRID_PICK_CELL_TARGET = 4;
  const GRID_PICK_BUILD_ROWS = 8192;
  const gridPickBuilders = new WeakMap();

  function _gridPickShape(n, x0, y0, x1, y1) {
    if (!Number.isFinite(x0)) { x0 = 0; y0 = 0; x1 = 1; y1 = 1; }
    const spanX = Math.max(x1 - x0, 1e-300), spanY = Math.max(y1 - y0, 1e-300);
    const side = Math.max(8, Math.min(512, Math.ceil(Math.sqrt(n / GRID_PICK_CELL_TARGET))));
    const cols = Math.max(1, Math.round(side * spanX / Math.max(spanX, spanY)));
    const rows = Math.max(1, Math.round(side * spanY / Math.max(spanX, spanY)));
    return { x0, y0, cellW: spanX / cols, cellH: spanY / rows, cols, rows };
  }

  function _gridPickIndex(xs, ys) {
    const n = xs.length;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < n; i += 1) {
      const xv = xs[i], yv = ys[i];
      if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
      if (xv < x0) x0 = xv; if (xv > x1) x1 = xv;
      if (yv < y0) y0 = yv; if (yv > y1) y1 = yv;
    }
    const shape = _gridPickShape(n, x0, y0, x1, y1);
    x0 = shape.x0; y0 = shape.y0;
    const { cellW, cellH, cols, rows } = shape;
    const colsM1 = cols - 1, rowsM1 = rows - 1;
    const start = new Uint32Array(cols * rows + 1);
    // Hot path: inline cell math and index arithmetic.  The loop runs once
    // per interactive layer past the per-row hover cap, so per-element call
    // overhead is what dominates at million-row scale.
    for (let i = 0; i < n; i += 1) {
      const xv = xs[i], yv = ys[i];
      if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
      let c = ((yv - y0) / cellH | 0);
      if (c > rowsM1) c = rowsM1;
      let r = ((xv - x0) / cellW | 0);
      if (r > colsM1) r = colsM1;
      start[c * cols + r + 1] += 1;
    }
    for (let i = 1; i < start.length; i += 1) start[i] += start[i - 1];
    const items = new Uint32Array(n);
    const cursor = start.slice();
    for (let i = 0; i < n; i += 1) {
      const xv = xs[i], yv = ys[i];
      if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
      let c = ((yv - y0) / cellH | 0);
      if (c > rowsM1) c = rowsM1;
      let r = ((xv - x0) / cellW | 0);
      if (r > colsM1) r = colsM1;
      items[cursor[c * cols + r]++] = i;
    }
    return { ...shape, start, items };
  }

  function _gridPickRegion(grid, cx, cy, rx, ry) {
    const c0 = Math.max(0, Math.floor((cx - rx - grid.x0) / grid.cellW));
    const c1 = Math.min(grid.cols - 1, Math.floor((cx + rx - grid.x0) / grid.cellW));
    const r0 = Math.max(0, Math.floor((cy - ry - grid.y0) / grid.cellH));
    const r1 = Math.min(grid.rows - 1, Math.floor((cy + ry - grid.y0) / grid.cellH));
    return { c0, c1, r0, r1 };
  }

  function _gridPickCandidates(grid, cx, cy, rx, ry, visit) {
    const { c0, c1, r0, r1 } = _gridPickRegion(grid, cx, cy, rx, ry);
    for (let row = r0; row <= r1; row += 1) {
      const base = row * grid.cols;
      for (let col = c0; col <= c1; col += 1) {
        const bucket = base + col;
        for (let k = grid.start[bucket]; k < grid.start[bucket + 1]; k += 1) {
          visit(grid.items[k]);
        }
      }
    }
  }

  function _gridPickBuilder(entry) {
    let builder = gridPickBuilders.get(entry);
    if (!builder) {
      builder = {
        phase: "bounds", offset: 0, x0: Infinity, y0: Infinity,
        x1: -Infinity, y1: -Infinity, maxRadiusPx: entry.maxRadiusPx,
        grid: null, cursor: null,
      };
      gridPickBuilders.set(entry, builder);
    }
    return builder;
  }

  function _gridPickBounds(entry, builder, end) {
    const n = entry.x.length, limit = Math.max(n, entry.size.length);
    end = Math.min(end, limit);
    for (let i = builder.offset; i < end; i += 1) {
      if (i < n) {
        const xv = entry.x[i], yv = entry.y[i];
        if (Number.isFinite(xv) && Number.isFinite(yv)) {
          if (xv < builder.x0) builder.x0 = xv; if (xv > builder.x1) builder.x1 = xv;
          if (yv < builder.y0) builder.y0 = yv; if (yv > builder.y1) builder.y1 = yv;
        }
      }
      if (i < entry.size.length) {
        builder.maxRadiusPx = Math.max(builder.maxRadiusPx,
          nativePickRadius(entry.size[i], entry.lineWidth, entry.squareCapPick)
            + GRID_PICK_TOLERANCE_PX);
      }
    }
    builder.offset = end;
    if (end === limit) {
      builder.grid = _gridPickShape(n, builder.x0, builder.y0, builder.x1, builder.y1);
      builder.phase = "counts";
      builder.offset = 0;
    }
  }

  // Scratch stays private until all phases finish. In particular, prefix and
  // its cursor copy have the same per-task bound as the coordinate scans.
  function _gridPickBuildStep(entry, builder) {
    if (builder.phase === "bounds") {
      _gridPickBounds(entry, builder, builder.offset + GRID_PICK_BUILD_ROWS);
      return;
    }
    const grid = builder.grid;
    const { x0, y0, cellW, cellH, cols, rows } = grid;
    if (builder.phase === "prefix") {
      const end = Math.min(grid.start.length, builder.offset + GRID_PICK_BUILD_ROWS);
      for (let i = builder.offset; i < end; i += 1) {
        grid.start[i] += grid.start[i - 1];
        builder.cursor[i] = grid.start[i];
      }
      builder.offset = end;
      if (end === grid.start.length) {
        grid.items = new Uint32Array(entry.x.length);
        builder.phase = "fill";
        builder.offset = 0;
      }
      return;
    }
    if (builder.phase === "counts" && !grid.start) {
      grid.start = new Uint32Array(cols * rows + 1);
    }
    const counting = builder.phase === "counts";
    const end = Math.min(entry.x.length, builder.offset + GRID_PICK_BUILD_ROWS);
    for (let i = builder.offset; i < end; i += 1) {
      const xv = entry.x[i], yv = entry.y[i];
      if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
      let c = ((yv - y0) / cellH | 0);
      if (c > rows - 1) c = rows - 1;
      let r = ((xv - x0) / cellW | 0);
      if (r > cols - 1) r = cols - 1;
      const bucket = c * cols + r;
      if (counting) grid.start[bucket + 1] += 1;
      else grid.items[builder.cursor[bucket]++] = i;
    }
    builder.offset = end;
    if (end === entry.x.length) {
      if (counting) {
        builder.cursor = new Uint32Array(grid.start.length);
        builder.phase = "prefix";
        builder.offset = 1;
      } else {
        builder.phase = "done";
      }
    }
  }

  // pointerPx/pointerPy are subplot-local pixels (client coords minus target
  // origin minus axis offsets).  clipPoints is the clip silhouette in the
  // same px space, or null when the render is unclipped.  Layers are checked
  // topmost-first; returns {entry, index} or null.
  function _gridPickMarkerHit(entries, xaxis, yaxis, clipPoints, pointerPx, pointerPy, axisScales) {
    if (clipPoints && !_nativePointInPolygon(pointerPx, pointerPy, clipPoints)) return null;
    const dataX = xaxis.p2c(pointerPx), dataY = yaxis.p2c(pointerPy);
    if (!Number.isFinite(dataX) || !Number.isFinite(dataY)) return null;
    const pxX = axisScales ? axisScales[0] : Math.abs(xaxis.l2p(1) - xaxis.l2p(0)) || 1e-300;
    const pxY = axisScales ? axisScales[1] : Math.abs(yaxis.l2p(1) - yaxis.l2p(0)) || 1e-300;
    for (let e = entries.length - 1; e >= 0; e -= 1) {
      const entry = entries[e];
      if (entry.kind === "path") continue;
      const builder = entry.grid ? null : _gridPickBuilder(entry);
      // Bounds are required for the original virtual-bucket tie order. A
      // first input may finish this one scan, but never counts/prefix/fill.
      if (builder && builder.phase === "bounds") {
        _gridPickBounds(entry, builder, Math.max(entry.x.length, entry.size.length));
      }
      const grid = entry.grid || builder.grid;
      const radiusPx = builder ? builder.maxRadiusPx : entry.maxRadiusPx;
      const rx = radiusPx / pxX, ry = radiusPx / pxY;
      let best = -1, bestDist = Infinity, bestBucket = Infinity;
      const consider = (i, bucket) => {
        if (entries.pathIndex && entry.paintVisible && !entry.paintVisible[i]) return;
        const gx = xaxis.l2p(entry.x[i]) - pointerPx;
        const gy = yaxis.l2p(entry.y[i]) - pointerPy;
        // Same (size + stroke)/2 bound the clip veto applies to real picks,
        // so a grid hit can never be one the veto would strip.
        const radius = nativePickRadius(
          entry.size[i], entry.lineWidth, entry.squareCapPick,
        ) + GRID_PICK_TOLERANCE_PX;
        const hit = entry.symbol === "square"
          ? Math.abs(gx) <= radius && Math.abs(gy) <= radius
          : gx * gx + gy * gy <= radius * radius;
        const dist = gx * gx + gy * gy;
        if (hit && (dist < bestDist || (builder && best >= 0 && dist === bestDist
            && (bucket < bestBucket || (bucket === bestBucket && i < best))))) {
          bestDist = dist; bestBucket = bucket; best = i;
        }
      };
      if (!builder) {
        _gridPickCandidates(grid, dataX, dataY, rx, ry, consider);
      } else {
        const { c0, c1, r0, r1 } = _gridPickRegion(grid, dataX, dataY, rx, ry);
        if (!(c0 <= c1 && r0 <= r1)) continue;
        const colsM1 = grid.cols - 1, rowsM1 = grid.rows - 1;
        for (let i = 0; i < entry.x.length; i += 1) {
          const xv = entry.x[i], yv = entry.y[i];
          if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
          let c = ((yv - grid.y0) / grid.cellH | 0);
          if (c > rowsM1) c = rowsM1;
          let r = ((xv - grid.x0) / grid.cellW | 0);
          if (r > colsM1) r = colsM1;
          if (r >= c0 && r <= c1 && c >= r0 && c <= r1) {
            consider(i, c * grid.cols + r);
          }
        }
      }
      if (best >= 0) return { entry, index: best };
    }
    return null;
  }

  function _nativeGradientPaintVisible(path, paint) {
    const match = /^url\(["']?#([^"')]+)["']?\)$/.exec(String(paint).trim());
    if (!match) return null;
    const doc = path.ownerDocument;
    const view = doc && doc.defaultView;
    let gradient = doc && doc.getElementById ? doc.getElementById(match[1]) : null;
    const seen = new Set();
    while (gradient) {
      if (seen.has(gradient)) return null;
      seen.add(gradient);
      const stops = gradient.querySelectorAll ? [...gradient.querySelectorAll("stop")] : [];
      if (stops.length) {
        for (const stop of stops) {
          const style = view && view.getComputedStyle ? view.getComputedStyle(stop) : null;
          if (!style) return null;
          const alpha = Number(style.stopOpacity === "" ? 1 : style.stopOpacity);
          if (!Number.isFinite(alpha)) return null;
          try {
            const color = _nativePaint(style.stopColor);
            if (color && color.alpha * alpha > 0) return true;
          } catch { return null; }
        }
        return false;
      }
      const href = gradient.getAttribute && (gradient.getAttribute("href")
        || gradient.getAttribute("xlink:href"));
      const hrefId = href && /^#(.+)$/.exec(href);
      gradient = hrefId && doc.getElementById ? doc.getElementById(hrefId[1]) : null;
    }
    return null;
  }

  function _nativePathPaintVisible(path, channel) {
    const view = path.ownerDocument && path.ownerDocument.defaultView;
    const style = view && view.getComputedStyle ? view.getComputedStyle(path) : null;
    if (!style) return null;
    if (style.visibility === "hidden" || style.display === "none") return false;
    let alpha = 1;
    for (let element = path; element && element.nodeType === 1; element = element.parentElement) {
      const current = view.getComputedStyle(element);
      if (current.visibility === "hidden" || current.display === "none") return false;
      const opacity = Number(current.opacity);
      if (!Number.isFinite(opacity) || opacity <= 0) return false;
      if (element === path) {
        const paint = current[channel];
        if (!paint || paint === "none") return false;
        const paintOpacity = Number(current[`${channel}Opacity`]);
        if (!Number.isFinite(paintOpacity) || paintOpacity <= 0) return false;
        try {
          const parsed = _nativePaint(paint);
          if (parsed && parsed.alpha <= 0) return false;
          if (!parsed) return false;
        } catch {
          // A gradient with only transparent stops paints no hit target.
          const gradientVisible = _nativeGradientPaintVisible(path, paint);
          if (gradientVisible === false) return false;
          if (gradientVisible === null && !paint.startsWith("url(")) return false;
        }
        alpha *= paintOpacity;
      }
      alpha *= Number(current.opacity);
    }
    return alpha > 0;
  }

  function _nativeSvgPathHit(entry, clientX, clientY) {
    const path = entry.pathElement || entry.leaf.pathElement;
    const fillVisible = path && _nativePathPaintVisible(path, "fill");
    const strokeVisible = !entry.occludes && path && _nativePathPaintVisible(path, "stroke");
    if (fillVisible === false && strokeVisible === false) return false;
    if (fillVisible === null || strokeVisible === null || !path || !path.isConnected
        || clientX === undefined || clientY === undefined) return null;
    const ctm = path.getScreenCTM && path.getScreenCTM();
    if (!ctm || !ctm.inverse) return null;
    let local;
    try {
      const inverse = ctm.inverse();
      const Point = path.ownerDocument.defaultView.DOMPoint;
      if (Point) local = new Point(clientX, clientY).matrixTransform(inverse);
      else {
        const point = path.ownerSVGElement.createSVGPoint();
        point.x = clientX; point.y = clientY;
        local = point.matrixTransform(inverse);
      }
    } catch {
      return null;
    }
    if (!Number.isFinite(local.x) || !Number.isFinite(local.y)) return false;
    if (fillVisible) {
      if (typeof path.isPointInFill !== "function") return null;
      if (path.isPointInFill(local)) return true;
    }
    if (strokeVisible) {
      if (typeof path.isPointInStroke !== "function") return null;
      if (path.isPointInStroke(local)) return true;
    }
    return false;
  }

  function _nativePathIndexHit(index, x, y, scaleX, scaleY, clientX, clientY) {
    if (!index) return null;
    // The BVH is only a conservative selector. Without browser coordinates we
    // cannot ask the rendered path whether it was actually painted here, so
    // do not let a marker candidate silently stand in for an unresolved path.
    if (clientX === undefined || clientY === undefined) return { unresolved: true };
    const heap = [0];
    const push = (value) => {
      let at = heap.length;
      heap.push(value);
      while (at > 0) {
        const parent = (at - 1) >> 1;
        if (index.maxOrder[heap[parent]] >= index.maxOrder[value]) break;
        heap[at] = heap[parent]; at = parent;
      }
      heap[at] = value;
    };
    const pop = () => {
      const first = heap[0], last = heap.pop();
      if (heap.length) {
        let at = 0;
        while (true) {
          const l = at * 2 + 1, r = l + 1;
          if (l >= heap.length) break;
          const child = r < heap.length && index.maxOrder[heap[r]] > index.maxOrder[heap[l]] ? r : l;
          if (index.maxOrder[last] >= index.maxOrder[heap[child]]) break;
          heap[at] = heap[child]; at = child;
        }
        heap[at] = last;
      }
      return first;
    };
    while (heap.length) {
      const node = pop(), offset = node * 4;
      const expandX = index.pixelExtent[node] / scaleX;
      const expandY = index.pixelExtent[node] / scaleY;
      if (x < index.bounds[offset] - expandX || x > index.bounds[offset + 2] + expandX
          || y < index.bounds[offset + 1] - expandY || y > index.bounds[offset + 3] + expandY) continue;
      const entryIndex = index.entryAt[node];
      if (entryIndex >= 0) {
        const entry = index.entries[entryIndex];
        const exact = _nativeSvgPathHit(entry, clientX, clientY);
        if (exact === null) return { unresolved: true, entry };
        if (exact) {
          return { entry, index: 0, path: true, x, y };
        }
      } else {
        push(index.left[node]); push(index.right[node]);
      }
    }
    return null;
  }

  function _gridPickHit(entries, xaxis, yaxis, clipPoints, pointerPx, pointerPy, clientX, clientY, axisScales) {
    if (axisScales && (axisScales.length !== 2
        || !axisScales.every(scale => Number.isFinite(scale) && scale > 0))) {
      throw new Error("native affine axis scales must be finite and positive");
    }
    const marker = _gridPickMarkerHit(entries, xaxis, yaxis, clipPoints, pointerPx, pointerPy, axisScales);
    const index = entries.pathIndex;
    if (!index) return marker;
    if (clipPoints && !_nativePointInPolygon(pointerPx, pointerPy, clipPoints)) return null;
    const dataX = xaxis.p2c(pointerPx), dataY = yaxis.p2c(pointerPy);
    if (!Number.isFinite(dataX) || !Number.isFinite(dataY)) return null;
    const path = _nativePathIndexHit(index, dataX, dataY,
      axisScales ? axisScales[0] : Math.abs(xaxis.l2p(1) - xaxis.l2p(0)) || 1e-300,
      axisScales ? axisScales[1] : Math.abs(yaxis.l2p(1) - yaxis.l2p(0)) || 1e-300,
      clientX, clientY);
    if (path && path.unresolved) return null;
    if (!path) return marker;
    if (!marker || (marker.entry.paintOrder ?? -Infinity) < path.entry.paintOrder) {
      return path.entry.occludes ? null : path;
    }
    return marker;
  }

  function _gridPickRow(entry, index) {
    return entry.rows === null ? index : entry.rows[index];
  }

  // Fabricate the same point shape Plotly's hover machinery produces for a
  // real marker pick: downstream consumers read data/fullData/meta,
  // customdata aligned with layer.hover_fields, and text identical to the
  // native hover template lines.
  function _gridPickPoint(entry, index, curveNumber, xaxis, yaxis, target) {
    const row = entry.kind === "path" ? entry.row : _gridPickRow(entry, index);
    const customdata = entry.names.map((name, field) =>
      (entry.fieldColumns[field] ? entry.fieldColumns[field][row] : null));
    const text = entry.names.map((name, field) =>
      `${escapePlotlyText(name)}: ${metadataTooltip(customdata[field])}`).join("<br>");
    let data = entry.trace, fullData = entry.trace;
    if (entry.kind !== "path" && target && target._fullData) {
      data = target.data && target.data[curveNumber];
      fullData = target._fullData[curveNumber];
      if (!data || !fullData) return null;
    }
    return {
      curveNumber, pointIndex: entry.kind === "path" ? -1 : index,
      pointNumber: entry.kind === "path" ? -1 : index,
      x: entry.kind === "path" ? entry.pickX : entry.x[index],
      y: entry.kind === "path" ? entry.pickY : entry.y[index],
      data, fullData, xaxis, yaxis,
      customdata, text,
    };
  }

  // INVENTORY: in addition to the private-Plotly surface listed in
  // _installNativeDecorations, the grid pick path relies on
  //   xaxis.p2c / yaxis.p2c   subplot px -> data coordinate inverses
  //   target.emit             replays standard plotly_* events, identical to
  //                           what real picks deliver to consumers
  function _installGridPick(target, entries, geometryFn) {
    if (!target || typeof target.addEventListener !== "function") return;
    const state = target._starplotGridPick || (target._starplotGridPick = {});
    for (const entry of state.entries || []) gridPickBuilders.delete(entry);
    if (state.tooltip) state.tooltip.style.display = "none";
    state.entries = entries;
    state.geometryFn = geometryFn;
    // Installed handlers survive react, but readiness and pending idle work
    // belong only to the current render's entries.
    const generation = state.generation = {};
    // A consumer may synchronously replace the scene while handling Plotly's
    // mousedown click. Preserve only that gesture's dedupe token until its
    // later DOM click; never carry its point or identity into the new render.
    if (state.physicalClick) state.retiredPhysicalClick = state.physicalClick;
    state.warmedAt = null;
    state.emitted = null;
    state.nativeHover = false;
    state.clickSeen = null;
    state.physicalClick = null;
    state.physicalPointer = null;
    // Start after the render's paint window as before. Subsequent bounded
    // slices yield ordinary tasks to input without adding per-slice frame
    // waits or delaying warming to wait for any particular gesture.
    const scheduleWarm = (callback) => {
      if (typeof global.requestIdleCallback === "function") {
        global.requestIdleCallback(callback, { timeout: 2000 });
        return;
      }
      const frame = typeof global.requestAnimationFrame === "function"
        ? global.requestAnimationFrame.bind(global)
        : (cb) => cb();
      const defer = typeof setTimeout === "function" ? setTimeout : (cb) => cb();
      frame(() => frame(() => defer(callback)));
    };
    const continueWarm = (callback) => {
      const defer = typeof setTimeout === "function" ? setTimeout : (cb) => cb();
      defer(callback);
    };
    let pendingWarm = entries.length;
    for (const entry of entries) {
      // Path leaves already have their bounded packed index; unlike marker
      // candidates they have no point-sized grid or size vector to warm.
      if (entry.kind === "path") {
        pendingWarm -= 1;
        if (pendingWarm === 0) {
          state.warmedAt = globalThis.performance ? performance.now() : Date.now();
        }
        continue;
      }
      let running = false, repeat = false;
      const warm = () => {
        // Immediate scheduling shims must not recurse once per slice. Real
        // browser timers enqueue another task, so only one slice runs here.
        if (running) { repeat = true; return; }
        running = true;
        try {
          do {
            repeat = false;
            if (state.generation !== generation) return;
            if (!entry.grid) {
              const builder = _gridPickBuilder(entry);
              _gridPickBuildStep(entry, builder);
              if (state.generation !== generation) return;
              if (builder.phase !== "done") {
                continueWarm(warm);
                continue;
              }
              entry.maxRadiusPx = builder.maxRadiusPx;
              entry.grid = builder.grid;
              gridPickBuilders.delete(entry);
            }
            pendingWarm -= 1;
            // Index-ready time is truthful completion of every current
            // index; the exact pending-input fallback does not mark it ready.
            if (pendingWarm === 0) {
              state.warmedAt = globalThis.performance ? performance.now() : Date.now();
            }
          } while (repeat);
        } finally {
          running = false;
        }
      };
      scheduleWarm(warm);
    }
    const doc = target.ownerDocument;
    let tooltip = state.tooltip;

    function pointerFor(source) {
      const geometry = state.geometryFn();
      if (!geometry || !geometry.xaxis || !geometry.yaxis) return null;
      if (source.clientX === undefined || source.clientY === undefined) return null;
      const rect = target.getBoundingClientRect();
      return {
        geometry,
        px: source.clientX - rect.left - geometry.xaxis._offset,
        py: source.clientY - rect.top - geometry.yaxis._offset,
      };
    }
    function hide(source) {
      if (state.emitted !== null && typeof target.emit === "function") {
        target.emit("plotly_unhover", { event: source, _starplotGrid: true });
      }
      state.emitted = null;
      tooltip.style.display = "none";
    }
    function entryCurve(entry) {
      if (entry.kind === "path") return -1;
      if (!Array.isArray(target.data)) return entry.curveNumber ?? -1;
      const currentIndex = target.data.indexOf(entry.trace);
      if (currentIndex < 0 && !target._fullData) return entry.curveNumber ?? 0;
      entry.curveNumber = currentIndex;
      return currentIndex;
    }
    function entryNames(hit) {
      const row = _gridPickRow(hit.entry, hit.index);
      return hit.entry.names.map((name, field) =>
        `${name}: ${hit.entry.fieldColumns[field] ? hit.entry.fieldColumns[field][row] : ""}`);
    }
    function pointFor(hit) {
      const curveNumber = entryCurve(hit.entry);
      if (curveNumber < 0 && hit.entry.kind !== "path") return null;
      if (hit.entry.kind === "path") {
        hit.entry.pickX = hit.pointer.geometry.xaxis.p2c(hit.pointer.px);
        hit.entry.pickY = hit.pointer.geometry.yaxis.p2c(hit.pointer.py);
      }
      return _gridPickPoint(hit.entry, hit.index, curveNumber,
        hit.pointer.geometry.xaxis, hit.pointer.geometry.yaxis, target);
    }
    function hitFor(source) {
      const pointer = pointerFor(source);
      if (!pointer) return null;
      const hit = _gridPickHit(state.entries, pointer.geometry.xaxis,
        pointer.geometry.yaxis, pointer.geometry.clipPoints,
        pointer.px, pointer.py, source.clientX, source.clientY, pointer.geometry.axisScales);
      return hit ? { ...hit, pointer } : null;
    }
    function normalizeBeforeDispatch(name, args) {
      if (!state.entries.pathIndex || (name !== "plotly_click" && name !== "plotly_hover")) return true;
      const event = args[0];
      if (!event || event._starplotGrid || event._starplotPathNormalized) return true;
      const originGeneration = state.generation;
      const suppressIdentity = () => {
        // In conditional mode a native Plotly pick is only a candidate. If
        // exact current paint/clip arbitration cannot prove a winner, never
        // leak its potentially stale or transparent marker identity.
        event.points = [];
        event.xvals = [];
        event.yvals = [];
        event._starplotPathNormalized = true;
        event._starplotOriginGeneration = originGeneration;
      };
      if (!event.event) { suppressIdentity(); return false; }
      const physical = state.physicalClick || state.retiredPhysicalClick;
      if (name === "plotly_click" && physical && event.event.type === "mousedown"
          && (event.event.button === undefined || event.event.button === 0)) {
        // Set the physical-gesture token before any earlier consumer can
        // synchronously replace the scene from inside this emit.
        physical.plotlyEmitted = true;
      }
      const hit = hitFor(event.event);
      if (!hit) { suppressIdentity(); return false; }
      const point = pointFor(hit);
      if (!point) { suppressIdentity(); return false; }
      event.points = [point];
      event._starplotPathNormalized = true;
      event._starplotOriginGeneration = originGeneration;
      return true;
    }
    if (entries.pathIndex && typeof target.emit === "function") {
      state.pathDispatch = normalizeBeforeDispatch;
      if (!state.emitWrapper || target.emit !== state.emitWrapper) {
        state.emitOriginal = target.emit;
        state.emitWrapper = function (...args) {
          const original = state.emitOriginal;
          if (state.pathDispatch && !state.pathDispatch(args[0], args.slice(1))) return undefined;
          return original.apply(this, args);
        };
        target.emit = state.emitWrapper;
      }
    } else if (state.emitWrapper) {
      if (target.emit === state.emitWrapper) target.emit = state.emitOriginal;
      state.emitOriginal = null;
      state.emitWrapper = null;
      state.pathDispatch = null;
    }
    function onMove(source) {
      const generation = state.generation;
      if (!state.entries.length) return;
      // A live Plotly pick wins over a grid hit at the same spot.
      if (state.nativeHover) { hide(source); return; }
      const hit = hitFor(source);
      if (!hit) { hide(source); return; }
      const key = `${hit.entry.layerId}:${hit.index}`;
      if (state.emitted !== key && typeof target.emit === "function") {
        const point = pointFor(hit);
        if (!point) { hide(source); return; }
        state.emitted = key;
        target.emit("plotly_hover", {
          event: source, points: [point],
          xvals: [point.x], yvals: [point.y], _starplotGrid: true,
        });
      }
      // Consumers may synchronously render a different scene while handling
      // the event. The retired handler must not overwrite its new tooltip.
      if (state.generation !== generation) return;
      tooltip.textContent = entryNames(hit).join("\n");
      const rect = target.getBoundingClientRect();
      tooltip.style.left = `${source.clientX - rect.left + 12}px`;
      tooltip.style.top = `${source.clientY - rect.top + 12}px`;
      tooltip.style.display = "block";
    }
    function onClick(source) {
      const dispatchGeneration = state.generation;
      // Plotly emits from its mousedown path; bind that emit to the physical
      // mouse gesture and retire the token when its later DOM click arrives.
      const gesture = state.physicalClick;
      const retiredGesture = state.retiredPhysicalClick;
      const nativeMouseClick = source.button === 0 && source.detail > 0;
      if (nativeMouseClick && (
        gesture && gesture.plotlyEmitted && gesture.generation === state.generation
        || retiredGesture && retiredGesture.plotlyEmitted
      )) {
        state.physicalClick = null;
        state.retiredPhysicalClick = null;
        state.clickSeen = null;
        return;
      }
      if (nativeMouseClick && (
        gesture && gesture.generation !== state.generation
        || retiredGesture && retiredGesture.generation !== state.generation
      )) {
        // Axes pan/zoom/reset preserves this scene generation; React replaces
        // it. A delayed DOM fallback from the retired scene must never resolve
        // an identity against newly rendered geometry.
        state.physicalClick = null;
        state.retiredPhysicalClick = null;
        state.clickSeen = null;
        return;
      }
      // Keep the documented programmatic replay case explicit: callers that
      // replay one event object through both surfaces still get one click.
      if (state.clickSeen === source) { state.clickSeen = null; return; }
      const pickSource = state.entries.captureClick ? gesture && gesture.source : source;
      if (!pickSource) return;
      const hit = hitFor(pickSource);
      if (hit && typeof target.emit === "function") {
        const point = pointFor(hit);
        if (point) {
          const payload = { points: [point], event: pickSource, _starplotGrid: true };
          if (hit.entry.kind === "path") {
            payload._starplotPathNormalized = true;
            payload._starplotOriginGeneration = dispatchGeneration;
          }
          const gesture = state.physicalClick;
          if (gesture && gesture.generation === dispatchGeneration) gesture.plotlyEmitted = true;
          target.emit("plotly_click", payload);
        }
      }
      if (state.generation !== dispatchGeneration) return;
      state.physicalClick = null;
      state.clickSeen = null;
      state.retiredPhysicalClick = null;
    }
    const clickCapture = Boolean(entries.pathIndex || entries.captureClick);
    if (state.installed) {
      if (state.clickCapture === clickCapture) return;
      // Plotly's drag overlay may stop the DOM click before it bubbles to the
      // graph div. In path mode, capture is safe: the Plotly trace's click
      // came from the earlier mousedown, and its gesture token is already set.
      if (state.clickHandler) {
        target.removeEventListener("click", state.clickHandler, state.clickCapture);
      }
      target.addEventListener("click", onClick, clickCapture);
      state.clickHandler = onClick;
      state.clickCapture = clickCapture;
      return;
    }
    state.installed = true;
    const newTooltip = doc.createElement("div");
    newTooltip.className = "starplot-grid-pick";
    newTooltip.style.cssText = "position:absolute;display:none;pointer-events:none;z-index:20;"
      + "background:#fff;color:#2a3f5f;border:1px solid rgba(0,0,0,.16);border-radius:2px;"
      + "padding:2px 7px;font:12px/1.4 Inter,Arial,sans-serif;white-space:pre;"
      + "box-shadow:0 1px 4px rgba(0,0,0,.3)";
    target.appendChild(newTooltip);
    state.tooltip = newTooltip;
    tooltip = newTooltip;
    function onMouseDown(source) {
      if (source.button !== undefined && source.button !== 0) return;
      if (state.entries.captureClick && source.isTrusted !== true) return;
      state.retiredPhysicalClick = null;
      state.clickSeen = null;
      // Plotly replays its completed click with integer MouseEvent positions.
      // Keep the original trusted fractional pointer for unified clip edges,
      // never a synthesized replacement event or inferred expected identity.
      state.physicalClick = { generation: state.generation, plotlyEmitted: false,
        source: state.physicalPointer || source };
      state.physicalPointer = null;
    }
    // Capture phase for pointermove: Plotly's drag layer may stop propagation
    // on its own handlers before the event bubbles up to this element, so
    // capture sees the pointer on the way down regardless. Click stays on the
    // bubble path to consume the completed physical gesture after Plotly's
    // mousedown-source click emit has had a chance to mark its token.
    target.addEventListener("pointermove", onMove, true);
    target.addEventListener("pointerdown", source => {
      state.physicalPointer = state.entries.captureClick && source.isTrusted === true
        && source.button === 0 ? source : null;
    }, true);
    target.addEventListener("pointerleave", hide);
    target.addEventListener("mousedown", onMouseDown, true);
    target.addEventListener("click", onClick, clickCapture);
    state.clickHandler = onClick;
    state.clickCapture = clickCapture;
    if (typeof target.on === "function") {
      target.on("plotly_hover", (event) => {
        if (!event || event._starplotGrid) return;
        state.nativeHover = Array.isArray(event.points) && event.points.length > 0;
        if (state.nativeHover) hide(event.event || {});
      });
      target.on("plotly_unhover", (event) => {
        if (event && event._starplotGrid) return;
        state.nativeHover = false;
      });
      target.on("plotly_click", (event) => {
        if (!event || event._starplotGrid) return;
        if (event._starplotPathNormalized) {
          const physicalClick = state.physicalClick || state.retiredPhysicalClick;
          if (event.event) {
            state.clickSeen = event.event;
            if (physicalClick && event.event.type === "mousedown") {
              physicalClick.plotlyEmitted = true;
            }
          }
          return;
        }
        const physicalClick = state.physicalClick || state.retiredPhysicalClick;
        if (event.event) {
          state.clickSeen = event.event;
          if (physicalClick && event.event.type === "mousedown"
              && (event.event.button === undefined || event.event.button === 0)) {
            physicalClick.plotlyEmitted = true;
          }
        }
        if (!Array.isArray(event.points) || !event.event) return;
        if (event.points.length) {
          // Plotly may return a point built from a pre-restyle fullData object.
          // If the live grid independently resolves an enrolled curve inside
          // the authoritative clip, its current hit outranks stale hover state.
          const hit = hitFor(event.event);
          const currentPoint = hit && pointFor(hit);
          if (currentPoint) {
            const currentCurvePoint = event.points.findIndex(
              (point) => point.curveNumber === currentPoint.curveNumber,
            );
            if (currentCurvePoint >= 0) {
              event.points[currentCurvePoint] = currentPoint;
            }
          }
          return;
        }
        // The Plotly pick found nothing (or the clip veto emptied it): try
        // the grid so a real click on a >100k row still carries identity.
        const hit = hitFor(event.event);
        const point = hit && pointFor(hit);
        if (point) event.points = [...event.points, point];
      });
      // A relayout lands after the last pointer position: the stored row key
      // could replay a stale identity, so clear it and let the next pointer
      // move pick against the new transforms.  nativeHover must clear too:
      // a resize/relayout does not always produce plotly_unhover, and a
      // latched true would defer every grid emit until Plotly next hovers.
      const resetAfterLayout = () => {
        state.nativeHover = false;
        hide({});
      };
      target.on("plotly_relayout", resetAfterLayout);
      target.on("plotly_afterplot", resetAfterLayout);
    }
  }

  const _NATIVE_SVG = "http://www.w3.org/2000/svg";
  let _nativeClipSeq = 0;

  function _nativeEl(document, tag, attrs) {
    const element = document.createElementNS(_NATIVE_SVG, tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value !== undefined && value !== null) {
        element.setAttribute(key, String(value));
      }
    }
    return element;
  }

  // Emit the gradient defs once; leaves reference them via url(#ns-id).
  // Both leaf planes place children under a y-flip transform (figure space is
  // y-up), which would invert objectBoundingBox gradient directions versus
  // the native output — counteract it in the def itself.
  function _nativeEmitGradient(document, defs, gradient, ns, basic = false) {
    const geometry = gradient.geometry || {};
    const attrs = {
      id: `${ns}-${basic ? "basic-" : ""}${gradient.id}`,
    };
    if (!basic) attrs.gradientTransform = "matrix(1 0 0 -1 0 1)";
    if (gradient.kind === "linearGradient") {
      for (const key of ["x1", "y1", "x2", "y2"]) {
        if (geometry[key] !== undefined) attrs[key] = geometry[key];
      }
    } else {
      for (const key of ["cx", "cy", "r"]) {
        if (geometry[key] !== undefined) attrs[key] = geometry[key];
      }
    }
    const element = _nativeEl(document, gradient.kind, attrs);
    for (const stop of geometry.stops || []) {
      element.appendChild(_nativeEl(document, "stop", {
        offset: stop[0], "stop-color": stop[1],
        "stop-opacity": stop[2] === 1 ? undefined : stop[2],
      }));
    }
    defs.appendChild(element);
    return element;
  }

  // The clip polygon expressed inside the paper plane group: figure-space
  // y-up coordinates, figure-fixed (paper leaves never move under pan).
  function _nativePaperClipData(clipPoints) {
    return `M${clipPoints.map((p) => `${p[0]},${p[1]}`).join("L")}Z`;
  }

  // Build every injected element for the plan: defs, opacity groups, leaf
  // groups with path or glyph children.  Runs against stored decoded specs so
  // it can be re-run after Plotly recreates the subplot DOM on full redraws.
  function _nativeBuildDom(target, plan, state) {
    const document = target.ownerDocument;
    const root = target.querySelector("svg.main-svg");
    if (!root) return false;
    const unified = plan.paintSurface === "unified-leaf";
    let scatterlayer = root.querySelector(".subplot.xy .scatterlayer, .cartesianlayer .xy .scatterlayer");
    if (!scatterlayer && !unified) {
      // A scene whose marker batches are all dense (GL pick traces) has no
      // SVG trace at all, so Plotly never creates the scatterlayer the leaf
      // plane lives in.  Create it in the same place Plotly would: inside
      // the .overplot > .xy group that carries the subplot-origin translate.
      // Appending directly to .subplot.xy would leave leaf coordinates in
      // subplot px without the offset, shifting every leaf up-left.
      const subplot = root.querySelector(".subplot.xy, .cartesianlayer .xy");
      if (!subplot) return false;
      const inner = subplot.querySelector(".overplot > .xy");
      if (!inner) return false;
      scatterlayer = _nativeEl(document, "g", { class: "scatterlayer" });
      inner.appendChild(scatterlayer);
    }
    const ns = target._starplotNativeClipId;
    let defs = root.querySelector("defs");
    if (!defs) {
      defs = _nativeEl(document, "defs", {});
      root.prepend(defs);
    }
    // Remove stale native elements from a previous build (idempotent rerun).
    root.querySelectorAll(".starplot-native-leaf, .starplot-native-group, .starplot-native-paper, .starplot-native-unified")
      .forEach((element) => element.remove());
    defs.querySelectorAll("[data-starplot-def]").forEach((element) => element.remove());
    for (const gradient of plan.gradients) {
      const element = _nativeEmitGradient(document, defs, gradient, ns);
      element.setAttribute("data-starplot-def", "");
      if (plan.leaves.some((leaf) => leaf.spec && (
        leaf.spec.kind === "markers-basic" && leaf.spec.gradientRefs.has(gradient.id)
        || unified && leaf.spec.glyphs && (leaf.plane === "data" || leaf.node.geometry.attachment)))) {
        const basic = _nativeEmitGradient(document, defs, gradient, ns, true);
        basic.setAttribute("data-starplot-def", "");
      }
    }
    if (plan.clip) {
      // Data-plane clipPath in subplot px, rewritten every sync.  Only
      // data-plane elements can carry a clip (a non-null clip is what makes
      // a leaf data-plane), so one clipPath serves traces and leaves alike.
      const dataClip = _nativeEl(document, "clipPath", {
        id: `${ns}-clip`, "clipPathUnits": "userSpaceOnUse",
        "data-starplot-def": "",
      });
      dataClip.appendChild(_nativeEl(document, "path", {}));
      defs.appendChild(dataClip);
      // clip-path resolves in the referencing element's own coordinate space:
      // leaves under the data->px transform need the polygon in data (figure
      // y-up) coordinates, where it also tracks pan/zoom for free.
      const localClip = _nativeEl(document, "clipPath", {
        id: `${ns}-clip-local`, "clipPathUnits": "userSpaceOnUse",
        "data-starplot-def": "",
      });
      localClip.appendChild(_nativeEl(document, "path", {
        d: _nativePaperClipData(plan.clip.points),
      }));
      defs.appendChild(localClip);
      if (plan.paintSurface) {
        const screenClip = _nativeEl(document, "clipPath", {
          id: `${ns}-clip-screen`, "clipPathUnits": "userSpaceOnUse",
          "data-starplot-def": "",
        });
        screenClip.appendChild(_nativeEl(document, "path", {}));
        defs.appendChild(screenClip);
      }
    }
    // Paper plane: one group holding every unclipped leaf, transformed once
    // per sync (scale on resize, y-flip fixed).
    let paper = null;
    state.unified = null;
    if (unified) {
      const host = _nativeEl(document, "g", {
        class: "starplot-native-unified", "pointer-events": "none",
      });
      const anchor = root.querySelector(".infolayer, .hoverlayer");
      if (anchor) root.insertBefore(host, anchor); else root.appendChild(host);
      state.unified = host;
    } else {
      paper = root.querySelector(":scope > .starplot-native-paper");
    }
    if (!unified && !paper) {
      paper = _nativeEl(document, "g", {
        class: "starplot-native-paper", "pointer-events": "none",
      });
      // Below the hover/annotation chrome but above the cartesian layer.
      const anchor = root.querySelector(".infolayer, .hoverlayer");
      if (anchor) root.insertBefore(paper, anchor); else root.appendChild(paper);
    }
    state.paper = paper;
    const groupEls = new Map();
    for (const group of plan.groups) {
      const el = _nativeEl(document, "g", {
        class: "starplot-native-group", opacity: group.opacity,
        "data-starplot-node": group.id,
        "pointer-events": "none",
      });
      if (group.clip !== null) {
        el.setAttribute("clip-path", `url(#${ns}-${unified ? "clip-screen" : "clip"})`);
      }
      groupEls.set(group.id, el);
      const container = group.opacityAncestor !== null ? groupEls.get(group.opacityAncestor)
        : unified ? state.unified : group.clip !== null ? scatterlayer : paper;
      container.appendChild(el);
    }
    state.groupEls = groupEls;
    state.leaves = [];
    for (const leaf of plan.leaves) {
      if (leaf.pickOnly || (leaf.kind === "markers" && leaf.plane === "data"
          && !leaf.dense && !leaf.basic)) {
        continue;  // sparse batches render as real Plotly trace elements;
                   // pick-only markers contribute only a pick trace
      }
      const spec = leaf.spec;
      const localizeGlyph = value => {
        const match = unified && (leaf.plane === "data" || leaf.node.geometry.attachment)
          && NATIVE_PAINT_REF.exec(String(value));
        return match ? `url(#${ns}-basic-${match[1]})` : nativeLocalizePaint(value, ns);
      };
      const el = _nativeEl(document, "g", {
        class: "starplot-native-leaf",
        "data-starplot-node": leaf.node.id,
        "pointer-events": "none",
      });
      const inheritedGroup = plan.groups.find(group => group.id === leaf.opacityGroup);
      if (leaf.clip !== null && !(unified && inheritedGroup && inheritedGroup.clip === leaf.clip)) {
        // Path and dense-marker leaves carry the data->px transform, so their
        // clip resolves in data coordinates; untransformed glyph leaves and
        // traces resolve it in subplot px.
        const transformed = spec.paths || spec.image || spec.kind === "markers-dense";
        el.setAttribute("clip-path",
          `url(#${ns}-${transformed ? "clip-local" : unified ? "clip-screen" : "clip"})`);
      }
      if (leaf.localOpacity !== null && leaf.localOpacity !== 1) {
        el.setAttribute("opacity", String(leaf.localOpacity));
      }
      if (spec.kind === "markers-dense") {
        // Path elements are created lazily by _denseBuildLeaf on the first
        // sync: chunk boundaries depend on the live px-per-data scale.
        const item = {
          leaf, el, glyphEls: [], plan: null, planScale: null, lastScale: null,
        };
        const parent = leaf.opacityGroup !== null ? groupEls.get(leaf.opacityGroup)
          : unified ? state.unified : leaf.plane === "data" ? scatterlayer : paper;
        parent.appendChild(el);
        state.leaves.push(item);
        continue;
      }
      if (spec.kind === "markers-basic") {
        const glyphEls = new Array(spec.rows.length);
        for (let index = 0; index < spec.rows.length; index += 1) {
          const row = spec.rows[index], diameter = spec.size[row];
          const geometry = spec.symbol === "circle"
            ? { cx: 0, cy: 0, r: _quantize(diameter / 2, spec.precision) }
            : { x: -diameter / 2, y: -diameter / 2,
              width: diameter, height: diameter };
          const attrs = { ...geometry };
          for (const [key, value] of Object.entries(spec.attrs)) {
            attrs[key] = nativeLocalizePaint(value, ns);
          }
          const paint = spec.palette[spec.colorIndex[row]];
          const match = /^url\(#([^)]*)\)$/.exec(String(paint));
          attrs.fill = match ? `url(#${ns}-basic-${match[1]})` : nativeLocalizePaint(paint, ns);
          attrs["fill-opacity"] = spec.opacity[row] === 1
            ? spec.fillOpacity : spec.opacity[row];
          const child = _nativeEl(document, spec.symbol === "circle" ? "circle" : "rect", attrs);
          el.appendChild(child);
          glyphEls[index] = child;
        }
        const parent = leaf.opacityGroup !== null ? groupEls.get(leaf.opacityGroup)
          : unified ? state.unified : scatterlayer;
        parent.appendChild(el);
        state.leaves.push({ leaf, el, glyphEls });
        continue;
      }
      let pathElement = null;
      if (spec.image) el.appendChild(_nativeEl(document, "image", spec.image));
      if (spec.paths) {
        const pathAttrs = {};
        for (const [key, value] of Object.entries(spec.attrs)) {
          pathAttrs[key] = nativeLocalizePaint(value, ns);
        }
        const stroked = (pathAttrs.stroke || "none") !== "none"
          && (pathAttrs["stroke-width"] === undefined ? 1 : pathAttrs["stroke-width"]) > 0;
        if (stroked && leaf.plane === "data") {
          // The data-space transform scales geometry; strokes must stay in
          // screen px. Paper strokes instead scale with the figure itself.
          pathAttrs["vector-effect"] = "non-scaling-stroke";
        }
        pathElement = _nativeEl(document, "path", { ...pathAttrs, d: nativePathData(spec.paths) });
        leaf.pathElement = pathElement;
        el.appendChild(pathElement);
      }
      const glyphEls = [];
      for (const glyph of spec.glyphs || []) {
        const attrs = {};
        for (const [key, value] of Object.entries(glyph.attrs || {})) {
          attrs[key] = localizeGlyph(value);
        }
        const child = _nativeEl(document, glyph.tag, attrs);
        if (glyph.text !== undefined) child.textContent = glyph.text;
        el.appendChild(child);
        glyphEls.push({ el: child, glyph });
      }
      // Verbatim leaf attrs apply to every glyph child (fill excepted: the
      // palette already carried it for marker/circle/ellipse leaves).
      for (const [key, value] of Object.entries(spec.attrs)) {
        if (!spec.paths && key !== "clip-path") {
          for (const { el: child } of glyphEls) {
            if (child.getAttribute(key) === null) {
              child.setAttribute(key, String(localizeGlyph(value)));
            }
          }
        }
      }
      const parent = leaf.opacityGroup !== null ? groupEls.get(leaf.opacityGroup)
        : unified ? state.unified : leaf.plane === "data" ? scatterlayer : paper;
      parent.appendChild(el);
      for (const { el: child, glyph } of glyphEls) {
        if (glyph.tag !== "text") continue;
        // Text.render_as_path advances by each glyph's hmtx width with an
        // integral font size, not browser kerning or ligature shaping.
        // Preserve leading, trailing and repeated spaces too.
        const fontSize = Math.trunc(parseFloat(child.getAttribute("font-size")
          ?? document.defaultView?.getComputedStyle(child)?.fontSize));
        if (Number.isFinite(fontSize)) child.setAttribute("font-size", String(fontSize));
        if (child.style) {
          child.style.whiteSpace = "pre";
          child.style.fontKerning = "none";
          child.style.fontVariantLigatures = "none";
        }
        if (!glyph.text.includes("\n")) continue;
        // Native outlined text resets each line to the same origin and
        // advances by 1.13 times its integral font size. Newlines in a bare
        // SVG text node collapse into spaces instead.
        const anchor = child.getAttribute("text-anchor");
        child.setAttribute("text-anchor", "start");
        const lines = glyph.text.split("\n").map((line, i) => {
          const span = _nativeEl(document, "tspan", { x: 0, y: i * fontSize * 1.13 });
          span.textContent = line;
          return span;
        });
        child.replaceChildren(...lines);
        if (anchor === "middle" || anchor === "end") {
          // The native path renderer shifts the entire block by the sum
          // of line advances, not each line by its individual width.
          const shift = -lines.reduce((width, line) => width + line.getComputedTextLength(), 0)
            / (anchor === "middle" ? 2 : 1);
          for (const span of lines) span.setAttribute("x", String(shift));
        }
      }
      state.leaves.push({ leaf, el, glyphEls, pathElement });
    }
    return true;
  }

  // Keep traces and native leaves in preorder inside the scatterlayer (and
  // paper plane): Plotly may re-append .trace elements on redraw.
  function _nativeOrderPaint(scatterlayer, paper, plan, state) {
    if (plan.paintSurface === "unified-leaf") {
      // Every actual parent gets one mixed group/leaf pass. Sorting only the
      // host would leave nested isolation groups before their preceding leaves.
      const leaves = new Map(state.leaves.map(item => [item.leaf, item.el]));
      const slots = [...plan.groups.map(group => ({ order: group.order, group })),
        ...plan.leaves.map(leaf => ({ order: leaf.order, leaf }))]
        .sort((a, b) => a.order - b.order);
      for (const { group, leaf } of slots) {
        const element = group ? state.groupEls.get(group.id) : leaves.get(leaf);
        if (!element) continue;
        const parentId = group ? group.opacityAncestor : leaf.opacityGroup;
        const parent = parentId === null ? state.unified : state.groupEls.get(parentId);
        parent.appendChild(element);
      }
      return;
    }
    const traces = Array.from(scatterlayer.querySelectorAll(".trace"));
    const dataSlots = [], paperSlots = [];
    const byOrder = [...plan.groups.map((group) => ({ order: group.order, group })),
      ...plan.leaves.map((leaf) => ({ order: leaf.order, leaf }))]
      .sort((a, b) => a.order - b.order);
    for (const slot of byOrder) {
      if (slot.group) {
        const el = state.groupEls.get(slot.group.id);
        if (!el || slot.group.opacityAncestor !== null) continue;
        (slot.group.clip !== null ? dataSlots : paperSlots).push(el);
      } else {
        const leaf = slot.leaf;
        if (leaf.opacityGroup !== null) continue;
        let el;
        if (leaf.kind === "markers" && leaf.plane === "data"
            && !leaf.dense && !leaf.basic) {
          el = leaf.traceIndex === undefined ? null : traces[leaf.traceIndex];
          if (!el) continue;
        } else {
          const entry = state.leaves.find((item) => item.leaf === leaf);
          el = entry && entry.el;
          if (!el) continue;
        }
        (leaf.plane === "data" ? dataSlots : paperSlots).push(el);
      }
    }
    for (const el of dataSlots) scatterlayer.appendChild(el);
    for (const el of paperSlots) paper.appendChild(el);
  }

  // The shield covers every figure pixel outside the clip: an evenodd path
  // (figure rect minus the clip silhouette) inside an absolutely positioned
  // svg overlay, so it blocks pointer events exactly where the clip is empty.
  function _nativeShieldElement(target, Plotly) {
    const document = target.ownerDocument;
    let svg = target.querySelector(":scope > .starplot-native-shield");
    if (!svg) {
      svg = _nativeEl(document, "svg", { class: "starplot-native-shield" });
      svg.style.cssText = "position:absolute;left:0;top:0;z-index:5;pointer-events:none";
      const path = _nativeEl(document, "path", {
        "fill": "transparent", "fill-rule": "evenodd", "pointer-events": "all",
      });
      svg.appendChild(path);
      svg.addEventListener("mouseenter", () => {
        if (Plotly && Plotly.Fx && typeof Plotly.Fx.unhover === "function") Plotly.Fx.unhover(target);
      });
      for (const name of ["click", "dblclick", "pointerdown", "mousedown", "mouseup"]) {
        svg.addEventListener(name, (event) => event.stopPropagation());
      }
      svg.addEventListener("wheel", (event) => {
        // Keep scrollZoom working over a shield: the dragcover receives an
        // equivalent wheel event, so the gesture is neither lost nor doubled.
        event.preventDefault();
        event.stopPropagation();
        const drag = target.querySelector('.drag[data-subplot="xy"]');
        if (drag) {
          drag.dispatchEvent(new WheelEvent("wheel", {
            bubbles: true, cancelable: true,
            clientX: event.clientX, clientY: event.clientY,
            deltaX: event.deltaX, deltaY: event.deltaY,
            deltaZ: event.deltaZ, deltaMode: event.deltaMode,
          }));
        }
      }, { passive: false });
      target.appendChild(svg);
    }
    return svg;
  }

  // Pinned linear l2p rounds each result to 0.01px. Differentiating those
  // rounded values amplifies slope error across source-pixel coordinates.
  // Use the exact live conversion coefficients, including transition _r state.
  function _nativeAffineAxis(axis, label, leaf) {
    if (axis.type !== "linear" || !Number.isFinite(axis._m) || axis._m === 0
        || !Number.isFinite(axis._b) || !Number.isFinite(axis._length) || axis._length <= 0
        || !Array.isArray(axis.range) || axis.range.length !== 2
        || !axis.range.every(Number.isFinite) || axis.range[0] === axis.range[1]
        || (axis.rangebreaks && axis.rangebreaks.length)
        || (axis._rangebreaks && axis._rangebreaks.length)) {
      _nativeFail(leaf.node, `native affine ${label} axis`, leaf.clip);
    }
    return { m: axis._m, b: axis._b };
  }

  function nativeFixedPathTransform(anchor, a, c) {
    const [x, y] = anchor;
    // Outer geometry uses y-up wire coordinates and the signed live axis
    // scales. Their composition with this inner transform keeps the glyph's
    // source orientation (x right, y up) and size, including reversed axes.
    const sx = 1 / a, sy = -1 / c;
    const tx = x * (1 - sx), ty = y * (1 - sy);
    const values = [sx, 0, 0, sy, tx, ty];
    return values.every(Number.isFinite) ? `matrix(${values.join(",")})` : null;
  }

  // INVENTORY — undocumented Plotly internals this function depends on.
  // Pinned to the vendored plotly-starplot bundle (byte-verified by
  // tests/test_interactive/test_plotly_bundle_provenance.py); if the bundle
  // is rebuilt or the version bumped, verify every touchpoint below:
  //   target._fullLayout / xaxis.l2p / xaxis._offset  (data<->px mapping)
  //   xaxis/yaxis._m/_b: exact linear affine coefficients (set_convert.js)
  //   type/range/_length/rangebreaks/_rangebreaks: checked affine contract;
  //   nonlinear, degenerate and piecewise axes refuse rather than approximate.
  //   element.__data__ / point.__data__.i            (calcdata row binding)
  //   Plotly.Fx.unhover                              (suppress stale hover)
  //   plotly_afterplot / plotly_relayout /           (sync + event veto hooks)
  //   plotly_hover / plotly_click
  //   DOM selectors: svg.main-svg, .subplot.xy .scatterlayer,
  //   .overplot > .xy, .drag[data-subplot="xy"], .point
  //   INVARIANT: scattergl traces emit no .trace DOM node, so
  //   leaf.traceIndex counts only SVG-rendered scatter traces — if a future
  //   bundle emits DOM for GL traces, leaf/paint ordering misaligns silently.
  function _nativeRestoreSubplotClip(state) {
    const saved = state?.subplotClip;
    if (!saved) return;
    if (saved.node.isConnected && !saved.node.hasAttribute("clip-path")) {
      saved.node.setAttribute("clip-path", saved.value);
    }
    state.subplotClip = null;
  }

  function _installNativeDecorations(target, plan, Plotly) {
    if (!target || typeof target.querySelector !== "function"
        || typeof target.getBoundingClientRect !== "function"
        || !target.ownerDocument) return;
    const document = target.ownerDocument;
    const style = global.getComputedStyle && global.getComputedStyle(target);
    if (style && style.position === "static") target.style.position = "relative";
    const state = target._starplotNativeState || (target._starplotNativeState = {});
    state.built = null;
    function sync() {
      const plan = target._starplotNativePlan;
      const root = target.querySelector("svg.main-svg");
      if (!plan) {
        _nativeRestoreSubplotClip(state);
        // The figure was re-rendered as a non-native scene; retire the native
        // decorations instead of applying stale geometry.
        if (root) {
          root.querySelectorAll(
            ".starplot-native-leaf, .starplot-native-group, .starplot-native-paper, .starplot-native-unified, [data-starplot-def]",
          ).forEach((element) => element.remove());
        }
        const shield = target.querySelector(":scope > .starplot-native-shield");
        if (shield) shield.style.display = "none";
        state.built = null;
        state.leaves = [];
        state.groupEls = new Map();
        state.paper = null;
        state.unified = null;
        return;
      }
      const fontPixelScale = (plan.viewport && plan.viewport.dpi ? plan.viewport.dpi : 100) / 72;
      const full = target._fullLayout;
      if (!full || !full.xaxis || !full.yaxis || !full._size || !root) return;
      const xaxis = full.xaxis, yaxis = full.yaxis, size = full._size;
      const unified = plan.paintSurface === "unified-leaf";
      const affineLeaf = unified ? (plan.leaves[0] || { node: { id: "root" }, clip: null }) : plan.leaves.find(leaf => leaf.plane === "data" && leaf.spec
        && (leaf.spec.paths || leaf.spec.image || leaf.spec.kind === "markers-dense" || leaf.fixedAnchor));
      // Validate both axes before rebuilding or changing any paint transforms.
      // Ordinary per-point glyph/paper scenes need no affine private fields.
      const affine = affineLeaf ? {
        x: _nativeAffineAxis(xaxis, "x", affineLeaf),
        y: _nativeAffineAxis(yaxis, "y", affineLeaf),
      } : null;
      const figureSx = size.w !== undefined ? size.w / plan.width : 1;
      const figureSy = size.h !== undefined ? size.h / plan.height : 1;
      if (unified) {
        for (const [label, axis] of [["x", xaxis], ["y", yaxis]]) {
          if (!Number.isFinite(axis._offset)) {
            _nativeFail(affineLeaf.node, `native affine ${label} offset`, affineLeaf.clip);
          }
        }
        if (!Number.isFinite(figureSx) || figureSx <= 0
            || !Number.isFinite(figureSy) || figureSy <= 0) {
          _nativeFail(affineLeaf.node, "native figure scale", affineLeaf.clip);
        }
      }
      const mapX = value => unified ? affine.x.m * value + affine.x.b : xaxis.l2p(value);
      const mapY = value => unified ? affine.y.m * value + affine.y.b : yaxis.l2p(value);
      // Validate every live attachment before rebuilding or changing DOM, so
      // an invalid axis/resize state cannot leave partially positioned paint.
      for (const leaf of plan.leaves) {
        if (leaf.fixedAnchor && leaf.spec) {
          const [x, y] = leaf.fixedAnchor;
          const baseX = affine.x.m * x + affine.x.b, baseY = affine.y.m * y + affine.y.b;
          if (![baseX, baseY].every(Number.isFinite)
              || (leaf.spec.paths && !nativeFixedPathTransform(leaf.fixedAnchor, affine.x.m, affine.y.m))
              || (leaf.spec.glyphs || []).some(g => ![baseX + g.x - x, baseY - g.y + y].every(Number.isFinite))) {
            _nativeFail(leaf.node, "fixed glyph live coordinates", leaf.clip);
          }
        }
        if (!leaf.node.geometry || leaf.node.geometry.attachment === undefined) continue;
        for (const glyph of (leaf.spec && leaf.spec.glyphs) || []) {
          if (!glyph.attachment) continue;
          const sx = size.w !== undefined ? size.w / plan.width : 1;
          const sy = size.h !== undefined ? size.h / plan.height : 1;
          const { anchor, offset } = glyph.attachment;
          const px = xaxis._offset + mapX(anchor[0]) + offset[0];
          const py = yaxis._offset + mapY(anchor[1]) - offset[1];
          if (!Number.isFinite(sx) || sx <= 0 || !Number.isFinite(sy) || sy <= 0
              || !Number.isFinite(px) || !Number.isFinite(py)) {
            _nativeFail(leaf.node, "data text attachment live coordinates", leaf.clip);
          }
        }
      }
      const ns = target._starplotNativeClipId;
      // Rebuild the leaf plane when react recreated the subplot DOM (e.g.
      // after a double-click reset), detected by a disconnected tracked node.
      const built = state.built === plan
        && state.leaves.every((item) => item.el.isConnected)
        && (!state.paper || state.paper.isConnected)
        && (!unified || (state.unified && state.unified.isConnected))
        && (!plan.groups.length
          || [...state.groupEls.values()].every((el) => el.isConnected));
      if (!built) {
        if (_nativeBuildDom(target, plan, state)) state.built = plan;
      }
      // Query after the build: an all-dense scene has no Plotly scatter traces
      // to make one, so _nativeBuildDom creates the scatterlayer itself.
      const scatterlayer = root.querySelector(
        ".subplot.xy .scatterlayer, .cartesianlayer .xy .scatterlayer");
      // Plotly can install a fixed clip on the SVG paint wrapper when
      // there is no visible SVG trace (e.g. dense native paint + GL pick).
      // Its clip otherwise intersects our moving source clip. Only
      // release this primary native paint wrapper; the drag layer and
      // root figure clip have separate ownership.
      const subplot = !unified && plan.clip && scatterlayer?.parentElement;
      const paintWrapper = subplot?.matches?.(".subplot.xy .overplot > g.xy")
        ? subplot : null;
      if (state.subplotClip && state.subplotClip.node !== paintWrapper) _nativeRestoreSubplotClip(state);
      const fixedClip = paintWrapper?.getAttribute("clip-path");
      if (fixedClip) {
        state.subplotClip = { node: paintWrapper, value: fixedClip };
        paintWrapper.removeAttribute("clip-path");
      }
      const geometry = plan.clip
        ? nativeClipGeometry(plan.clip.points,
          unified ? { l2p: mapX } : xaxis, unified ? { l2p: mapY } : yaxis) : null;
      if (geometry) {
        const path = root.querySelector(`#${ns}-clip path`);
        if (path) {
          path.setAttribute("d",
            nativePathData([{ points: geometry.points, closed: true }]));
        }
        if (unified) {
          const screenPath = root.querySelector(`#${ns}-clip-screen path`);
          if (screenPath) screenPath.setAttribute("d", nativePathData([{
            points: geometry.points.map(([x, y]) => [x + xaxis._offset, y + yaxis._offset]),
            closed: true,
          }]));
        }
      }
      if (scatterlayer || unified) {
        Array.from(scatterlayer ? scatterlayer.querySelectorAll(".trace") : []).forEach((element) => {
          if (geometry) element.setAttribute("clip-path", `url(#${ns}-clip)`);
          else element.removeAttribute("clip-path");
          // cliponaxis:false makes Plotly hide points whose centers leave the
          // axis range (hideOutsideRangePoints), but the data-bound clip - not
          // the axis range - decides visibility here.  Replace that rule with
          // the exact glyph test so centers outside the clip still paint the
          // sliver the native clip shows.  Fully-hidden rows are also masked to
          // NaN in calcdata: Plotly's hover/click pick is a distance search
          // over calcdata, so display=none alone would still let a click just
          // inside the clip select an invisible point.  The original values
          // are stashed and restored when the point re-enters the clip, since
          // calcdata survives pans that only restyle positions.
          const calc = element.__data__;
          const marker = calc && calc[0] && calc[0].trace && calc[0].trace.marker;
          const sizes = marker && marker.size;
          const lineWidth = marker && marker.line && Number(marker.line.width) || 0;
          element.querySelectorAll(".point").forEach((point) => {
            const datum = point.__data__ || {};
            const dataX = datum._starplotMX !== undefined ? datum._starplotMX : datum.x;
            const dataY = datum._starplotMY !== undefined ? datum._starplotMY : datum.y;
            const size = Array.isArray(sizes) ? sizes[datum.i] : sizes;
            const radius = Number.isFinite(size) ? (size + lineWidth) / 2 : 0;
            const px = xaxis.l2p(dataX), py = yaxis.l2p(dataY);
            const hidden = geometry !== null
              && nativePointHidden(px, py, radius, geometry, marker.symbol);
            if (hidden) {
              if (datum._starplotMX === undefined) {
                datum._starplotMX = datum.x;
                datum._starplotMY = datum.y;
              }
              datum.x = NaN;
              datum.y = NaN;
              point.setAttribute("display", "none");
            } else {
              if (datum._starplotMX !== undefined) {
                datum.x = datum._starplotMX;
                datum.y = datum._starplotMY;
                delete datum._starplotMX;
                delete datum._starplotMY;
                // The last draw positioned this point from the masked NaN
                // values; restore its transform so it does not flash at the
                // subplot origin before the next draw.
                point.setAttribute("transform", `translate(${px},${py})`);
              }
              point.removeAttribute("display");
            }
          });
        });
        // Data-plane leaf transforms: path leaves take the whole data->px
        // map (vector-effect keeps stroke widths in px); glyph leaves get a
        // per-row translate so glyph size stays fixed.
        const a = affine && affine.x.m, c = affine && affine.y.m;
        const map = affine
          ? `matrix(${a},0,0,${c},${affine.x.b + (unified ? xaxis._offset : 0)},${affine.y.b + (unified ? yaxis._offset : 0)})` : null;
        for (const item of state.leaves) {
          if (item.leaf.plane !== "data") continue;
          if (item.leaf.spec.paths || item.leaf.spec.image) {
            item.el.setAttribute("transform", map);
            if (item.leaf.fixedAnchor && item.pathElement) {
              item.pathElement.setAttribute("transform",
                nativeFixedPathTransform(item.leaf.fixedAnchor, a, c));
            }
            continue;
          }
          if (item.leaf.spec.kind === "markers-dense") {
            item.el.setAttribute("transform", map);
            if (item.leaf.spec.atlas && _densePaintAtlas(item, root, document)) {
              continue;
            }
            // Positions are data-space so pan needs no rebuild; marker size is
            // fixed screen px, so radii are compensated by the current scale
            // and the path string is rebuilt only when the scale changes.
            // Zooming out past the planned scale grows the data-space
            // extents and can create overlaps the current chunks ignore, so
            // the whole paint plan is rebuilt at the smaller scale.
            const scaleKey = `${a}|${c}`;
            const sx = Math.abs(a), sy = Math.abs(c);
            if (!item.planScale
                || sx < item.planScale.sx * (1 - 1e-9)
                || sy < item.planScale.sy * (1 - 1e-9)) {
              _denseBuildLeaf(item, sx, sy, document, ns);
              item.lastScale = scaleKey;
            } else if (item.lastScale !== scaleKey) {
              item.lastScale = scaleKey;
              _denseFillPaths(item, sx, sy);
            }
            continue;
          }
          if (item.leaf.spec.kind === "markers-basic") {
            const spec = item.leaf.spec;
            const tx = item.leaf.node.matrix[4], ty = item.leaf.node.matrix[5];
            for (let index = 0; index < spec.rows.length; index += 1) {
              const row = spec.rows[index], diameter = spec.size[row];
              let xv = spec.x[row], yv = spec.y[row];
              if (spec.symbol === "square") {
                xv = _quantize(xv - tx - diameter / 2, spec.precision) + diameter / 2 + tx;
                yv = ty - _quantize(ty - yv - diameter / 2, spec.precision) - diameter / 2;
              }
              item.glyphEls[index].setAttribute("transform",
                `translate(${mapX(xv) + (unified ? xaxis._offset : 0)},${mapY(yv) + (unified ? yaxis._offset : 0)})`);
            }
            continue;
          }
          for (const { el, glyph } of item.glyphEls) {
            const anchor = item.leaf.fixedAnchor;
            const px = (anchor ? affine.x.m * anchor[0] + affine.x.b + glyph.x - anchor[0]
              : mapX(glyph.x)) + (unified ? xaxis._offset : 0) + (glyph.dx || 0) * fontPixelScale;
            const py = (anchor ? affine.y.m * anchor[1] + affine.y.b - glyph.y + anchor[1]
              : mapY(glyph.y)) + (unified ? yaxis._offset : 0) - (glyph.dy || 0) * fontPixelScale;
            // Subplot px space is y-down just like the native SVG document, so
            // the recorded rotate() angle applies unchanged.
            const rot = glyph.rotation ? ` rotate(${glyph.rotation})` : "";
            el.setAttribute("transform", `translate(${px},${py})${rot}`);
          }
        }
        _nativeOrderPaint(scatterlayer, state.paper, plan, state);
      }
      if (state.paper || unified) {
        // Paper leaves are figure-fixed: scale to the current figure size
        // and flip y (paper children live in the leaf's y-up figure space).
        const sx = size.w !== undefined ? size.w / plan.width : 1;
        const sy = size.h !== undefined ? size.h / plan.height : 1;
        const fixedMap = `matrix(${sx},0,0,${-sy},0,${sy * plan.height})`;
        if (state.paper) state.paper.setAttribute("transform", fixedMap);
        for (const item of state.leaves) {
          if (item.leaf.plane !== "paper") continue;
          if (unified) {
            if (item.leaf.node.geometry.attachment) item.el.removeAttribute("transform");
            else item.el.setAttribute("transform", fixedMap);
          }
          for (const { el, glyph } of item.glyphEls) {
            if (glyph.attachment) {
              const { anchor, offset } = glyph.attachment;
              const screenX = xaxis._offset + mapX(anchor[0]) + offset[0];
              const screenY = yaxis._offset + mapY(anchor[1]) - offset[1];
              el.setAttribute("transform", unified ? `translate(${screenX},${screenY})`
                : `matrix(${1 / sx},0,0,${-1 / sy},${screenX / sx},${plan.height - screenY / sy})`);
              continue;
            }
            const rot = glyph.rotation ? ` rotate(${-glyph.rotation})` : "";
            // Text must counter the paper plane's y-flip to stay upright.
            const flip = glyph.tag === "text" ? " scale(1,-1)" : "";
            el.setAttribute("transform",
              `translate(${glyph.x + (glyph.dx || 0) * fontPixelScale},`
              + `${glyph.y + (glyph.dy || 0) * fontPixelScale})${rot}${flip}`);
          }
        }
      }
      // The shield covers every figure pixel outside the clip silhouette.
      const shield = _nativeShieldElement(target, Plotly);
      const figW = size.w !== undefined ? size.w : full.width;
      const figH = size.h !== undefined ? size.h : full.height;
      shield.setAttribute("width", figW);
      shield.setAttribute("height", figH);
      shield.style.top = "0";
      const shieldPath = shield.querySelector("path");
      if (geometry) {
        const ox = xaxis._offset, oy = yaxis._offset;
        const clipFig = geometry.points.map(([px, py]) => [ox + px, oy + py]);
        shieldPath.setAttribute("d",
          `M0,0H${figW}V${figH}H0Z${_nativePaperClipData(clipFig)}`);
        shield.style.display = "";
      } else {
        shield.style.display = "none";
      }
    }

    // True unless every native point in the pick is fully outside the data
    // clip.  Non-native picks (no starplot layer meta) always count as visible.
    function pickedVisible(point, xaxis, yaxis, clip) {
      const meta = (point.fullData && point.fullData.meta) || {};
      if (meta.starplot_layer_id === undefined) return true;
      const marker = point.fullData.marker || {};
      const sizes = marker.size;
      const size = Array.isArray(sizes) ? sizes[point.pointIndex] : sizes;
      const lineWidth = Number(marker.line && marker.line.width) || 0;
      const radius = Number.isFinite(size)
        ? nativePickRadius(size, lineWidth, meta.starplot_square_cap_pick === true) : 0;
      const px = xaxis.l2p(point.x), py = yaxis.l2p(point.y);
      return Number.isFinite(px) && Number.isFinite(py)
        && !nativePointHidden(px, py, radius, clip, marker.symbol);
    }

    function pickGeometry() {
      const plan = target._starplotNativePlan;
      const full = target._fullLayout;
      if (!plan || !plan.clip || !full || !full.xaxis || !full.yaxis) return null;
      let xaxis = full.xaxis, yaxis = full.yaxis;
      if (plan.paintSurface === "unified-leaf") {
        const leaf = plan.leaves[0];
        const x = _nativeAffineAxis(xaxis, "x", leaf);
        const y = _nativeAffineAxis(yaxis, "y", leaf);
        // Clip coordinates are subplot-local here; the pointer and shield
        // apply the axis offsets exactly once at their own screen boundary.
        xaxis = { ...xaxis, l2p: value => x.m * value + x.b };
        yaxis = { ...yaxis, l2p: value => y.m * value + y.b };
      }
      return { xaxis, yaxis,
        clip: nativeClipGeometry(plan.clip.points, xaxis, yaxis) };
    }

    // The pointer's own subplot-local px position inside the clip polygon.
    // The shield overlay cannot silence Plotly's event path (its handlers sit
    // on ancestors in the capture phase), so region silence is enforced on
    // the emitted event instead: anything outside the data-bound clip is
    // inert.
    function pointerInClip(event, full, clip) {
      const source = event && event.event;
      if (!source || source.clientX === undefined) return true;
      const rect = target.getBoundingClientRect();
      const px = source.clientX - rect.left - full.xaxis._offset;
      const py = source.clientY - rect.top - full.yaxis._offset;
      return _nativePointInPolygon(px, py, clip.points);
    }

    if (typeof target.on === "function" && !target._starplotNativeSync) {
      target.on("plotly_afterplot", sync);
      // During pan/zoom Plotly re-culls cliponaxis:false points inside its own
      // draw step, which can land after the relayout event.  Re-sync on the
      // next frame so the glyph-exact rule always wins.
      target.on("plotly_relayout", () => {
        sync();
        if (typeof global.requestAnimationFrame === "function") {
          global.requestAnimationFrame(sync);
        }
      });
      target.on("plotly_hover", (event) => {
        if (event && event._starplotPathNormalized) return;
        const geometry = pickGeometry();
        if (!geometry) return;
        const points = (event && event.points) || [];
        const inside = pointerInClip(event, target._fullLayout, geometry.clip);
        if (Array.isArray(event.points)) {
          for (let index = event.points.length - 1; index >= 0; index -= 1) {
            if (!inside || !pickedVisible(
              event.points[index], geometry.xaxis, geometry.yaxis, geometry.clip)) {
              event.points.splice(index, 1);
            }
          }
        }
        const visible = inside && points.some((point) =>
          pickedVisible(point, geometry.xaxis, geometry.yaxis, geometry.clip));
        if (!visible && Plotly && Plotly.Fx && typeof Plotly.Fx.unhover === "function") {
          Plotly.Fx.unhover(target);
        }
      });
      // The calcdata NaN mask normally keeps hidden points out of the pick,
      // but the click veto guards the gap between a pan landing and sync
      // running, and enforces region silence that shield stopPropagation
      // cannot reach: strip hidden points and points picked outside the clip,
      // and suppress the event entirely when none remain.
      target.on("plotly_click", (event) => {
        if (event && event._starplotPathNormalized) return;
        const geometry = pickGeometry();
        if (!geometry || !event || !Array.isArray(event.points)) return;
        if (!pointerInClip(event, target._fullLayout, geometry.clip)) {
          event.points.length = 0;
          return;
        }
        for (let index = event.points.length - 1; index >= 0; index -= 1) {
          if (!pickedVisible(
            event.points[index], geometry.xaxis, geometry.yaxis, geometry.clip)) {
            event.points.splice(index, 1);
          }
        }
      });
      target._starplotNativeSync = sync;
    }
    // Grid pick must install after the clip veto listeners above so its
    // plotly_click enrichment only runs once the veto has already stripped
    // hidden/out-of-clip picks from the same event.
    const pathEntries = plan.leaves.map(leaf => leaf.pathEntry || leaf.occluder).filter(Boolean);
    const gridEntries = plan.leaves
      .filter((leaf) => leaf.gridEntry || leaf.pathEntry)
      .map((leaf) => leaf.gridEntry || leaf.pathEntry);
    // Unified paint has no visible Plotly trace to emit a mousedown click.
    // Observe its completed gesture before the drag overlay stops bubbling;
    // the existing physical-gesture token still prevents duplicate events.
    gridEntries.captureClick = plan.paintSurface === "unified-leaf";
    if (pathEntries.length) gridEntries.pathIndex = nativePathIndex(pathEntries);
    _installGridPick(
      target,
      gridEntries,
      () => {
        const full = target._fullLayout;
        const plan = target._starplotNativePlan;
        if (!plan || !full || !full.xaxis || !full.yaxis) return null;
        const picked = pickGeometry();
        const leaf = plan.leaves.find(leaf => leaf.gridEntry || leaf.pathEntry);
        const axisScales = leaf ? [
          Math.abs(_nativeAffineAxis(full.xaxis, "x", leaf).m),
          Math.abs(_nativeAffineAxis(full.yaxis, "y", leaf).m),
        ] : undefined;
        return { xaxis: picked ? picked.xaxis : full.xaxis,
          yaxis: picked ? picked.yaxis : full.yaxis,
          clipPoints: picked ? picked.clip.points : null, axisScales };
      },
    );
    global.StarplotScene.installNativeSelection?.(target, plan, {
      geometry: target._starplotGridPick?.geometryFn,
      contains: _nativePointInPolygon, pathHit: _nativePathIndexHit,
      point: _gridPickPoint, paint: _nativePaint, candidates: _gridPickCandidates,
    });
    sync();
  }

  async function mapLayerCollections(items, signal, collect) {
    const results = new Array(items.length);
    let next = 0;
    let failed = false;
    let failure;
    async function worker() {
      while (!failed && next < items.length) {
        try {
          assertNotAborted(signal);
          const index = next++;
          results[index] = await collect(items[index]);
        } catch (error) {
          if (!failed) {
            failed = true;
            failure = error;
          }
        }
      }
    }
    // A slot covers the complete collection, not just the fetch headers.
    // Observe all active workers on failure; never start queued collections.
    await Promise.all(Array.from({ length: Math.min(8, items.length) }, worker));
    if (failed) throw failure;
    return results;
  }

  async function renderNativeScene(target, source, manifest, settings, Plotly) {
    const plan = preflightNativeManifest(manifest);
    const definitions = manifest.extensions?.native_display?.definitions || {};
    // A passive fill before all interactive paint cannot block a pick.
    // Do not enroll extra sparse grids for ordinary background-only scenes.
    const occluders = new Set();
    let hasEarlierIdentity = false, pathIdentityMode = false;
    for (const leaf of plan.leaves) {
      if (hasEarlierIdentity && nativeOpaqueFill(leaf, definitions)) occluders.add(leaf);
      if (leaf.layer.interactive && leaf.layer.interaction !== "none") {
        hasEarlierIdentity = true;
        if (NATIVE_PATH_KINDS.has(leaf.kind)) pathIdentityMode = true;
      }
    }
    pathIdentityMode ||= occluders.size > 0;
    // Stored on the target so decoration/event closures never pin a stale
    // plan across rerenders, and so a later non-native render can retire them.
    if (!target._starplotNativeClipId) {
      _nativeClipSeq += 1;
      target._starplotNativeClipId = `starplot-native-clip-${_nativeClipSeq}`;
    }
    const tables = await mapLayerCollections(plan.leaves, settings.signal, async (leaf) => {
      assertNotAborted(settings.signal);
      const table = await global.StarplotScene.collectLayerTable(
        source, leaf.layer, settings.request, settings.signal,
      );
      assertNotAborted(settings.signal);
      return table;
    });
    if (typeof global.StarplotScene.assertBusinessMetadataContract === "function") global.StarplotScene.assertBusinessMetadataContract(source, manifest);
    // Data-plane markers are Plotly traces (the interactive layer); every
    // other leaf becomes an injected SVG element in preorder.  Leaf specs are
    // decoded before react so a malformed table still fails closed.
    const traces = [];
    const atlasBudget = { bytes: 0 };
    // traceIndex must match the DOM .trace element list, not the traces array:
    // scattergl pick traces render on the GL canvas and emit no .trace node,
    // so only SVG scatter traces advance the DOM index.
    let svgTraceCount = 0;
    for (const [index, leaf] of plan.leaves.entries()) {
      if (plan.paintSurface && Number(tables[index].numRows) !== leaf.layer.row_count) {
        _nativeFail(leaf.node, "unified-leaf decoded row count mismatch", leaf.clip);
      }
      if (leaf.kind === "markers" && leaf.plane === "data") {
        const table = tables[index];
        if (leaf.node.geometry.pick_only) {
          // Pick-only markers paint nothing themselves — the real symbol
          // elements are sibling leaves — so the transparent pick trace is
          // the only payload regardless of row count.
          leaf.pickOnly = true;
          const pick = nativeDensePickTrace(leaf, table, manifest, pathIdentityMode);
          if (pick) traces.push(pick);
        } else if (nativeBasicMarker(leaf.node, leaf.plane, leaf.effective)) {
          leaf.basic = true;
          leaf.spec = nativeLeafData(leaf, table, manifest);
          const pick = nativeDensePickTrace(leaf, table, manifest, pathIdentityMode);
          if (pick) traces.push(pick);
        } else if (Number(table.numRows) > NATIVE_HTML_MAX_MARKER_ROWS
            || leaf.node.geometry.dense === true) {
          // Dense batch: paint through the injected leaf plane (exact order
          // and clip), pick through a transparent scattergl trace so >100k
          // interactivity is preserved.  The scattergl trace emits no DOM
          // trace element, so the leaf gets no traceIndex slot.  Batches may
          // also force this path below the row ceiling when their palette
          // carries url() gradient fills a Plotly trace cannot express.
          leaf.dense = true;
          leaf.spec = nativeLeafData(leaf, table, manifest);
          if (leaf.spec.kind === "markers-dense" && target.ownerDocument) {
            leaf.spec.atlas = await _densePrepareAtlas(leaf.spec, target.ownerDocument, atlasBudget);
            assertNotAborted(settings.signal);
          }
          const pick = nativeDensePickTrace(leaf, table, manifest, pathIdentityMode);
          if (pick) traces.push(pick);
        } else {
          if (plan.paintSurface) {
            _nativeFail(leaf.node, "unified-leaf visible sparse marker trace", leaf.clip);
          }
          const trace = nativeMarkerTrace(leaf, table, manifest, pathIdentityMode);
          if (trace) {
            leaf.traceIndex = svgTraceCount;
            svgTraceCount += 1;
            traces.push(trace);
          }
        }
      } else {
        leaf.spec = nativeLeafData(leaf, tables[index], manifest);
        if (leaf.spec.image) {
          const image = new global.Image();
          image.src = leaf.spec.image.href;
          await image.decode();
          assertNotAborted(settings.signal);
        }
        if (pathIdentityMode && NATIVE_PATH_KINDS.has(leaf.kind)
            && leaf.layer.interactive && leaf.layer.interaction !== "none") {
          leaf.pathEntry = nativeInteractivePathEntry(leaf, tables[index]);
        }
        if (occluders.has(leaf)) {
          const indexGeometry = nativePathIndexGeometry(leaf);
          if (indexGeometry) leaf.occluder = { leaf, ...indexGeometry, paintOrder: leaf.order, strokeExtentPx: 0, occludes: true };
        }
      }
    }
    const layout = nativeSceneLayout(manifest, plan);
    // A new Plotly scene gets ownership of its wrapper back before react;
    // do not carry a prior dense clip snapshot into a sparse/unified plan.
    _nativeRestoreSubplotClip(target._starplotNativeState);
    target._starplotSelection?.destroy();
    _retireLegacyPresentation(target);
    target._starplotNativePlan = plan;
    await Plotly.react(target, traces, layout, {
      responsive: true, scrollZoom: true, doubleClick: "reset",
      displayModeBar: false, ...settings.config,
    });
    _installNativeDecorations(target, plan, Plotly);
    await afterFinalPaint();
    return target;
  }

  async function renderScene(target, source, options) {
    const settings = options || {};
    const Plotly = settings.Plotly || global.Plotly;
    if (!Plotly || typeof Plotly.react !== "function" || typeof Plotly.restyle !== "function" || typeof Plotly.relayout !== "function") {
      throw new Error("Plotly 3.x must be loaded before rendering a Starplot Scene");
    }
    if (!source || typeof source.loadManifest !== "function" || typeof source.loadLayer !== "function") {
      throw new Error("source must implement the SceneSource contract");
    }
    assertNotAborted(settings.signal);
    const scene = await source.loadManifest(settings.signal);
    assertNotAborted(settings.signal);
    if (scene.extensions?.business_metadata && !scene.extensions.native_display) throw new Error("business metadata requires the native marker renderer");
    if (scene.extensions?.business_metadata && (typeof global.StarplotScene.BaseSceneSource !== "function" || !(source instanceof global.StarplotScene.BaseSceneSource))) throw new Error("business metadata requires a validated built-in SceneSource");
    if (scene.extensions
        && Object.prototype.hasOwnProperty.call(scene.extensions, "native_display")) {
      return renderNativeScene(target, source, scene, settings, Plotly);
    }
    if (target && target._starplotNativePlan) {
      target._starplotSelection?.destroy();
      target._starplotNativePlan = null;
      if (typeof target._starplotNativeSync === "function") target._starplotNativeSync();
      if (target._starplotGridPick) _installGridPick(target, [], () => null);
    }
    const slots = [...scene.layers].sort((left, right) =>
      Number(left.zorder) - Number(right.zorder) || String(left.id).localeCompare(String(right.id)));
    const loadOrder = [...scene.layers].sort((left, right) =>
      Number(left.load_priority) - Number(right.load_priority)
      || Number(left.zorder) - Number(right.zorder)
      || String(left.id).localeCompare(String(right.id)));
    const loaded = await mapLayerCollections(loadOrder, settings.signal, async (layer) => {
      try {
        assertNotAborted(settings.signal);
        const table = await global.StarplotScene.collectLayerTable(
          source, layer, settings.request, settings.signal,
        );
        assertNotAborted(settings.signal);
        return { layer, table };
      } catch (error) {
        if (!layer.required && !(settings.signal && settings.signal.aborted)) {
          showLayerFailure(target, layer, error, () => renderScene(target, source, settings), true);
          return { layer, error };
        }
        if (!(settings.signal && settings.signal.aborted)) {
          showLayerFailure(target, layer, error, () => renderScene(target, source, settings), false);
        }
        return { layer, error, required: true };
      }
    });
    assertNotAborted(settings.signal);
    const tableCache = new Map(loaded.filter((item) => item.table).map((item) => [item.layer.id, item.table]));
    const requiredFailure = loaded.find((item) => item.required);
    const ellipseLayerIds = new Set(loaded.filter((item) => item.table
      && item.layer.kind === "scatter"
      && styleFor(item.layer, scene).symbol === "ellipse")
      .map((item) => item.layer.id));
    const mixedSvgZorderPlane = needsSvgZorderPlane(slots, ellipseLayerIds);
    const forceSvgTracePlane = mixedSvgZorderPlane || slots.some((layer) =>
      layer.kind === "polygon" && layer.coordinate_space === "data"
      && tableCache.has(layer.id) && polygonTableHasHoles(tableCache.get(layer.id)));
    const metrics = renderingMetrics(scene, tableCache, target);
    const shownLegendNames = new Set();
    const traces = new Map();
    const effectsById = new Map();
    for (const item of loaded) {
      if (!item.table) continue;
      const layerTraces = layerToPlotlyTraces(
        item.layer, item.table, scene,
        {
          ...metrics,
          forceSvgTracePlane,
          shownLegendNames,
        },
      );
      traces.set(item.layer.id, layerTraces);
      const effects = layoutEffects.get(layerTraces[0]);
      if (effects) effectsById.set(item.layer.id, effects);
    }
    normalizeSvgZorders(slots, traces, mixedSvgZorderPlane);
    const orderedEffects = slots.map((layer) => effectsById.get(layer.id)).filter(Boolean);
    const layout = sceneLayout(scene, metrics);
    layout.annotations = orderedEffects.flatMap((item) => item.annotations || []);
    layout.shapes = [...layout.shapes, ...orderedEffects.flatMap((item) => item.shapes || [])];
    const marginBottom = Math.max(0, ...orderedEffects.map((item) => Number(item.marginBottom || 0)));
    if (marginBottom) layout.margin = { ...metrics.margin, b: Math.max(Number(metrics.margin.b || 10), marginBottom) };
    const plotlyTraces = [
      ...slots.flatMap((layer) =>
        traces.get(layer.id) || [placeholder(layer, forceSvgTracePlane)]),
      ...magnitudeScaleTraces(scene, metrics),
    ];
    const legendLabels = (scene.viewport.legend_labels || []).map(escapePlotlyText);
    for (const trace of plotlyTraces) {
      const index = legendLabels.indexOf(trace.name);
      if (index >= 0) trace.legendrank = 100 + index;
    }
    const polygonShapeIndices = _polygonShapeIndices(layout, orderedEffects);
    const correctionState = {
      scene, slots, traces, plotlyTraces, layout, metrics,
      markerSources: new Map(slots.flatMap((layer) =>
        (traces.get(layer.id) || []).map((trace) => [trace, markerSourceByTrace.get(trace)]))
        .filter((entry) => entry[1])),
      textStrokes: _collectTextStrokes(layout, orderedEffects),
      polygonShapeIndices,
      scaleBaseline: {
        annotations: (layout.annotations || []).map((annotation) => ({
          ...annotation, font: { ...(annotation.font || {}) },
        })),
        lineWidths: plotlyTraces.map((trace) =>
          trace.line && typeof trace.line.width === "number"
            ? Number(trace.line.width)
            : null),
        markerLineWidths: plotlyTraces.map((trace) =>
          trace.marker && trace.marker.line
            && typeof trace.marker.line.width === "number"
            ? Number(trace.marker.line.width)
            : null),
        polygonShapeWidths: polygonShapeIndices.map((index) => {
          const shape = layout.shapes[index];
          return shape && shape.line && typeof shape.line.width === "number"
            ? Number(shape.line.width)
            : null;
        }),
        legendFontSize: layout.legend && layout.legend.font
          ? Number(layout.legend.font.size) : null,
        legendTitleFontSize: layout.legend && layout.legend.title
          && layout.legend.title.font
          ? Number(layout.legend.title.font.size) : null,
        legendGroupTitleFontSize: layout.legend && layout.legend.grouptitlefont
          ? Number(layout.legend.grouptitlefont.size) : null,
      },
    };
    await Plotly.react(target, plotlyTraces, layout,
      { responsive: true, ...settings.config });
    const gridEntries = [];
    for (const trace of plotlyTraces) {
      const entry = gridEntryByTrace.get(trace);
      if (entry) gridEntries.push(entry);
    }
    // The legacy path has no data-bound clip; identity still respects the
    // live axis transforms through the same bounded pick grid.
    _installGridPick(target, gridEntries, () => {
      const full = target._fullLayout;
      return full && full.xaxis && full.yaxis
        ? { xaxis: full.xaxis, yaxis: full.yaxis, clipPoints: null }
        : null;
    });
    _ensureDrawHandler(target, correctionState);
    // Plotly calibrates the axes domain to keep scaleanchor axes square inside
    // the (possibly non-square) container.  The initial renderingMetrics used
    // the container width as a proxy for the axes width, which overestimates
    // the real axes width for circular projections.  Recompute the scale from
    // the actual axes domain and restyle when the correction is significant.
    // This also runs on window resize (see _applyScaleCorrection).
    await _applyScaleCorrection(target, correctionState, Plotly);
    _applyRecordedMarkerPaths(target);
    _applyEllipseMarkerTransforms(target);
    _applyRecordedLegendLayout(target, scene, correctionState);
    // Debounced resize re-correction.  Plotly's responsive:true only resizes
    // the canvas; it does not recompute font/marker/stroke scales.
    _ensureResizeHandler(target, correctionState, Plotly);
    if (target && typeof target.querySelectorAll === "function") {
      _applyAnnotationStrokes(target, correctionState);
    }
    await afterFinalPaint();
    if (requiredFailure) throw requiredFailure.error;
    return target;
  }

  global.StarplotScene = Object.assign(global.StarplotScene || {}, {
    layerToPlotlyTrace,
    layerToPlotlyTraces,
    layerToPlotlyLayoutEffects(trace) { return layoutEffects.get(trace) || {}; },
    renderScene,
    traceTypeForLayer,
    escapePlotlyText,
    // Exposed for unit testing
    _actualAxesSize,
    _collectTextStrokes,
    _polygonShapeIndices,
    _applyScaleCorrection,
    _applyAnnotationStrokes,
    _applyEllipseMarkerTransforms,
    _applyLegendSymbolScale,
    _applyRecordedLegendLayout,
    _applyRecordedMarkerPaths,
    _ensureDrawHandler,
    magnitudeScaleTraces,
    // Bounded native-display renderer
    NATIVE_HTML_MAX_MARKER_ROWS,
    NATIVE_DENSE_PATH_CHUNK,
    NATIVE_MAX_DENSE_PATHS,
    nativePickRadius,
    NATIVE_MAX_IDENTITY_ROWS,
    NATIVE_MAX_INTERACTIVE_PATH_LEAVES,
    _countNativeInteractivePathBudget,
    _gridPickIndex,
    _gridPickHit,
    _gridPickPoint,
    _installGridPick,
    preflightNativeManifest,
    renderNativeScene,
    nativeSceneLayout,
    nativeMarkerTrace,
    nativeDensePickTrace,
    nativeLeafData,
    nativeInteractivePathEntry,
    nativePathIndexGeometry,
    nativePathIndex,
    nativePathData,
    nativeLocalizePaint,
    nativeCssColor,
    nativeClipGeometry,
    nativePointHidden,
    _denseMarkerPlan,
    _denseAtlasLayout,
    _denseAtlasCompose,
    _installNativeDecorations,
  });
})(typeof window !== "undefined" ? window : globalThis);
