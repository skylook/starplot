"""P2b3a bounded native Plotly-HTML slice: export/preflight contract tests.

This is not the full interactive renderer acceptance suite.  It pins the
Python-side gate: supported sparse circle/square marker scenes export an HTML
artifact carrying the native descriptor, and every unsupported native feature
still refuses before any file or bundle is written.
"""

import json
import re
from dataclasses import replace

import numpy as np
import pytest

from starplot.interactive.canvas import DeferredMarkerBatch, RecordingCanvas
from starplot.interactive.scene import ColumnarData, CoordinateSpace, InteractionPolicy
from starplot.interactive.web_export import export_scene_html
from starplot.svg.elements import Ellipse, Group, Polygon, Text
from tests.test_interactive.test_canvas_bridge import canvas


def native_html_scene(
    sizes=(4.0,),
    *,
    symbol="circle",
    attrs=None,
    keep_border=True,
    colors=None,
    xs=None,
    ys=None,
):
    """A native scene: paper/axes backgrounds, one marker batch, axes border."""
    target = canvas(RecordingCanvas)
    target.layout.axes.elements = []
    if not keep_border:
        target.style = target.style.extend({"axes": {"border": None}})
        target.layout.axes_border.elements = []
    count = len(sizes)
    target.layout.axes.elements.append(
        (
            1,
            DeferredMarkerBatch(
                np.full(count, -1.0) if xs is None else np.asarray(xs, dtype=float),
                np.full(count, 50.0) if ys is None else np.asarray(ys, dtype=float),
                list(sizes),
                ["red"] * count if colors is None else list(colors),
                np.ones(count),
                symbol,
                gid="native-stars",
                attrs=attrs or {"stroke": "none", "stroke-width": 0},
            ),
        )
    )
    return target, target.compile_scene()


def test_supported_sparse_markers_export_inline_html(tmp_path):
    _, scene = native_html_scene((0, 0.01, 0.25, 0.75, 1, 4))
    output = tmp_path / "native.html"
    result = export_scene_html(scene, output)
    assert output.exists()
    assert result.html_path == output
    assert b"native_display" in result.manifest_bytes
    # The bounded renderer advertises its contract on the wire.
    assert b'"minimum_loader_version":"1.1"' in result.manifest_bytes
    # The shared runtime can decode an explicit PNG image layer. The marker
    # scene itself must still contain no raster layer or embedded image URI.
    manifest = json.loads(result.manifest_bytes)
    assert all(layer["kind"] != "image" for layer in manifest["layers"])
    html = output.read_text()
    assert not re.search(r"data:image/[^;\s]+;base64,[A-Za-z0-9+/=]{16,}", html)


def test_public_true_size_dso_polygon_exports_identity_html(tmp_path, monkeypatch, request):
    """The public DSO polygon branch is admitted only by the native HTML path."""
    from shapely import Polygon

    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.plotters import dsos as dsos_module
    from tests.test_interactive.test_plots import _DsoResults, _true_size_dso_row

    monkeypatch.setattr(
        dsos_module,
        "load",
        lambda **kwargs: _DsoResults(
            [_true_size_dso_row(Polygon([(43, 3), (47, 3), (47, 7), (43, 7)]))]
        ),
    )
    plot = InteractiveMapPlot(
        projection=Miller(), ra_min=30, ra_max=60, dec_min=-10, dec_max=20,
        resolution=300,
    )
    request.addfinalizer(plot.ephemeris.close)
    plot.style.dso_galaxy.marker.stroke_width = 0
    plot.dsos(where_labels=False, legend_labels=None)
    scene = plot.compile_scene()

    output = tmp_path / "true-size-dso.html"
    export_scene_html(scene, output)
    assert output.exists()
    # HTML path identity does not widen the public static Figure subset. This
    # valid zero-stroke predecessor style passes line-cap/join validation and
    # reaches the dedicated path-specific refusal rather than an earlier gate.
    with pytest.raises(NotImplementedError, match="sparse path interaction"):
        plot.to_plotly()


def test_interactive_path_leaf_budget_exact_boundary_counts_repeated_instances():
    from types import SimpleNamespace

    from starplot.interactive.native_html import (
        NATIVE_MAX_INTERACTIVE_PATH_LEAVES,
        _count_interactive_path_budget,
    )

    node = {"id": "reused-node", "layer": "reused-layer", "source_id": "test"}
    layer = SimpleNamespace(data=SimpleNamespace(row_count=1))
    budget = [0, 0]
    # A linked leaf instance is counted each time it appears in the finalized
    # display list, even when it refers to the same immutable source layer.
    for _ in range(NATIVE_MAX_INTERACTIVE_PATH_LEAVES):
        _count_interactive_path_budget(node, layer, "clip", budget)
    assert budget == [NATIVE_MAX_INTERACTIVE_PATH_LEAVES,
                      NATIVE_MAX_INTERACTIVE_PATH_LEAVES]
    with pytest.raises(NotImplementedError, match="interactive path leaf budget"):
        _count_interactive_path_budget(node, layer, "clip", budget)

    from starplot.interactive.native_html import NATIVE_MAX_IDENTITY_ROWS

    row_budget = [0, 0]
    _count_interactive_path_budget(
        node, SimpleNamespace(data=SimpleNamespace(row_count=NATIVE_MAX_IDENTITY_ROWS)),
        "clip", row_budget,
    )
    assert row_budget == [1, NATIVE_MAX_IDENTITY_ROWS]
    with pytest.raises(NotImplementedError, match="interactive path identity row budget"):
        _count_interactive_path_budget(node, layer, "clip", row_budget)


def test_preflight_counts_repeated_path_instances_before_identity_scan(
    monkeypatch,
    request,
):
    from shapely import MultiPolygon, Polygon

    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot, native_html
    from starplot.plotters import dsos as dsos_module
    from tests.test_interactive.test_plots import _DsoResults, _true_size_dso_row

    monkeypatch.setattr(
        dsos_module,
        "load",
        lambda **kwargs: _DsoResults(
            [_true_size_dso_row(MultiPolygon([
                Polygon([(43, 3), (45, 3), (45, 5), (43, 5)]),
                Polygon([(45, 5), (47, 5), (47, 7), (45, 7)]),
            ]))]
        ),
    )
    plot = InteractiveMapPlot(
        projection=Miller(), ra_min=30, ra_max=60, dec_min=-10, dec_max=20,
        resolution=300,
    )
    request.addfinalizer(plot.ephemeris.close)
    plot.style.dso_galaxy.marker.stroke_width = 0
    plot.dsos(where_labels=False, legend_labels=None)
    scene = plot.compile_scene()

    native_display = dict(scene.native_display)
    native_nodes = list(native_display["nodes"])
    layers = {layer.id: layer for layer in scene.layers}
    path_indices = [
        index for index, node in enumerate(native_nodes)
        if node["kind"] == "polygon" and node["layer"] is not None
        and layers[node["layer"]].interaction.value == "hover-and-detail"
    ]
    assert len(path_indices) == 2

    assert native_html.NATIVE_MAX_INTERACTIVE_PATH_LEAVES == 65_536
    monkeypatch.setattr(native_html, "NATIVE_MAX_INTERACTIVE_PATH_LEAVES", 1)

    def identity_scan_must_not_start(*_args, **_kwargs):
        raise AssertionError("path budget must precede identity scans")

    monkeypatch.setattr(
        native_html, "_validate_interactive_path_identity", identity_scan_must_not_start
    )
    with pytest.raises(NotImplementedError, match="interactive path leaf budget"):
        native_html.preflight_native_html(scene)


def test_public_true_size_dso_path_row_budget_refuses_before_artifact(tmp_path, monkeypatch, request):
    from shapely import Polygon

    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot, native_html
    from starplot.plotters import dsos as dsos_module
    from tests.test_interactive.test_plots import _DsoResults, _true_size_dso_row

    monkeypatch.setattr(
        dsos_module,
        "load",
        lambda **kwargs: _DsoResults(
            [_true_size_dso_row(Polygon([(43, 3), (47, 3), (47, 7), (43, 7)]))]
        ),
    )
    plot = InteractiveMapPlot(
        projection=Miller(), ra_min=30, ra_max=60, dec_min=-10, dec_max=20,
        resolution=300,
    )
    request.addfinalizer(plot.ephemeris.close)
    plot.dsos(where_labels=False, legend_labels=None)
    scene = plot.compile_scene()
    monkeypatch.setattr(native_html, "NATIVE_MAX_IDENTITY_ROWS", 3)

    def identity_scan_must_not_start(*_args, **_kwargs):
        raise AssertionError("aggregate budget must precede row identity scans")

    monkeypatch.setattr(native_html, "_validate_interactive_path_identity", identity_scan_must_not_start)

    output = tmp_path / "refused-dso.html"
    with pytest.raises(NotImplementedError, match="interactive path identity row budget"):
        export_scene_html(scene, output)
    assert not output.exists()


def test_interactive_path_identity_refuses_non_string_arrow_object_id():
    from types import SimpleNamespace

    from starplot.interactive.native_html import _validate_interactive_path_identity

    layer = SimpleNamespace(
        space=CoordinateSpace.DATA,
        hover_fields=("object_id",),
        data=SimpleNamespace(
            columns={"object_id": np.asarray([17, 17, 17])}, row_count=3,
        ),
    )
    with pytest.raises(NotImplementedError, match="invalid object identity"):
        _validate_interactive_path_identity(
            {"id": "numeric-id", "layer": "generic", "source_id": "test"},
            layer,
            "axes-clip",
        )


def test_native_manifest_embeds_descriptor_nodes(tmp_path):
    _, scene = native_html_scene((4.0,))
    import json

    result = export_scene_html(scene, tmp_path / "native.html")
    manifest = json.loads(result.manifest_bytes)
    descriptor = manifest["extensions"]["native_display"]
    assert descriptor["version"] == 1
    kinds = [node["kind"] for node in descriptor["nodes"]]
    assert "markers" in kinds


def test_supported_scene_exports_external_bundle_and_remote(tmp_path):
    _, scene = native_html_scene((4.0,))
    external = export_scene_html(
        scene,
        tmp_path / "external.html",
        data_mode="external",
        library_mode="cdn",
    )
    bundle = external.bundle_path
    assert (bundle / "manifest.json").exists()
    layer_files = [p for p in bundle.iterdir() if p.suffix == ".arrow"]
    assert len(layer_files) == len(scene.layers)

    remote = export_scene_html(
        scene,
        tmp_path / "remote.html",
        data_mode="remote",
        data_url="https://example.test/charts/scene.json",
    )
    assert remote.bundle_path is None
    assert remote.html_path.exists()


@pytest.mark.parametrize(
    "feature", ["opacity-group-markers", "symbol", "css-attr", "transform"]
)
def test_unsupported_features_refuse_before_any_artifact(tmp_path, feature):
    target, _ = native_html_scene((4.0,))
    if feature == "opacity-group-markers":
        # A clipped marker batch cannot join an isolated SVG opacity group:
        # traces have no group-opacity channel, so this refuses rather than
        # painting un-grouped.
        child = target.layout.axes.elements[-1][1]
        target.layout.axes.elements[-1] = (
            1,
            Group(attrs={"opacity": 0.5}, children=[child]),
        )
    elif feature == "symbol":
        target, _ = native_html_scene((4.0,), symbol="star")
    elif feature == "css-attr":
        # Unknown CSS attributes are refused at walk time, before the
        # descriptor or any artifact exists.
        target.layout.axes.elements.append(
            (2, Text(x=10, y=10, text="baseline", attrs={"filter": "blur(1)"})),
        )
    else:
        batch = target.layout.axes.elements[-1][1]
        batch.attrs = {**batch.attrs, "transform": "scale(2, 2)"}
    if feature == "css-attr":
        with pytest.raises(NotImplementedError):
            target.compile_scene()
        return
    scene = target.compile_scene()
    for name, kwargs in [
        ("inline.html", {"data_mode": "inline"}),
        ("external.html", {"data_mode": "external", "library_mode": "cdn"}),
        (
            "remote.html",
            {"data_mode": "remote", "data_url": "https://example.test/m.json"},
        ),
    ]:
        with pytest.raises(NotImplementedError, match="native-display"):
            export_scene_html(scene, tmp_path / name, **kwargs)
    assert not list(tmp_path.iterdir())


def test_supported_multikind_scene_exports(tmp_path):
    """Text, a polygon leaf, and a non-rectangular clip all render natively."""
    target, _ = native_html_scene((4.0,))
    target.layout.axes.elements.extend(
        [
            (2, Text(x=30, y=20, text="label")),
            (
                2,
                Polygon(
                    points=[(10, 10), (30, 10), (20, 30)],
                    attrs={"fill": "red", "stroke": "none"},
                ),
            ),
        ]
    )
    # A triangular clip silhouette: not the axes bounds rectangle.
    target.background_element.points = [(0, 0), (80, 0), (40, 90), (0, 0)]
    scene = target.compile_scene()
    result = export_scene_html(scene, tmp_path / "multi.html")
    assert result.html_path.exists()
    manifest = result.manifest_bytes
    assert b'"kind":"text"' in manifest and b'"kind":"polygon"' in manifest


def test_rotated_anchor_transforms_export(tmp_path):
    """rotate(angle, x, y) folds into a flip*rotation matrix - accepted for the
    leaf kinds that still render it exactly (text and ellipse glyphs here)."""
    import json

    target, _ = native_html_scene((4.0,))
    target.layout.axes.elements.extend(
        [
            (
                2,
                Text(
                    x=30,
                    y=20,
                    text="label",
                    attrs={
                        "transform": "rotate(30, 30, 20)",
                        "font-size": 8,
                        "fill": "black",
                    },
                ),
            ),
            (
                3,
                Ellipse(
                    cx=40,
                    cy=50,
                    rx=8,
                    ry=4,
                    attrs={"transform": "rotate(-20, 40, 50)", "fill": "red"},
                ),
            ),
        ]
    )
    scene = target.compile_scene()
    display = scene.native_display
    rotated = {
        node["kind"]: node["matrix"]
        for node in display["nodes"]
        if node["kind"] in {"text", "ellipse"}
    }
    # flip*R(theta) = [[cos,-sin],[-sin,-cos]]: the anchors stay the wire
    # coordinates and only the angle rides the matrix.
    assert all(abs(m[0] + m[3]) < 1e-9 for m in rotated.values())
    result = export_scene_html(scene, tmp_path / "rotated.html")
    manifest = json.loads(result.manifest_bytes)
    kinds = {n["kind"] for n in manifest["extensions"]["native_display"]["nodes"]}
    assert {"text", "ellipse"} <= kinds


def test_rotated_square_marker_batch_refuses(tmp_path):
    """A rotated square batch would paint unrotated glyphs: refuse."""
    _, scene = native_html_scene(
        (4.0,),
        symbol="square",
        attrs={
            "stroke": "none",
            "stroke-width": 0,
            "transform": "rotate(30, 50, 50)",
        },
    )
    with pytest.raises(NotImplementedError, match="native-display"):
        export_scene_html(scene, tmp_path / "rotated-squares.html")


def test_dense_marker_batch_exports_over_sparse_ceiling(tmp_path):
    """Dense batches paint through the leaf plane: no row ceiling, only a
    bounded number of (size,color,opacity) style buckets."""
    from starplot.interactive.native_html import NATIVE_HTML_MAX_MARKER_ROWS

    rows = NATIVE_HTML_MAX_MARKER_ROWS + 500
    _, scene = native_html_scene(np.full(rows, 4.0))
    result = export_scene_html(scene, tmp_path / "dense.html")
    assert (tmp_path / "dense.html").exists()
    assert result.manifest_bytes


def test_dense_marker_batch_overlap_safe_rows_export_over_path_bound(tmp_path):
    """Same-style overlapping rows legally share one paint chunk: more
    visible rows than the DOM path bound still export when the order-exact
    plan keeps the chunk count inside it."""
    from starplot.interactive.native_html import NATIVE_MAX_DENSE_PATHS

    rows = NATIVE_MAX_DENSE_PATHS + 1
    _, scene = native_html_scene(np.full(rows, 4.0))
    result = export_scene_html(scene, tmp_path / "dense-chunks.html")
    assert (tmp_path / "dense-chunks.html").exists()
    assert result.manifest_bytes


def test_dense_marker_batch_refuses_runaway_paint_chunks(tmp_path):
    """Alternating colours over one point force a fresh chunk per row; past
    the DOM path bound the scene is pathological and must fail closed
    before any artifact is written."""
    from starplot.interactive.native_html import NATIVE_MAX_DENSE_PATHS

    rows = NATIVE_MAX_DENSE_PATHS + 1
    _, scene = native_html_scene(
        np.full(rows, 4.0),
        colors=["red" if r % 2 == 0 else "blue" for r in range(rows)],
    )
    with pytest.raises(
        NotImplementedError, match="native-display.*marker paint chunks"
    ):
        export_scene_html(scene, tmp_path / "dense-chunks.html")
    assert not list(tmp_path.iterdir())


def test_dense_marker_outline_paths_trigger_preflight_below_row_budget(
    tmp_path, monkeypatch
):
    import starplot.interactive.native_html as native

    monkeypatch.setattr(native, "NATIVE_MAX_DENSE_PATHS", 1500)
    _, scene = native_html_scene(
        np.full(1001, 4.0),
        attrs={"stroke": "rgba(255,0,0,0.5)", "stroke-width": 8},
    )
    with pytest.raises(
        NotImplementedError, match="native-display.*marker paint chunks"
    ):
        export_scene_html(scene, tmp_path / "dense-outline-budget.html")
    assert not list(tmp_path.iterdir())


def test_dense_paint_chunk_count_effective_alpha_and_fill_rule():
    """The dense planner's flat-union merge is only valid for opaque rows
    under a nonzero fill rule.  Paint-intrinsic alpha (rgba/hex-alpha),
    a zero opacity channel and inherited evenodd all force per-level
    chunks, and fully transparent rows emit no chunks at all - mirroring
    _denseMarkerPlan in the browser adapter."""
    import numpy as np

    from starplot.interactive.native_html import _dense_paint_chunk_count

    rows = 8
    base = dict(
        x=np.zeros(rows),
        y=np.zeros(rows),
        size=np.full(rows, 4.0),
        color_index=np.zeros(rows, dtype=np.int64),
        opacity=np.ones(rows),
        symbol="circle",
        attrs={"stroke": "none", "stroke-width": 0},
        sx=1.0,
        sy=1.0,
    )
    # Coincident opaque circles union into one chunk under nonzero.
    assert _dense_paint_chunk_count(**base, palette=["#ff0000"]) == 1
    # Intrinsic paint alpha: rgba() and alpha-bearing hex never merge.
    for paint in ("rgba(255,0,0,0.5)", "#ff000080", "#f008", "transparent"):
        expected = 0 if paint == "transparent" else rows
        assert _dense_paint_chunk_count(**base, palette=[paint]) == expected, paint
    # Zero fill-opacity / zero opacity column paint nothing: no chunks.
    assert (
        _dense_paint_chunk_count(
            **{**base, "attrs": {"stroke": "none", "fill-opacity": 0}},
            palette=["#ff0000"],
        )
        == 0
    )
    assert (
        _dense_paint_chunk_count(
            **{**base, "opacity": np.zeros(rows)}, palette=["#ff0000"]
        )
        == 0
    )
    # Leaf fill-opacity applies to rows whose opacity column carries the
    # default 1: translucent leaf paint forces per-level chunks too.
    assert (
        _dense_paint_chunk_count(
            **{**base, "attrs": {"stroke": "none", "fill-opacity": 0.5}},
            palette=["#ff0000"],
        )
        == rows
    )
    # Inherited evenodd: coincident subpaths would cancel inside a shared
    # path, so opaque rows chunk per level instead of unioning.
    assert (
        _dense_paint_chunk_count(
            **{**base, "attrs": {"stroke": "none", "fill-rule": "evenodd"}},
            palette=["#ff0000"],
        )
        == rows
    )
    # Non-overlapping evenodd rows still share chunks: disjoint subpaths
    # never cancel, so far-apart rows merge exactly like nonzero.
    spread = {**base, "x": np.arange(rows, dtype=float) * 100.0}
    assert (
        _dense_paint_chunk_count(
            **{**spread, "attrs": {"stroke": "none", "fill-rule": "evenodd"}},
            palette=["#ff0000"],
        )
        == 1
    )


def test_dense_zero_opacity_exports_and_past_bound_refuses(tmp_path):
    """A fully transparent dense batch paints nothing: both sides must
    agree it emits zero chunks, so export succeeds instead of disagreeing
    at render time.  The same row count with a translucent paint refuses
    closed because its per-level plan exceeds the chunk bound."""
    from starplot.interactive.native_html import NATIVE_MAX_DENSE_PATHS

    rows = NATIVE_MAX_DENSE_PATHS + 1
    _, scene = native_html_scene(
        np.full(rows, 4.0),
        attrs={"stroke": "none", "stroke-width": 0, "fill-opacity": 0},
    )
    result = export_scene_html(scene, tmp_path / "transparent.html")
    assert (tmp_path / "transparent.html").exists()
    assert result.manifest_bytes

    _, scene = native_html_scene(
        np.full(rows, 4.0), colors=["rgba(255,0,0,0.5)"] * rows
    )
    with pytest.raises(
        NotImplementedError, match="native-display.*marker paint chunks"
    ):
        export_scene_html(scene, tmp_path / "translucent-pile.html")

    # An evenodd-wrapped opaque pile is equally pathological.
    target, _ = native_html_scene(np.full(rows, 4.0))
    child = target.layout.axes.elements[-1][1]
    target.layout.axes.elements[-1] = (
        1,
        Group(attrs={"fill-rule": "evenodd"}, children=[child]),
    )
    with pytest.raises(
        NotImplementedError, match="native-display.*marker paint chunks"
    ):
        export_scene_html(target.compile_scene(), tmp_path / "evenodd-pile.html")


@pytest.mark.parametrize(
    ("stroke", "width", "stroke_opacity", "expected"),
    [
        ("red", 2, 1, 4),
        ("rgba(255,0,0,0.5)", 2, 0.5, 4),
        ("#f008", 2, 1, 4),
        ("red", 2, 0, 0),
        ("transparent", 2, 1, 0),
        ("#ff000000", 2, 1, 0),
        ("none", 2, 1, 0),
        ("red", 0, 1, 0),
    ],
)
def test_dense_stroke_visibility_is_independent_of_fill(
    stroke, width, stroke_opacity, expected
):
    from starplot.interactive.native_html import _dense_paint_chunk_count

    assert (
        _dense_paint_chunk_count(
            np.zeros(4),
            np.zeros(4),
            np.full(4, 18.0),
            np.zeros(4, dtype=int),
            np.zeros(4),
            ["none"],
            "circle",
            {
                "stroke": stroke,
                "stroke-width": width,
                "stroke-opacity": stroke_opacity,
                "opacity": 0.5,
            },
            1,
            1,
        )
        == expected
    )


@pytest.mark.parametrize("symbol", ["circle", "square"])
@pytest.mark.parametrize("fallback", [False, True])
def test_dense_filtered_geometry_stays_aligned(monkeypatch, symbol, fallback):
    import starplot.interactive.native_html as native

    if fallback:
        monkeypatch.setattr(native, "_DENSE_PAIR_BUDGET", 1)
    x = np.array([np.nan, 0, 10, 20, 20, 30.0])
    y = np.array([0, 0, 0, 0, 0, np.inf])
    size = np.array([99, 50, 4, 8, 8, 60.0])
    opacity = np.array([1, 0, 1, 0.5, 0.5, 1])
    color = np.zeros(len(x), dtype=int)
    keep = np.isfinite(x) & np.isfinite(y) & (opacity > 0)
    args = (["red"], symbol, {"stroke": "none"}, 1, 1)
    expected = native._dense_paint_chunk_count(
        x[keep], y[keep], size[keep], color[keep], opacity[keep], *args
    )
    assert expected == 3
    assert (
        native._dense_paint_chunk_count(x, y, size, color, opacity, *args) == expected
    )


def test_dense_partial_zero_alpha_exports_above_path_bound(tmp_path):
    rows = 65538
    _, scene = native_html_scene(
        np.full(rows, 4.0), xs=np.arange(rows) * 10.0, ys=np.zeros(rows)
    )
    layers = list(scene.layers)
    for index, layer in enumerate(layers):
        if "opacity" in layer.data.columns and layer.data.row_count == rows:
            opacity = np.ones(rows, dtype=np.float32)
            opacity[0] = 0
            layers[index] = replace(
                layer,
                data=ColumnarData.from_mapping(
                    {**layer.data.columns, "opacity": opacity}
                ),
            )
    export_scene_html(replace(scene, layers=tuple(layers)), tmp_path / "partial.html")
    assert (tmp_path / "partial.html").exists()


@pytest.mark.parametrize(
    ("rows", "coincident", "symbol", "attrs", "sizes", "expected"),
    [
        (1001, True, "circle", {"stroke": "red", "stroke-width": 8}, (2,), 1001),
        (
            1001,
            True,
            "circle",
            {"stroke": "red", "stroke-width": 8, "stroke-opacity": 0.5},
            (2,),
            2002,
        ),
        (16385, False, "circle", {"stroke": "none"}, (4,), 2),
        (16385, False, "circle", {"stroke": "red", "stroke-width": 8}, (2,), 2),
        (
            16385,
            False,
            "circle",
            {"stroke": "rgba(255,0,0,0.5)", "stroke-width": 8},
            (2,),
            4,
        ),
        (
            16385,
            False,
            "circle",
            {"stroke": "red", "stroke-width": 8, "paint-order": "stroke fill"},
            (2,),
            4,
        ),
        (
            16385,
            False,
            "circle",
            {"stroke": "red", "stroke-width": 8, "paint-order": "STROKE FILL"},
            (2,),
            4,
        ),
        (
            16385,
            False,
            "circle",
            {"stroke": "red", "stroke-width": 8, "paint-order": "fill stroke"},
            (2,),
            2,
        ),
        (16385, False, "circle", {"stroke": "red", "stroke-width": 8}, (2, 18), 4),
        (16385, False, "circle", {"stroke": "red", "stroke-width": 8}, (18,), 2),
        (16385, False, "square", {"stroke": "red", "stroke-width": 8}, (2,), 2),
    ],
)
def test_dense_actual_path_slices(rows, coincident, symbol, attrs, sizes, expected):
    from starplot.interactive.native_html import _dense_paint_chunk_count

    x = np.zeros(rows) if coincident else np.arange(rows, dtype=float) * 100
    assert (
        _dense_paint_chunk_count(
            x,
            np.zeros(rows),
            np.resize(sizes, rows).astype(float),
            np.zeros(rows, dtype=int),
            np.ones(rows),
            ["blue"],
            symbol,
            attrs,
            1,
            1,
        )
        == expected
    )


def test_dense_gradient_rows_count_outline_paths():
    from starplot.interactive.native_html import _dense_paint_chunk_count

    assert (
        _dense_paint_chunk_count(
            np.array([0.0, 100.0]),
            np.zeros(2),
            np.array([2.0, 18.0]),
            np.zeros(2, dtype=int),
            np.ones(2),
            ["url(#gradient)"],
            "circle",
            {"stroke": "red", "stroke-width": 8, "stroke-opacity": 0.5},
            1,
            1,
        )
        == 3
    )


def test_dense_outline_decisions_use_filtered_diameters():
    from starplot.interactive.native_html import _dense_paint_chunk_count

    # Neither the nonfinite nor the fully transparent small row can turn
    # the surviving large circles into a two-path outline chunk.
    assert (
        _dense_paint_chunk_count(
            np.array([np.nan, 0, 100, 200.0]),
            np.zeros(4),
            np.array([2.0, 2.0, 18.0, 18.0]),
            np.zeros(4, dtype=int),
            np.array([1.0, 0.0, 1.0, 1.0]),
            ["blue"],
            "circle",
            {"stroke": "red", "stroke-width": 8, "stroke-opacity": 0},
            1,
            1,
        )
        == 1
    )


def test_dense_actual_paths_respect_budget(monkeypatch):
    import starplot.interactive.native_html as native

    monkeypatch.setattr(native, "NATIVE_MAX_DENSE_PATHS", 1)
    rows = 16385
    paths = native._dense_paint_chunk_count(
        np.arange(rows, dtype=float) * 100,
        np.zeros(rows),
        np.full(rows, 4.0),
        np.zeros(rows, dtype=int),
        np.ones(rows),
        ["red"],
        "circle",
        {"stroke": "none"},
        1,
        1,
    )
    assert paths > native.NATIVE_MAX_DENSE_PATHS


def test_dense_disjoint_catalog_levels_keep_257_paths():
    from starplot.interactive.native_html import _dense_paint_chunk_count

    # Logical levels remain unchanged: when no level needs an outline or
    # contains >16384 members, actual paths still equal its 257 chunks.
    rows = 257
    assert (
        _dense_paint_chunk_count(
            np.zeros(rows),
            np.zeros(rows),
            np.full(rows, 4.0),
            np.zeros(rows, dtype=int),
            np.full(rows, 0.5),
            ["red"],
            "circle",
            {"stroke": "none"},
            1,
            1,
        )
        == rows
    )


def test_dense_marker_batch_inside_opacity_group_allowed(tmp_path):
    """Dense markers paint via the leaf plane, which can join an isolated
    opacity group (sparse traces still refuse)."""
    from starplot.interactive.native_html import NATIVE_HTML_MAX_MARKER_ROWS

    target, _ = native_html_scene(np.full(NATIVE_HTML_MAX_MARKER_ROWS + 1, 4.0))
    child = target.layout.axes.elements[-1][1]
    target.layout.axes.elements[-1] = (
        1,
        Group(attrs={"opacity": 0.5}, children=[child]),
    )
    export_scene_html(target.compile_scene(), tmp_path / "dense-group.html")
    assert (tmp_path / "dense-group.html").exists()


def test_preflight_error_carries_node_layer_and_clip(tmp_path):
    target, _ = native_html_scene((4.0,))
    # Negative stroke width is wire-valid but refused by the native gate.
    target.layout.axes.elements.append(
        (
            2,
            Text(
                x=10,
                y=10,
                text="baseline",
                attrs={"stroke": "blue", "stroke-width": -1},
            ),
        ),
    )
    with pytest.raises(NotImplementedError) as failure:
        export_scene_html(target.compile_scene(), tmp_path / "fail.html")
    message = str(failure.value)
    assert "node=" in message and "layer=" in message and "clip=" in message


def test_interactive_layer_identity_survives_export(tmp_path):
    _, scene = native_html_scene((4.0, 8.0))
    layer = scene.layers[-2]  # markers layer precedes the axes border layer
    assert layer.kind.value == "scatter"
    layer = replace(
        layer,
        data=ColumnarData.from_mapping(
            {**layer.data.columns, "object_id": ["a", "b"]},
        ),
        interaction=InteractionPolicy.HOVER,
        hover_fields=("object_id",),
    )
    scene = replace(scene, layers=(*scene.layers[:-2], layer, scene.layers[-1]))
    result = export_scene_html(scene, tmp_path / "interactive.html")
    assert b"object_id" in result.layer_bytes[layer.id]


def test_zero_size_rows_stay_on_the_wire_for_browser_filtering(tmp_path):
    _, scene = native_html_scene((0.0, 4.0))
    marker = next(layer for layer in scene.layers if layer.kind.value == "scatter")
    np.testing.assert_array_equal(marker.data["size"], [0.0, 4.0])
    export_scene_html(scene, tmp_path / "zeros.html")


@pytest.mark.parametrize("count", [1, 1001])
def test_public_dashed_basic_marker_batch_exports_without_expansion(tmp_path, count):
    # A dashed circle must use the bounded native primitive route, not a
    # Plotly marker trace that silently drops its original dash/cap paint.
    _, scene = native_html_scene(
        (4.0,) * count,
        attrs={
            "stroke": "blue",
            "stroke-width": 1,
            "stroke-dasharray": "2,1",
            "stroke-linecap": "square",
        },
    )
    assert sum(isinstance(item[1], DeferredMarkerBatch) for item in _.layout.axes.elements) == 1
    result = export_scene_html(scene, tmp_path / "dash.html")
    assert result.html_path.exists()


@pytest.mark.parametrize("symbol", ["circle", "square"])
def test_public_dashed_basic_budget_counts_visible_primitives_and_wrapper(
    tmp_path, monkeypatch, symbol
):
    from starplot.interactive import native_html

    monkeypatch.setattr(native_html, "NATIVE_MAX_DENSE_PATHS", 4)
    attrs = {
        "stroke": "blue", "stroke-width": 1,
        "stroke-dasharray": "2,1", "stroke-linecap": "square",
    }
    _, admitted = native_html_scene(
        (4.0, 0.0, 4.0, 4.0, 4.0), symbol=symbol, attrs=attrs,
        xs=(10.0, 10.0, np.nan, 10.0, 10.0),
    )
    export_scene_html(admitted, tmp_path / "admitted.html")
    assert (tmp_path / "admitted.html").exists()
    _, under = native_html_scene((4.0, 0.0, 4.0), symbol=symbol, attrs=attrs)
    export_scene_html(under, tmp_path / "under.html")
    assert (tmp_path / "under.html").exists()
    _, refused = native_html_scene((4.0,) * 4, symbol=symbol, attrs=attrs)
    with pytest.raises(NotImplementedError, match="native basic glyph budget"):
        export_scene_html(refused, tmp_path / "refused.html")
    assert not (tmp_path / "refused.html").exists()


def test_public_dashed_basic_gradient_budget_counts_both_defs_and_stops(monkeypatch):
    from starplot.interactive.native_html import preflight_native_html
    from starplot.styles import GradientStyle, MarkerStyle

    limit = 10
    monkeypatch.setattr(
        "starplot.interactive.native_html.NATIVE_MAX_DENSE_PATHS", limit
    )
    gradient = GradientStyle(
        type="linear", stops=((0.0, "#ff0000"), (1.0, "#0000ff"))
    )
    overhead = 1 + 2 * (1 + len(gradient.stops))
    assert overhead == 7
    for rows, admitted in ((limit - overhead - 1, True),
                           (limit - overhead, True),
                           (limit - overhead + 1, False)):
        target = canvas(RecordingCanvas)
        target.layout.axes.elements = []
        target.markers(
            np.full(rows, 45.0), np.zeros(rows),
            MarkerStyle(
                symbol="circle", stroke="blue", stroke_width=1,
                dash_array=(2, 1),
            ),
            sizes=np.full(rows, 4.0),
            colors=[gradient] * rows,
        )
        scene = target.compile_scene()
        if admitted:
            preflight_native_html(scene)
        else:
            with pytest.raises(NotImplementedError, match="native basic glyph budget"):
                preflight_native_html(scene)


def _parity_scene(case):
    """Build the mutated scene for a parity case.

    Scene/nodes/styles are frozen at compile time, so mutations rebuild the
    descriptor with plain dicts and ``replace()`` the scene fields.  The case
    table is mirrored case-for-case by web/tests/native-render.test.mjs
    ("preflight parity matrix"); keep the two lists in lockstep.
    """
    _, scene = native_html_scene((4.0,))
    display = {**scene.native_display}
    display["nodes"] = [
        {**node, "attrs": dict(node["attrs"]), "geometry": dict(node["geometry"])}
        for node in display["nodes"]
    ]
    display["definitions"] = {
        key: dict(definition)
        for key, definition in (display.get("definitions") or {}).items()
    }
    layers = list(scene.layers)
    palettes = dict(scene.palettes)

    def node(kind):
        return next(n for n in display["nodes"] if n["kind"] == kind)

    def layer_of(node_id):
        return next(layer for layer in layers if layer.id == node_id)

    def restyle(layer, attrs):
        index = layers.index(layer)
        layers[index] = replace(layer, style={**layer.style, "native_attrs": attrs})
        return layers[index]

    if case == "base":
        pass
    elif case == "duplicate-background":
        background = next(
            n
            for n in display["nodes"]
            if n["kind"] in {"rect", "polygon"} and n["layer"]
        )
        display["nodes"].insert(
            display["nodes"].index(background) + 1,
            {**background, "id": f"{background['id']}-dup"},
        )
    elif case == "unknown-clip-reference":
        group = next(n for n in display["nodes"] if "clip-path" in n["attrs"])
        group["attrs"]["clip-path"] = "url(#missing-clip)"
    elif case == "marker-url-fill":
        marker = node("markers")
        attrs = {**marker["attrs"], "fill": "url(#gradient-x)"}
        marker["attrs"] = attrs
        restyle(layer_of(marker["layer"]), attrs)
    elif case.startswith("palette-"):
        marker_layer = layer_of(node("markers")["layer"])
        color = case.removeprefix("palette-")
        palettes[marker_layer.style["palette_id"]] = (color,)
        index = layers.index(marker_layer)
        layers[index] = replace(marker_layer, palette=(color,))
    elif case == "paper-hsl-stroke":
        border = next(n for n in display["nodes"] if n["kind"] in {"line", "polyline"})
        attrs = {**border["attrs"], "stroke": "hsl(10,50%,50%)"}
        border["attrs"] = attrs
        restyle(layer_of(border["layer"]), attrs)
    elif case == "paper-round-cap":
        border = next(n for n in display["nodes"] if n["kind"] in {"line", "polyline"})
        attrs = {**border["attrs"], "stroke-linecap": "round"}
        border["attrs"] = attrs
        restyle(layer_of(border["layer"]), attrs)
    elif case == "marker-css4-stroke":
        marker = node("markers")
        attrs = {**marker["attrs"], "stroke": "cornflowerblue", "stroke-width": 1}
        marker["attrs"] = attrs
        restyle(layer_of(marker["layer"]), attrs)
    elif case == "rotated-polyline":
        border = next(n for n in display["nodes"] if n["kind"] in {"line", "polyline"})
        border["matrix"] = [
            0.8660254037844387,
            -0.49999999999999994,
            -0.49999999999999994,
            -0.8660254037844387,
            20,
            90,
        ]
    elif case == "rotated-markers-circle":
        node("markers")["matrix"] = [
            0.8660254037844387,
            -0.49999999999999994,
            -0.49999999999999994,
            -0.8660254037844387,
            20,
            90,
        ]
    elif case == "rotated-markers-square":
        marker = node("markers")
        marker["geometry"]["symbol"] = "square"
        marker["matrix"] = [
            0.8660254037844387,
            -0.49999999999999994,
            -0.49999999999999994,
            -0.8660254037844387,
            20,
            90,
        ]
    elif case == "rotated-svg":
        axes = next(n for n in display["nodes"][1:] if n["kind"] == "svg")
        axes["matrix"] = [
            0.8660254037844387,
            -0.49999999999999994,
            -0.49999999999999994,
            -0.8660254037844387,
            20,
            90,
        ]
    elif case == "second-clip-region":
        # A second clip silhouette referenced by a second layer: the renderer
        # supports exactly one clip id, so the end-of-walk check refuses.
        display["definitions"]["clip-b"] = {
            "kind": "clip",
            "geometry": {
                "points": (
                    (0.0, 0.0),
                    (40.0, 0.0),
                    (40.0, 50.0),
                    (0.0, 50.0),
                    (0.0, 0.0),
                )
            },
        }
        marker = node("markers")
        layers.append(
            replace(
                layer_of(marker["layer"]), id="layer-0003-scatter", clip_id="clip-b"
            )
        )
        display["nodes"].insert(
            display["nodes"].index(marker) + 1,
            {
                **marker,
                "id": "node-4b",
                "parent": "node-2",
                "layer": "layer-0003-scatter",
                "attrs": {**marker["attrs"], "clip-path": "url(#clip-b)"},
            },
        )
    elif case == "nested-differing-clips":
        display["definitions"]["clip-b"] = {
            "kind": "clip",
            "geometry": {
                "points": (
                    (0.0, 0.0),
                    (40.0, 0.0),
                    (40.0, 50.0),
                    (0.0, 50.0),
                    (0.0, 0.0),
                )
            },
        }
        marker = node("markers")
        marker["attrs"]["clip-path"] = "url(#clip-b)"
    elif case == "inconsistent-clip-geometry":
        # Same clip ref folded through a different matrix produces a different
        # silhouette - refused so the browser never clips the wrong region.
        marker = node("markers")
        marker["attrs"]["clip-path"] = "url(#axes-clip-path)"
        marker["matrix"] = (1.0, 0.0, 0.0, -1.0, 3.0, 102.0)
    elif case == "interleaved-paint-planes":
        # The unclipped border starts the paper plane; any clipped leaf after
        # it would paint in the wrong z order.
        marker = node("markers")
        display["nodes"].append({**marker, "id": "node-4-late"})
    elif case == "isolated-svg-opacity":
        inner = next(n for n in display["nodes"][1:] if n["kind"] == "svg")
        inner["attrs"]["opacity"] = 0.5
    elif case == "marker-stroke-join":
        marker = node("markers")
        attrs = {
            **marker["attrs"],
            "stroke": "#000",
            "stroke-width": 1,
            "stroke-linejoin": "round",
        }
        marker["attrs"] = attrs
        restyle(layer_of(marker["layer"]), attrs)
    elif case == "interactive-paper-markers":
        # Unclipped markers paint as paper-plane glyphs and cannot carry
        # interactive identity - refused rather than silently inert.
        marker = node("markers")
        marker["parent"] = "node-2"
        index = layers.index(layer_of(marker["layer"]))
        layers[index] = replace(
            layers[index],
            clip_id=None,
            interaction=InteractionPolicy.HOVER,
        )
    elif case == "line-interaction-requires-trace":
        index = next(
            i for i, layer in enumerate(layers) if layer.id == "layer-0002-line"
        )
        layers[index] = replace(layers[index], interaction=InteractionPolicy.HOVER)
    elif case == "negative-stroke-width":
        border = next(n for n in display["nodes"] if n["kind"] in {"line", "polyline"})
        attrs = {**border["attrs"], "stroke-width": -1}
        border["attrs"] = attrs
        restyle(layer_of(border["layer"]), attrs)
    elif case == "reversed-backgrounds":
        # Consuming an axes background first leaves the paper rect nothing to
        # fold into - the same ordering the JS fixture's case refuses.
        display["nodes"].insert(
            1,
            {
                "id": "axes-bg-early",
                "kind": "rect",
                "parent": "node-0",
                "layer": None,
                "source_id": "axes-bg",
                "attrs": {
                    "clip-path": "url(#axes-clip-path)",
                    "fill": "#eee",
                    "stroke": "none",
                    "stroke-width": 0,
                },
                "matrix": (1.0, 0.0, 0.0, -1.0, 2.0, 102.0),
                "geometry": {"x": 0, "y": 0, "width": 87.5, "height": 100},
            },
        )
    elif case == "rescaled-viewport":
        return replace(
            scene,
            layers=tuple(layers),
            palettes=palettes,
            native_display=display,
            viewport={**scene.viewport, "target_axes_width": 175.0},
        )
    elif case == "nested-svg-viewport":
        inner = next(n for n in display["nodes"][1:] if n["kind"] == "svg")
        inner["matrix"] = (1.0, 0.0, 0.0, -1.0, 7.0, 102.0)
    elif case == "unresolved-paint-ref":
        border = next(n for n in display["nodes"] if n["kind"] in {"line", "polyline"})
        attrs = {**border["attrs"], "fill": "url(#ghost)"}
        border["attrs"] = attrs
        restyle(layer_of(border["layer"]), attrs)
    elif case == "layer-clip-mismatch":
        marker = node("markers")
        index = layers.index(layer_of(marker["layer"]))
        layers[index] = replace(layers[index], clip_id="bogus-clip")
    elif case == "marker-invalid-diameter":
        marker = node("markers")
        index = layers.index(layer_of(marker["layer"]))
        columns = dict(layers[index].data.columns)
        columns["size"] = np.asarray([-1.0] * layers[index].data.row_count)
        layers[index] = replace(
            layers[index],
            data=ColumnarData(columns=columns, row_count=layers[index].data.row_count),
        )
    elif case == "marker-palette-index-oob":
        marker = node("markers")
        index = layers.index(layer_of(marker["layer"]))
        columns = dict(layers[index].data.columns)
        columns["color_index"] = np.asarray([9] * layers[index].data.row_count)
        layers[index] = replace(
            layers[index],
            data=ColumnarData(columns=columns, row_count=layers[index].data.row_count),
        )
    elif case == "marker-missing-columns":
        marker = node("markers")
        index = layers.index(layer_of(marker["layer"]))
        columns = dict(layers[index].data.columns)
        del columns["size"]
        layers[index] = replace(
            layers[index],
            data=ColumnarData(columns=columns, row_count=layers[index].data.row_count),
        )
    else:
        raise AssertionError(f"unknown parity case {case}")
    return replace(
        scene,
        layers=tuple(layers),
        palettes=palettes,
        native_display=display,
    )


# Cross-side preflight parity: the Python export gate and the JS render gate
# must agree on the bounded subset.  web/tests/native-render.test.mjs runs the
# identical case table against preflightNativeManifest.
@pytest.mark.parametrize(
    ("case", "accepts"),
    [
        ("base", True),
        ("palette-rgba(10,20,30,0.5)", True),
        # Alpha must pair with the rgba() name; mismatched spellings refuse.
        ("palette-rgba(10,20,30)", False),
        ("palette-rgb(10,20,30,0.5)", False),
        ("palette-#ff000080", True),
        ("palette-hsl(10,50%,50%)", False),
        ("palette-cornflowerblue", False),
        ("duplicate-background", False),
        ("unknown-clip-reference", False),
        ("marker-url-fill", False),
        ("paper-hsl-stroke", False),
        ("paper-round-cap", True),
        ("marker-css4-stroke", False),
        ("rotated-polyline", True),
        ("rotated-markers-circle", True),
        ("rotated-markers-square", False),
        ("rotated-svg", False),
        ("second-clip-region", False),
        ("nested-differing-clips", False),
        ("inconsistent-clip-geometry", False),
        ("interleaved-paint-planes", False),
        ("isolated-svg-opacity", False),
        ("marker-stroke-join", False),
        ("interactive-paper-markers", False),
        ("line-interaction-requires-trace", False),
        ("negative-stroke-width", False),
        ("reversed-backgrounds", False),
        ("rescaled-viewport", False),
        ("nested-svg-viewport", False),
        ("unresolved-paint-ref", False),
        ("layer-clip-mismatch", False),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_preflight_parity_with_js_gate(case, accepts):
    from starplot.interactive.native_html import preflight_native_html

    if accepts:
        preflight_native_html(_parity_scene(case))
    else:
        # Descriptor-schema violations are refused by validate_native_display
        # (ValueError) before the bounded gate; either way the scene cannot
        # reach export, matching the JS gate's refusal.
        with pytest.raises((NotImplementedError, ValueError)):
            preflight_native_html(_parity_scene(case))


@pytest.mark.parametrize(
    "case",
    [
        "marker-invalid-diameter",
        "marker-palette-index-oob",
        "marker-missing-columns",
    ],
)
def test_preflight_marker_column_gates(case):
    """Column-level refusals the manifest-only JS preflight cannot see; the
    adapter re-checks them at trace-build time (native marker decode rejects
    bad sizes and palette overflow)."""
    from starplot.interactive.native_html import preflight_native_html

    with pytest.raises(NotImplementedError):
        preflight_native_html(_parity_scene(case))


def test_threshold_constants_match_js_adapter():
    """The degradation thresholds are mirrored by hand between
    native_html.py and plotly-scene-adapter.js; extract both sides so a
    one-sided edit fails here instead of drifting silently."""
    import re
    from pathlib import Path

    from starplot.interactive import native_html

    adapter_source = (
        Path(native_html.__file__).parent / "assets" / "plotly-scene-adapter.js"
    ).read_text()
    js_constants = dict(re.findall(r"const (NATIVE_[A-Z_]+) = (\d+);", adapter_source))
    python_constants = {
        name: value
        for name, value in vars(native_html).items()
        if name.startswith("NATIVE_") and isinstance(value, int)
    }
    assert python_constants, "expected mirrored thresholds in native_html"
    for name, value in python_constants.items():
        assert js_constants.get(name) == str(value), (
            f"{name}: Python={value} but JS={js_constants.get(name)}"
        )
