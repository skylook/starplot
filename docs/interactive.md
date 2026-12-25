# Interactive Plots with Plotly

[Open all 25 interactive examples](gallery.md){ .md-button .md-button--primary }

Starplot's interactive classes retain the standard plot classes' drawing API. They record the same finalized geometry, so `export()` keeps producing identical SVG/PNG files. They also offer an interactive HTML export with zoom, pan, and hover powered by [Plotly](https://plotly.com/javascript/), subject to the rendering and interaction limits below.

## Installation

These instructions target the Skylook fork of Starplot 0.23.1. Clone the fork and install its `interactive` extra, which includes Plotly for Python:

```
git clone https://github.com/skylook/starplot.git
cd starplot
python -m pip install ".[interactive]"
```

Exporting with `library_mode="directory"` or `"inline"` uses the vendored Plotly.js and Apache Arrow bundles that ship with Starplot, without fetching those libraries from the internet. Scene data is configured independently: remote data still needs its host, and external data must be served over HTTP(S). For a single self-contained offline HTML file, use both `data_mode="inline"` and `library_mode="inline"`. `library_mode="cdn"` (the default for external data) loads pinned Plotly.js/Arrow releases from jsDelivr when the page is opened.

## Converting an existing plot

For supported scenes, the conversion needs only a plot-class swap and an HTML export call:

```python hl_lines="2 8 14"
from starplot import MapPlot, Miller, _
from starplot.interactive import InteractiveMapPlot  # (1)
from starplot.styles import PlotStyle, extensions

style = PlotStyle().extend(extensions.BLUE_DARK, extensions.MAP)

p = InteractiveMapPlot(                              # (2)
    projection=Miller(),
    ra_min=60, ra_max=120, dec_min=-10, dec_max=30,
    style=style,
)
p.stars(where=[_.magnitude < 8])
p.constellations()

p.export("chart.png")        # native SVG/PNG — unchanged
p.export_html("chart.html")  # interactive HTML
```

1. Import the `Interactive*` variant of the plot class.
2. Construct it exactly like the original class.

Every interactive twin shares its base class's full API: `InteractiveMapPlot`, `InteractiveZenithPlot`, `InteractiveHorizonPlot`, `InteractiveOpticPlot`, and `InteractiveGalaxyPlot`.

Sharing the drawing API does not mean every scene is accepted by both exporters or that every drawn element has object identity. For an optic created through an object's `create_optic()` factory, also pass `plot_class=InteractiveOpticPlot`; swapping a directly constructed plot class alone does not change that factory's default.

For an object's `create_map()` factory, pass `plot_class=InteractiveMapPlot`. Both factories default to native rendering. For conversions of the official scripts, see `examples/interactive/`.

## Migrating from the Matplotlib-based fork

This version uses the 0.23.1 native SVG canvas, not the older Matplotlib
recorder. Import the five interactive plot classes directly instead of
subclassing `RecordingMixin`. Remove the old export-time `width`, `height`
and `transparent` arguments. Set the plot resolution and background style
before drawing. Use `export_html()` for full interactive output; `to_plotly()`
supports only the fixed-viewport subset described below. For local viewing
use `starplot serve chart.scene` rather than calling `cli.main(argv)`.
Keep one matching HTML page per bundle, with the same stem. Avoid colons
in filenames: browsers interpret them as URL scheme separators.

## What's interactive

- **Zoom / pan / reset** — scroll to zoom, drag the plot area to pan, and double-click to reset. The default export hides Plotly's mode bar.
- **Hover / click identity** — supported catalog drawing calls record object metadata. Stars, DSOs, planets, the Sun and the Moon retain their identities in marker-sized and supported true-size geometry, including Moon phase paths, subject to the limits below. Custom geometry can carry explicit identity metadata (for example, the ISS sample's catalog number and observation time). Labels or geometry alone do not create identity, and decorative legend symbols have none.
- **Resize** — the export pins `layout.width`/`layout.height` to the figure's declared size (`autosize: false`), so the plot keeps its declared dimensions under container or viewport changes; it does not stretch to fill a smaller container. Scale corrections for markers, strokes, and labels re-run on every relayout (zoom, pan, reset).

Hold Shift and drag a box, or Alt (Option) and drag a lasso, to select interactive marker centers. Listen for `plotly_selected` on the chart. Each point pairs `starplotFields` with `customdata` and reports its layer's original `starplotSourceRow`. Escape clears the selection, as does navigation. Polygon identities support hover and click only.

The first catalog component keeps `hip:69673`, for example; its companion uses `hip:69673:component:2`. Component numbers follow the full catalog's CCDM, Tycho and primary key order before filtering. They are not physical component labels. Stars without HIP use a catalog-local `star:<pk>` ID.

For custom markers, pass `metadata={"object_id": "my-object", "name": "My object"}` to record HTML identity. Recognized fields are `name`, `magnitude`, `type`, `object_id`, `ra`, `dec`, `bayer`, `constellation`, and `dso_type`; unsupported keys are not transported. Other recognized fields can provide hover without a detail ID. A generic `designation` field is not supported. The official ISS example does not attach identity to each trajectory sample; add an explicit ID containing the NORAD number and timestamp for that behavior.

The optic image example uses `image()` to align a photograph with the sky. HTML keeps the projected PNG overlay separate from the interactive stars. You can include up to four overlays, each at most 10,000,000 PNG bytes, 16,777,216 pixels and 8192 pixels on either axis. The standard Figure exporter does not support these overlays.

## Export modes

`export_html()` takes two independent mode switches:

```python
p.export_html(
    "chart.html",
    data_mode="external",      # "external" | "inline" | "remote"
    library_mode="directory",  # "directory" | "inline" | "cdn"
)
```

| `data_mode` | Scene data lives |
|---|---|
| `"external"` (default) | In a sibling `chart.scene/` bundle of Apache Arrow streams + `manifest.json`, fetched over HTTP(S) — serve it, don't open it as a `file://` page |
| `"inline"` | Embedded in the HTML as base64 — no separate scene-data fetch, roughly 33% larger than the raw payload; library loading is configured separately |
| `"remote"` | Referenced by an absolute HTTP(S) `data_url` you host yourself; use HTTPS for deployed pages |

| `library_mode` | Plotly.js + Arrow libraries |
|---|---|
| `"cdn"` (default for external/remote) | Pinned jsDelivr URLs with SRI integrity hashes — needs network when opened |
| `"directory"` | Copied into `chart.scene/assets/` beside the bundle — offline-capable, requires `data_mode="external"` |
| `"inline"` (default for inline) | Embedded in the HTML — no separate library fetch; offline use also requires locally available scene data |

For libraries, `"directory"` keeps them in sibling assets, `"inline"` embeds them in each HTML file, and `"cdn"` requires connectivity at view time. Independently, inline scene data adds base64 overhead. External data with directory libraries can run without internet access when served by a local HTTP server; remote scene data still requires access to its host regardless of library mode.

Scene transport preserves compiled rows and identity columns, subject to the
interaction limits below. Repeated `size`
and `opacity` values may use lossless Float32 Arrow dictionaries when that
reduces the payload; no style binning or precision reduction is applied.
Such bundles declare `minimum_loader_version="1.2"` and require the matching
Starplot loader. The current loader also accepts older plain-column 1.0/1.1
bundles. High-cardinality or otherwise unsuitable columns remain plain Float32.

### Serving an external bundle

External-mode exports fetch their Arrow layers over HTTP, so they must be served, not opened as `file://` pages:

```
starplot serve chart.scene --port 8000
```

External/directory HTML automatically uses a compact static bundle when
at least 512 distinct eligible small-layer URIs would otherwise be fetched.
You can also explicitly enable or disable packing:

```python
p.export_html("chart.html", data_mode="external", library_mode="directory",
              pack_small_layers=True)
```

The generated HTML uses one sidecar for layers of up to 4 KiB when there are
at least 32 qualifying layers and they total at most 4 MiB. Explicit
`pack_small_layers=True` removes only the automatic 512-URI threshold.
Larger layers
remain independent files. The loader still validates each original Arrow
stream. Packing reduces HTTP request overhead rather than reducing the
original Arrow data. It is particularly useful for detailed charts with
many separately recorded labels and line segments. Serve the HTML and
bundle together: packed layer URIs do not have
individual files. Set `pack_small_layers=False` for consumers that read the
manifest and publish its layer files separately. Inline, remote, and API
delivery retain their existing formats; external/CDN and external/inline
also keep loose files unless packing is explicitly requested.

For a large interactive chart, compare the first load with a reload in the
same browser context. Count the HTML **and** the requested assets, manifest
and layer bytes. HTML size alone excludes most of an external export.
Check hover and click against a known object after panning and zooming:
a visible plot does not by itself establish that the intended layer can
answer a pick. If distributing an offline folder, test it over local HTTP
with internet access disabled, including a fresh browser profile.

An external re-export replaces a recognized generated bundle, not an
unrelated directory or a bundle containing extra user files. Writers targeting
the same bundle cannot publish concurrently. If publication fails, Starplot
restores the preceding bundle when possible; if restoration fails, the error
identifies the retained recovery directory. HTML and bundle are two separate
filesystem paths, so do not update an actively served chart expecting an atomic
switch for readers. Following a crash, inspect any `.scene.rollback.*` directory
and restore the previous bundle if needed before removing the corresponding
`.scene.publish.lock` directory. Only remove the lock after confirming no writer
is active.

Passing a `*.scene` bundle opens its matching sibling HTML page and serves **only that page and files inside that bundle**; other files in the parent directory and directory listings return 404. Restricted bundle serving currently requires POSIX no-follow directory opens; on platforms without them, it raises `NotImplementedError`. Passing a directory explicitly serves the whole directory, so use a dedicated directory before binding to a network interface. Path traversal and symlink escapes are rejected in restricted bundle mode. The server emits `application/vnd.apache.arrow.stream` for layers and sets cache headers appropriately: `manifest.json` is never cached, while content-hashed `layer-*.arrow` payloads are immutable. Pass `--no-open` to skip opening a browser, or `--host`/`--port` to change the bind.

For applications using the framework-neutral `SceneProvider`, filtered viewport
responses reuse their immutable Arrow bytes and corresponding ETag together.
Repeated requests and matching conditional GETs reuse the bounded viewport cache;
they do not hash the cached payload again. Eviction remains bounded by the
configured payload byte budget, and conditional requests retain their original
304 response semantics.

## `to_plotly()` vs `export_html()`

`to_plotly()` returns a real `plotly.graph_objects.Figure` for embedding in notebooks, dashboards, or `fig.write_html()` pipelines:

```python
fig = p.to_plotly()
fig.show()
```

This is a deliberately **bounded** path: a Plotly Figure does not include Starplot's HTML leaf-rendering or spatial-picking runtime. Text, arbitrary clip silhouettes, leaf-only marker batches, and subpixel markers in dense batches are among the unsupported cases; these raise `NotImplementedError`. Unclipped primitives not recognized as proven Figure backgrounds/bounds are also refused, including some default axes borders. A successfully exported HTML scene therefore need not have a Figure equivalent. `export_html()` supports a broader native-display subset, but is not universal: for example, it refuses multiple distinct clip regions and unsupported gradient strokes. Known unsupported scenes fail during preflight.

| | `to_plotly()` | `export_html()` |
|---|---|---|
| Output | `go.Figure` | HTML file / bundle |
| Feature coverage | Bounded subset; fails closed | Broader native subset; fails closed on unsupported scenes |
| Interactive | Hover on supported painted marker batches carrying metadata; fixed viewport (no pan/zoom). HTML-only pick carriers are not included. | Pan/zoom and hover/click identity where recorded and within the limits below |

The public `to_plotly()` renderer fixes both axis ranges and disables dragging: its native geometry is compiled for one viewport. Preserve the compiled Figure dimensions rather than treating it as a navigable or responsive scene. Use `export_html()` for the interactive browser view.

Scalar markers and custom-symbol batches may use separate HTML-only pick carriers. A successfully created Figure does not imply that those carriers or true-size DSO or celestial path identities were reproduced. Interactive polygon path identity is supported by the HTML renderer, not the bounded standard Figure renderer; use `export_html()` for such paths.

## Interaction limits

- Large marker batches use typed columns and bounded rendering strategies. Preflight rejects known over-budget plans, including dense paint plans requiring more than 65,536 paths. The browser recomputes scale-dependent plans during navigation, so a later view can also reach a runtime rendering limit.
- Moderate fields of translucent, stroked circular markers can use individual SVG circles within a scene-wide row budget to preserve faint-star coverage. They still use the same interactive identity grid; larger catalogs retain the bounded dense renderer.
- Sparse native marker batches of at most 1,000 rows use Plotly's pick surface and per-row labels. Dense leaf-painted batches, dashed basic-shape batches and pick-only carriers use a shared spatial grid even below that count. The grid resolves retained source rows from typed columns without per-row hover payload objects; its labels use field names and values. This is geometric marker picking, not a test of individual painted pixels.
- Spatial indexes warm in bounded tasks rather than one blocking build. Before an index is complete, hover and click use an exact scan of retained rows, preserving identity without finishing the index inside an input handler. This pending-index fallback is O(rows), so large layers can still have higher input latency during warming; completed indexes query only the relevant grid cells.
- Identity metadata is retained for layers with fewer than **4,000,000 rows** (`NATIVE_MAX_IDENTITY_ROWS`). At or above that cap the compiler suppresses the layer's metadata outright and emits a `UserWarning`; those points still paint but do not hover or click.
- The public `to_plotly()` path materializes per-row `customdata` and hover text for every retained interactive row; it does not apply the legacy adapter's 100k rich-label cap. This can be expensive for large scenes. Prefer `export_html()` and its typed-column spatial pick grid for catalog-scale charts.
- Very dense marker fields may rasterize subpixel dots with slightly different coverage than the SVG export; data is never dropped. Dense batches normally paint through order-exact chunks: rows only share a compound `<path>` when no painted-extent overlap could expose the batching, preserving source draw order, per-row alpha compositing, stroke rings, and per-glyph gradient bounds. For eligible large, flat-color stroked circle batches, the HTML renderer can instead composite bounded raster samples of native SVG circles in original row order within the same clipped SVG layer. This redraws from the full typed columns on navigation and does not change the geometric pick index. Unsupported styles, device scaling, or resource limits retain the vector renderer. Circle radii are rounded at the native batch's source-pixel `precision` before mapping through the current axis scale, matching the SVG export's rounding rather than quantizing in data space. Marker diameters remain fixed in screen pixels during zoom. For static image output use Starplot's native `export()`; Plotly's own image serialization is not guaranteed to include the embedded canvas.
- Native HTML labels follow the outlined glyph layout used by Starplot's native PNG rendering: integral font sizes, unkerned individual glyph advances, preserved spaces, and fixed line spacing. When the exact local DejaVu Serif regular face is delivered, its native SVG text uses `text-rendering: geometricPrecision` to better preserve outlined-glyph coverage without changing the font, weight, fill, or opacity. Other bundled faces and ordinary Plotly text retain their existing rendering. SVG exports still honor Starplot's original SVG text settings; exact anti-aliasing and browser text shaping can differ from outlined paths.
- Marker grid picking uses circle/square footprints with stroke-width allowance and pointer tolerance, and respects the data clip. Public complex symbols use a circle-shaped identity carrier rather than an exact symbol silhouette; transparent holes and dash gaps are not individually tested for paint coverage.
- True-size DSO path picking uses a bounded candidate index followed by the browser's SVG fill/stroke hit tests, with paint visibility and clip checks. MultiPolygon parts share the object's catalog ID. The compiler suppresses identity, warns, and still paints any individual layer with at least 4,000,000 rows. For the remaining identity-bearing path leaves, HTML preflight refuses scenes with more than 65,536 leaves or more than 4,000,000 aggregate vertex rows. Path callbacks need not have a Plotly trace/point index: `-1` means there is no corresponding trace row, not that object identity is missing.

## Native HTML support matrix

`export_html()` checks the compiled native display against the supported subset before writing artifacts. Known unsupported features raise `NotImplementedError` naming the node, layer, and clip. The table distinguishes native Scene-node restrictions from public drawing calls: public methods can convert symbols into supported paint leaves plus a separate identity carrier. Python/browser parity checks are maintained in `tests/test_interactive/test_native_html.py` and `web/tests/native-render.test.mjs`; they are structural checks, not universal visual acceptance.

| Feature | Behavior |
|---|---|
| Circle/square marker batches | Supported — sparse batches become Plotly traces; dense batches preserve source draw order through vector chunks or the bounded native-circle raster compositor |
| Public complex symbols (`star`, `plus`, `ellipse`, `satellite`, `circle_cross`, …) | Paint through native leaves at fixed screen-pixel dimensions during navigation, including compound child offsets. Supplied supported metadata uses a separate pick carrier. Other scene restrictions still apply. |
| Direct native marker nodes other than circle/square | Refused — `compound/unsupported symbol`; public symbol conversion normally avoids these nodes |
| Dashed scalar markers and complex-symbol leaf paint | Supported through native leaves, subject to the other scene limits |
| Dashed circle/square batches in the data plane | Native basic-shape paint plus grid picking; original butt/round/square caps supported. Budget: visible rows plus wrapper and referenced gradient-definition overhead must not exceed 65,536. This does not extend `to_plotly()` support. |
| Non-miter joins on direct native marker batches | Refused — `marker stroke join`; non-miter join is not an original `MarkerStyle` option |
| Marker batches forcing >65,536 paint chunks | Refused — `marker paint chunks`; pathological overlap graphs would swamp the DOM |
| Flat paints (`#rgb[a]`, `rgb()`, `rgba()`, bounded CSS names) | Supported |
| Alpha inside `rgb(...)` or a 3-arg `rgba(...)` | Refused — alpha must pair with the `rgba()` spelling |
| `url(#…)` gradient fills on leaf elements | Supported when the reference resolves to a native gradient definition; anything else is refused |
| Gradient fills on sparse data-plane marker traces | Refused — traces take flat paints. Public gradient-filled batches automatically use leaf paint, even when small, with per-glyph `objectBoundingBox` bounds. |
| One clip silhouette shared by every clipped leaf | Supported — arbitrary polygon |
| Multiple distinct clip regions | Refused — one clip id per scene |
| Nested differing clips, or one clip id folding to different silhouettes | Refused — would clip the wrong region |
| `rotate(angle, cx, cy)` on supported native leaves/groups | Supported when descendants retain supported paint semantics, including native complex-symbol groups |
| Rotated square marker batches or rotated `<svg>` viewports | Refused — not equivalent to supported rotated native leaf geometry |
| Scaled or skewed transforms | Refused |
| Isolated `<svg>` group opacity | Refused — traces cannot join SVG opacity groups |
| Interactive markers on the paper plane | Refused — ordinary public markers use the clipped data plane; paper decorations such as legend symbols have no identity |
| Interaction requested on other non-marker layers | Refused except for supported data-plane polygon paths carrying one object identity per leaf |
| Paper background painted after an axes background | Refused — background fold order must match z-order |
| A clipped leaf painted after unclipped paper content | Refused — paint planes must not interleave |
| Viewport with `source_axes_width` ≠ `target_axes_width` | Refused — rescaled viewports cannot render exactly |
| Nested `<svg>` viewport not matching the axes bounds | Refused |
| Negative stroke width, negative marker diameter, palette index out of range | Refused — invalid geometry data |
| Missing marker columns (`size`, `color_index`, `opacity`) | Refused |
| A layer whose clip/style disagrees with its leaf node | Refused — scenes must be self-consistent |

The listed unsupported combinations are rejected explicitly. Passing preflight establishes supported structure, not universal pixel equality; the rendering and interaction limits above still apply.

## Internal native text attachment

An internal finalized `Composition` may explicitly select
`native_paint_surface="unified-leaf"` before `compile_composition()`. This emits
native descriptor version 3 (loader 1.4), or version 4 when fixed marker
anchors are present, and paints admitted vector leaves in
source order on one figure-screen host, including interleaved clipped data,
fixed content and attached text within isolated opacity groups. The default
remains unchanged. This mode refuses visible sparse Plotly marker traces,
interactive paths and the standard Figure route; it does not add a public
Canvas option or establish complete Skytools, example or performance support.

Native HTML supports an explicit internal typed `Text.data_anchor=(x, y)` for
one unclipped, noninteractive SVG-pixel text row under translation-only
ancestors. Its data anchor follows navigation while its original origin-to-anchor
pixel offset and glyph size remain screen-fixed, including figure resize.
This does not change ordinary fixed-paper text, clipped text, or static SVG.
Attached text uses native descriptor version 2 and requires loader 1.3; older
loaders refuse it. Rotated/scaled/skewed or clipped attachments and the standard
Plotly Figure route refuse explicitly. Existing paint-order restrictions still
apply; this is not a public Cartesian Canvas or complete Skytools adapter.

Native path/dense-leaf navigation uses the pinned Plotly linear axes' private
`_m`/`_b` coefficients: `l2p` rounds to two decimal pixels, so subtracting its
values would amplify rounding across source-pixel coordinates. Native pick
broadphase scales use those same exact coefficients; final per-point picking
still uses Plotly's converters. Nonlinear, degenerate, nonfinite or range-break
axes refuse explicitly. Bundle upgrades must revalidate this private contract
with fractional zoom/pan, reversed axes, fixed-size dense glyphs and real picks.

For public marker symbols represented by native paths or compound leaves, the
recorder stores the original marker's explicit world anchor. Native descriptor
version 4 (loader 1.7) keeps all child geometry screen-fixed around that anchor
while retaining data-plane clipping, paint order and identity carriers. True-size
celestial objects and ordinary data polygons continue to scale with the axes.
This feature is available through `export_html()`; the standard Figure adapter
refuses fixed-anchor descriptors rather than changing their geometry.

## Internal typed business metadata

An internal `DeferredMarkerBatch` can explicitly opt in with a frozen
`BusinessMetadataSchema`. Every row must contain exactly its declared fields.
Supported values are finite Float64 numbers, JavaScript-safe integers
(Int64 on wire), strings, booleans, explicit nullable scalar values, and at
most one fixed-key boolean map. Schemas have at most 32 fields and 32 map
keys; identifiers exclude geometry and prototype names, and strings retain
the existing 64 KiB bound. Lists, arbitrary objects, nested maps, unsafe
integers, NaN/infinity, undeclared fields and absent nullable keys refuse.

This opt-in preserves zero, `None`, false and empty string distinctly through
normal compile, typed Arrow validity/Struct buffers, provider subsets and the
native marker event paths. `point.customdata` contains original raw values in
`layer.hover_fields` order; boolean maps are detached, frozen plain objects
(including retained small-trace callback rows). Tooltip text is escaped
separately and is never a raw HTML channel.
Only validated built-in SceneSources and native marker HTML are admitted;
the legacy nonnative renderer and custom unvalidated SceneSources refuse.
Python standard Figure entry points also refuse opted metadata before Figure
or trace construction; this does not newly admit Struct callbacks in Figures.

The hash-bound `extensions.business_metadata` version 1 requires loader 1.5
without changing the native display descriptor version. Old loaders refuse
before loading Arrow. With no explicit schema, existing metadata handling,
minimum loader floors, Scene manifests and Arrow bytes remain unchanged.
This is an internal bounded contract, not generic JSON metadata support or
complete full-map visual/performance acceptance.
