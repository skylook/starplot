"""Public Interactive*Plot classes and identity-carrying marker exports."""

import re
from types import MappingProxyType, SimpleNamespace

import numpy as np
import pytest
from shapely import MultiPolygon, Point, Polygon

import starplot as sp
from starplot.interactive.canvas import (
    DeferredMarkerBatch,
    RecordingCanvas,
)
from starplot.interactive.native_display import validate_native_display
from starplot.interactive.web_export import DataMode
from starplot.styles import MarkerStyle, PolygonStyle
from starplot.svg.canvas import Canvas
from tests.test_interactive.test_canvas_bridge import canvas


class _DsoResults:
    """Small query result exercising the real DSO plotting branches."""

    def __init__(self, rows):
        import pandas as pd

        self.frame = pd.DataFrame(rows)

    def filter(self, *args):
        return self

    def select(self, *columns):
        return _DsoSelection(self.frame[list(columns)])

    def to_pandas(self):
        return self.frame.copy()


class _DsoSelection:
    def __init__(self, frame):
        self.frame = frame

    def to_pandas(self):
        return self.frame.copy()


def _true_size_dso_row(geometry, *, maj_ax=None, min_ax=None, angle=0):
    return {
        "pk": 17,
        "ra": 45.0,
        "dec": 5.0,
        "geometry": geometry,
        "name": "Identity Test DSO",
        "type": "G",
        "magnitude": 8.25,
        "size": 0.25,
        "maj_ax": maj_ax,
        "min_ax": min_ax,
        "angle": angle,
        "m": "17",
        "ngc": None,
        "ic": None,
        "common_names": None,
    }


@pytest.mark.parametrize(
    ("geometry", "maj_ax", "min_ax", "angle", "square", "expected_layers"),
    [
        (Polygon([(43, 3), (47, 3), (47, 7), (43, 7)]), None, None, 0, False, 1),
        (
            MultiPolygon(
                [
                    Polygon([(43, 3), (44, 3), (44, 4), (43, 4)]),
                    Polygon([(46, 6), (47, 6), (47, 7), (46, 7)]),
                ]
            ),
            None,
            None,
            0,
            False,
            2,
        ),
        (Point(45, 5), 12.0, 6.0, 37.0, False, 1),
        (Point(45, 5), 12.0, 6.0, 37.0, True, 1),
    ],
    ids=("polygon", "multipolygon", "rotated-ellipse", "rotated-rectangle"),
)
def test_true_size_dso_shapes_compile_catalog_identity(
    monkeypatch, geometry, maj_ax, min_ax, angle, square, expected_layers
):
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.plotters import dsos as dsos_module

    monkeypatch.setattr(
        dsos_module,
        "load",
        lambda **kwargs: _DsoResults(
            [_true_size_dso_row(geometry, maj_ax=maj_ax, min_ax=min_ax, angle=angle)]
        ),
    )
    plot = InteractiveMapPlot(
        projection=Miller(),
        ra_min=30,
        ra_max=60,
        dec_min=-10,
        dec_max=20,
        resolution=300,
    )
    if square:
        plot.style.dso_galaxy.marker.symbol = "square"

    plot.dsos(where_labels=False, legend_labels=None)
    scene = plot.compile_scene()
    layers = [
        layer
        for layer in scene.layers
        if layer.kind.value == "polygon"
        and layer.group_id == "dso-G-markers"
        and layer.data.row_count
    ]

    assert len(layers) == expected_layers
    assert all(layer.interaction.value == "hover-and-detail" for layer in layers)
    for layer in layers:
        assert layer.hover_fields == (
            "name",
            "magnitude",
            "type",
            "object_id",
            "ra",
            "dec",
            "dso_type",
        )
        assert set(layer.data.columns) >= {
            "polygon_id",
            "ring_id",
            "vertex_index",
            "x",
            "y",
            "object_id",
            "name",
            "type",
            "ra",
            "dec",
            "dso_type",
            "magnitude",
        }
        assert {str(value) for value in layer.data["object_id"]} == {"m:17"}
        assert {str(value) for value in layer.data["name"]} == {
            "Identity Test DSO"
        }
        assert {str(value) for value in layer.data["type"]} == {"dso"}
        assert {str(value) for value in layer.data["dso_type"]} == {"G"}
        np.testing.assert_allclose(layer.data["magnitude"], 8.25)
        np.testing.assert_allclose(layer.data["ra"], 45.0)
        np.testing.assert_allclose(layer.data["dec"], 5.0)
        for column in layer.data.columns.values():
            assert not column.flags.writeable


def test_true_size_dso_identity_does_not_change_native_svg_bytes(monkeypatch):
    from starplot.styles import PolygonStyle
    from starplot.svg.canvas import Canvas

    ordinary = canvas(Canvas)
    identified = canvas(Canvas)
    points = [(43, 3), (47, 3), (47, 7), (43, 7)]
    style = PolygonStyle(fill="red", stroke="black")

    ordinary.polygon(points, style)
    identified.polygon(
        points,
        style,
        metadata={"object_id": "m:17", "name": "Identity Test DSO"},
    )

    assert ordinary.render() == identified.render()


@pytest.mark.parametrize(("kind", "phase"), [("sun", False), ("moon", False),
                                              ("moon", True), ("planet", False)])
def test_true_size_body_uses_the_same_identity_as_its_marker(tmp_path, monkeypatch, kind, phase):
    from starplot import models
    from starplot.interactive import InteractiveMapPlot
    from starplot.models.moon import MoonPhase
    from starplot.models.planet import PlanetName

    body = SimpleNamespace(ra=45.0, dec=5.0, apparent_size=6.0, magnitude=-1.0,
                           phase_description=MoonPhase.WAXING_CRESCENT, illumination=0.2,
                           name=PlanetName.MARS if kind == "planet" else kind.title())
    if kind == "planet":
        monkeypatch.setattr(models.Planet, "all", lambda *_: [body])
    else:
        monkeypatch.setattr(getattr(models, kind.title()), "get", lambda **_: body)

    def render(true_size):
        plot = InteractiveMapPlot(projection=sp.Miller(), ra_min=30, ra_max=60,
                                  dec_min=-10, dec_max=20, resolution=300)
        try:
            method = getattr(plot, kind if kind != "planet" else "planets")
            labels = {"labels": {}} if kind == "planet" else {"label": None}
            opts = {"show_phase": phase} if kind == "moon" else {}
            method(true_size=true_size, legend_label=None, **labels, **opts)
            scene = plot.compile_scene()
            if true_size:
                plot.export_html(tmp_path / "body.html", data_mode="inline")
                # Keep identity refusal explicit on the bounded standard
                # Figure path rather than emitting a visual-only substitute.
                with pytest.raises(NotImplementedError, match="sparse path interaction"):
                    plot.to_plotly()
            return scene
        finally:
            plot.ephemeris.close()

    def identities(scene):
        return [tuple(layer.data[key][0] for key in ("object_id", "type", "ra", "dec"))
                for layer in scene.layers if "object_id" in layer.hover_fields]

    marker = identities(render(False))
    assert len(marker) == 1
    assert identities(render(True)) == marker * (3 if phase else 1)


def test_polygon_metadata_is_snapshotted_and_ordinary_polygons_stay_decorative():
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.styles import PolygonStyle

    plot = InteractiveMapPlot(
        projection=Miller(),
        ra_min=30,
        ra_max=60,
        dec_min=-10,
        dec_max=20,
        resolution=300,
    )
    metadata = {"object_id": "m:17", "name": "Identity Test DSO", "type": "dso"}
    with plot.canvas.group(gid="metadata-polygon"):
        plot.polygon(
            points=[(43, 3), (47, 3), (47, 7), (43, 7)],
            style=PolygonStyle(fill="red", stroke="black"),
            metadata=metadata,
        )
    with plot.canvas.group(gid="decorative-polygon"):
        plot.polygon(
            points=[(48, 3), (52, 3), (52, 7), (48, 7)],
            style=PolygonStyle(fill="blue", stroke="black"),
        )

    scene = plot.compile_scene()
    metadata["object_id"] = "mutated"
    metadata["name"] = "mutated"
    identified = next(layer for layer in scene.layers if layer.group_id == "metadata-polygon")
    decorative = next(
        layer for layer in scene.layers if layer.group_id == "decorative-polygon"
    )

    assert set(identified.data["object_id"]) == {"m:17"}
    assert set(identified.data["name"]) == {"Identity Test DSO"}
    assert identified.interaction.value == "hover-and-detail"
    assert decorative.interaction.value == "none"
    assert "object_id" not in decorative.data.columns
    assert all(not column.flags.writeable for column in identified.data.columns.values())


def test_five_public_classes_share_recording_canvas():
    from starplot.interactive import (
        InteractiveGalaxyPlot,
        InteractiveHorizonPlot,
        InteractiveMapPlot,
        InteractiveOpticPlot,
        InteractiveZenithPlot,
    )

    for cls in (
        InteractiveMapPlot,
        InteractiveZenithPlot,
        InteractiveHorizonPlot,
        InteractiveOpticPlot,
        InteractiveGalaxyPlot,
    ):
        assert cls._canvas_class is RecordingCanvas
    for cls in (
        sp.MapPlot,
        sp.ZenithPlot,
        sp.HorizonPlot,
        sp.OpticPlot,
        sp.GalaxyPlot,
    ):
        assert cls._canvas_class is Canvas


def test_batched_marker_metadata_aligns_identity_rows():
    target = canvas(RecordingCanvas)
    metadata = [
        {"object_id": f"star:{index}", "magnitude": index + 1} for index in range(3)
    ]
    target.markers(
        np.array([40.0, 45.0, 50.0]),
        np.array([0.0, 5.0, 10.0]),
        MarkerStyle(symbol="circle", fill="red"),
        sizes=[4, 8, 12],
        metadata=metadata,
    )
    scene = target.compile_scene()
    layer = next(layer for layer in scene.layers if layer.data.row_count == 3)
    assert layer.interaction.value == "hover-and-detail"
    assert "object_id" in layer.hover_fields
    assert [str(v) for v in layer.data["object_id"]] == [
        "star:0",
        "star:1",
        "star:2",
    ]
    np.testing.assert_allclose(layer.data["magnitude"], [1, 2, 3])


def test_single_marker_metadata_adds_pick_only_surface():
    target = canvas(RecordingCanvas)
    target.marker(
        40,
        5,
        MarkerStyle(symbol="ellipse", fill="red"),
        metadata={"object_id": "dso:m42", "name": "Orion Nebula"},
    )
    svg = target.render()
    scene = target.compile_scene()
    nodes = scene.native_display["nodes"]
    batch = next(node for node in nodes if node["kind"] == "markers")
    assert batch["geometry"]["pick_only"] is True
    # The pick circle replaces the exotic symbol; the ellipse element sibling
    # still owns the paint.
    assert batch["geometry"]["symbol"] == "circle"
    assert any(node["kind"] == "ellipse" for node in nodes)
    layer = next(layer for layer in scene.layers if layer.id == batch["layer"])
    assert layer.interaction.value == "hover-and-detail"
    assert str(layer.data["object_id"][0]) == "dso:m42"
    # A pick-only batch renders nothing in the native SVG output.
    assert svg.count("<ellipse") == 1


def test_pick_only_scalar_runs_capture_paint_attrs_and_boundary_order():
    target = canvas(RecordingCanvas)
    first = MarkerStyle(
        symbol="ellipse", fill="red", stroke="blue", stroke_width=2,
        opacity=0.25, zorder=0,
    )
    incompatible = MarkerStyle(
        symbol="ellipse", fill="green", stroke=None, stroke_width=0,
        opacity=0, zorder=0,
    )
    start = len(target.layout.axes.elements)
    target.marker(40, 5, first, metadata={"object_id": "a0"})
    target.marker(41, 5, incompatible, metadata={"object_id": "b"})
    target.marker(42, 5, first, metadata={"object_id": "a1"})
    target.polygon(
        [(39, 4), (43, 4), (43, 6), (39, 6)],
        PolygonStyle(fill="blue", stroke=None, zorder=0),
    )

    items = [element for _, element in target.layout.axes.elements[start:]]
    assert [isinstance(item, DeferredMarkerBatch) and item.pick_only for item in items] == [
        False, True, False, True, False, True, False,
    ]
    first_pick, incompatible_pick, second_pick = items[1], items[3], items[5]
    assert first_pick.attrs["stroke"] == "#00f"
    assert first_pick.attrs["stroke-width"] == 2
    assert first_pick.attrs["stroke-opacity"] == 0.25
    assert first_pick.attrs["fill-opacity"] == 0.25
    assert first_pick.colors.tolist() == ["#f00"]
    assert first_pick.opacity_values.tolist() == [1]
    assert incompatible_pick.attrs["stroke"] == "none"
    assert incompatible_pick.attrs["fill-opacity"] == 0
    assert incompatible_pick.colors.tolist() == ["#008000"]
    assert second_pick.metadata[0]["object_id"] == "a1"
    assert second_pick.attrs["stroke"] == "#00f"
    assert items[-1].metadata is None

    plain = canvas()
    for ra, style in ((40, first), (41, incompatible), (42, first)):
        plain.marker(ra, 5, style)
    plain.polygon(
        [(39, 4), (43, 4), (43, 6), (39, 6)],
        PolygonStyle(fill="blue", stroke=None, zorder=0),
    )
    # Empty pick-only children can leave serialization whitespace between
    # native paint elements; the actual SVG tags/attrs/order remain identical.
    def normalize_svg(svg):
        return re.sub(r">\s+<", "><", svg)

    assert normalize_svg(target.render()) == normalize_svg(plain.render())


def test_pick_only_custom_batch_snapshots_inputs_before_compile():
    target = canvas(RecordingCanvas)
    xs = np.array([40.0, 41.0])
    ys = np.array([5.0, 6.0])
    sizes = np.array([4.0, 8.0])
    colors = np.array(["red", "blue"])
    opacity = np.array([0.25, 0.75])
    expected_x, expected_y = target._to_display(xs.copy(), ys.copy())
    metadata = [
        {"object_id": "batch:a"},
        {"object_id": "batch:b"},
    ]
    target.markers(
        xs,
        ys,
        MarkerStyle(symbol="ellipse", fill="black", stroke="green"),
        sizes=sizes,
        colors=colors,
        opacity_values=opacity,
        metadata=metadata,
    )

    xs[:] = 50
    ys[:] = 60
    sizes[:] = 99
    colors[:] = "black"
    opacity[:] = 0
    metadata[0]["object_id"] = "mutated:a"
    metadata[1]["object_id"] = "mutated:b"

    scene = target.compile_scene()
    pick_node = next(
        node for node in scene.native_display["nodes"]
        if node["kind"] == "markers" and node["geometry"].get("pick_only")
    )
    batch = next(
        element for _, element in target.layout.axes.elements
        if isinstance(element, DeferredMarkerBatch) and element.pick_only
    )
    layer = next(layer for layer in scene.layers if layer.id == pick_node["layer"])
    np.testing.assert_array_equal(batch.x, expected_x)
    np.testing.assert_array_equal(batch.y, expected_y)
    np.testing.assert_array_equal(batch.sizes, [4, 8])
    assert batch.colors.tolist() == ["red", "blue"]
    np.testing.assert_array_equal(batch.opacity_values, [0.25, 0.75])
    assert batch.metadata == ({"object_id": "batch:a"}, {"object_id": "batch:b"})
    assert [str(value) for value in layer.data["object_id"]] == [
        "batch:a", "batch:b",
    ]


def test_pick_only_scalar_accepts_readonly_mapping_metadata():
    target = canvas(RecordingCanvas)
    target.marker(
        40,
        5,
        MarkerStyle(symbol="ellipse", fill="red"),
        metadata=MappingProxyType({"object_id": "readonly:1", "name": "fixed"}),
    )
    scene = target.compile_scene()
    pick_node = next(
        node for node in scene.native_display["nodes"]
        if node["kind"] == "markers" and node["geometry"].get("pick_only")
    )
    layer = next(layer for layer in scene.layers if layer.id == pick_node["layer"])
    assert layer.data["object_id"].tolist() == ["readonly:1"]


def test_circle_marker_metadata_uses_real_symbol_for_pick():
    target = canvas(RecordingCanvas)
    target.marker(
        40,
        5,
        MarkerStyle(symbol="square", fill="red"),
        metadata={"object_id": "dso:ngc1"},
    )
    scene = target.compile_scene()
    batch = next(
        node for node in scene.native_display["nodes"] if node["kind"] == "markers"
    )
    assert batch["geometry"]["pick_only"] is True
    assert batch["geometry"]["symbol"] == "square"


def test_same_symbol_identity_markers_share_one_pick_layer():
    """Per-object pick batches merge: one layer/trace, one row per object."""
    target = canvas(RecordingCanvas)
    row_count = 256
    for index in range(row_count):
        target.marker(
            40 + index,
            5,
            MarkerStyle(symbol="circle", fill="red"),
            metadata={"object_id": f"dso:{index}", "name": f"obj {index}"},
        )
    scene = target.compile_scene()
    pick_nodes = [
        node
        for node in scene.native_display["nodes"]
        if node["kind"] == "markers" and node["geometry"].get("pick_only")
    ]
    assert len(pick_nodes) == 1
    layer = next(layer for layer in scene.layers if layer.id == pick_nodes[0]["layer"])
    assert len(layer.data["x"]) == row_count
    assert str(layer.data["object_id"][0]) == "dso:0"
    assert str(layer.data["object_id"][-1]) == f"dso:{row_count - 1}"
    assert layer.interaction.value == "hover-and-detail"


def test_grouped_identity_markers_flush_inside_their_group():
    """Pick batches recorded inside a group() keep that group's transform."""
    target = canvas(RecordingCanvas)
    with target.group(attrs={"transform": "translate(10 20)"}):
        target.marker(
            40,
            5,
            MarkerStyle(symbol="circle", fill="red"),
            metadata={"object_id": "dso:g"},
        )
    scene = target.compile_scene()
    pick_nodes = [
        node
        for node in scene.native_display["nodes"]
        if node["kind"] == "markers" and node["geometry"].get("pick_only")
    ]
    assert len(pick_nodes) == 1
    node = pick_nodes[0]
    parent = next(n for n in scene.native_display["nodes"] if n["id"] == node["parent"])
    assert parent["kind"] == "group"
    # The group's translate must show up in the pick node's inherited matrix.
    assert node["matrix"][4] != 0 or parent["matrix"][4] != 0


def test_nested_pick_runs_flush_at_their_own_group_boundaries():
    target = canvas(RecordingCanvas)
    style = MarkerStyle(symbol="circle", fill="red")
    with target.group(gid="outer-capture", attrs={"transform": "translate(10 20)"}):
        target.marker(40, 5, style, metadata={"object_id": "outer:before"})
        with target.group(gid="inner-capture", attrs={"transform": "translate(3 4)"}):
            target.marker(41, 5, style, metadata={"object_id": "inner:a"})
            target.marker(42, 5, style, metadata={"object_id": "inner:b"})
        target.marker(43, 5, style, metadata={"object_id": "outer:after"})

    scene = target.compile_scene()
    pick_nodes = [
        node for node in scene.native_display["nodes"]
        if node["kind"] == "markers" and node["geometry"].get("pick_only")
    ]
    assert len(pick_nodes) == 3
    parents = {
        node["id"]: node for node in scene.native_display["nodes"]
        if node["kind"] == "group"
    }
    def group_depth(node_id):
        depth = 0
        while node_id in parents:
            depth += 1
            node_id = parents[node_id]["parent"]
        return depth

    depths = [group_depth(node["parent"]) for node in pick_nodes]
    assert depths.count(max(depths)) == 1
    assert sorted(depths) == [2, 2, 3]
    inner = pick_nodes[depths.index(max(depths))]
    layer = next(layer for layer in scene.layers if layer.id == inner["layer"])
    assert [str(value) for value in layer.data["object_id"]] == ["inner:a", "inner:b"]


def test_metadata_row_mismatch_is_rejected():
    with pytest.raises(ValueError, match="same row count"):
        DeferredMarkerBatch(
            np.array([1.0]),
            np.array([2.0]),
            [4.0],
            ["red"],
            np.ones(1),
            "circle",
            gid="g",
            attrs={},
            metadata=({"object_id": "a"}, {"object_id": "b"}),
        )


def test_pick_only_geometry_is_strictly_validated():
    target = canvas(RecordingCanvas)
    target.markers(
        np.array([40.0]),
        np.array([0.0]),
        MarkerStyle(fill="red"),
        metadata=[{"object_id": "x"}],
    )
    scene = target.compile_scene()
    validate_native_display(scene.native_display, [layer.id for layer in scene.layers])
    bad = scene.native_display.copy()
    bad["nodes"] = [dict(node) for node in scene.native_display["nodes"]]
    node = next(node for node in bad["nodes"] if node["kind"] == "markers")
    node["geometry"] = {**node["geometry"], "pick_only": "yes"}
    with pytest.raises(ValueError, match="pick_only"):
        validate_native_display(bad, [layer.id for layer in scene.layers])


def test_gradient_marker_batch_routes_dense_and_keeps_rows():
    from starplot.styles import GradientStyle

    target = canvas(RecordingCanvas)
    target.markers(
        np.array([40.0, 45.0]),
        np.array([0.0, 5.0]),
        MarkerStyle(fill=GradientStyle(stops=((0, "red"), (1, "blue")))),
        opacity_values=[0.2, 0.8],
        metadata=[{"object_id": "star:a"}, {"object_id": "star:b"}],
    )
    scene = target.compile_scene()
    validate_native_display(scene.native_display, [layer.id for layer in scene.layers])
    # One markers node carries the flag; the leaf plane paints it as bucketed
    # compound paths rather than a per-row element expansion.
    nodes = [
        node for node in scene.native_display["nodes"] if node["kind"] == "markers"
    ]
    assert len(nodes) == 1
    assert nodes[0]["geometry"]["dense"] is True
    layer = next(layer for layer in scene.layers if layer.id == nodes[0]["layer"])
    assert layer.interaction.value == "hover-and-detail"
    np.testing.assert_allclose(layer.data["opacity"], [0.2, 0.8])
    assert [str(v) for v in layer.data["object_id"]] == ["star:a", "star:b"]

    bad = scene.native_display.copy()
    bad["nodes"] = [dict(node) for node in scene.native_display["nodes"]]
    node = next(node for node in bad["nodes"] if node["kind"] == "markers")
    node["geometry"] = {**node["geometry"], "dense": "yes"}
    with pytest.raises(ValueError, match="dense"):
        validate_native_display(bad, [layer.id for layer in scene.layers])


def test_dense_geometry_flag_is_markers_only():
    target = canvas(RecordingCanvas)
    target.markers(np.array([40.0]), np.array([0.0]), MarkerStyle(fill="red"))
    scene = target.compile_scene()
    bad = scene.native_display.copy()
    bad["nodes"] = [dict(node) for node in scene.native_display["nodes"]]
    # Non-markers kinds must not carry the flag.
    source = next(n for n in bad["nodes"] if n["kind"] == "markers")
    index = bad["nodes"].index(source)
    bad["nodes"].insert(
        index + 1,
        {
            **source,
            "id": "bogus",
            "parent": source["parent"],
            "kind": "circle",
            "geometry": {"cx": 1, "cy": 1, "r": 1, "dense": True},
        },
    )
    with pytest.raises(ValueError, match="geometry fields"):
        validate_native_display(bad, [layer.id for layer in scene.layers])


def test_metadata_free_markers_stay_noninteractive_and_identical():
    native, recording = canvas(), canvas(RecordingCanvas)
    for target in (native, recording):
        target.marker(40, 5, MarkerStyle(symbol="star_8", fill="red"))
        target.markers(
            np.array([40.0, 45.0]),
            np.array([0.0, 5.0]),
            MarkerStyle(symbol="diamond", fill="blue"),
            sizes=[4, 8],
        )
    assert recording.render() == native.render()
    scene = recording.compile_scene()
    assert not [layer for layer in scene.layers if layer.interaction.value != "none"]


def test_interactive_map_plot_exports_html_and_native(tmp_path):
    from starplot.interactive import InteractiveMapPlot

    p = InteractiveMapPlot(
        projection=sp.Miller(),
        ra_min=8.3 * 15,
        ra_max=8.8 * 15,
        dec_min=19.4,
        dec_max=19.8,
    )
    p.marker(
        ra=8.5 * 15,
        dec=19.6,
        style=sp.ObjectStyle(marker=MarkerStyle(symbol="ellipse", size=20)),
        metadata={"object_id": "dso:ngc2632", "name": "Beehive"},
    )
    p.marker(
        ra=8.6 * 15,
        dec=19.7,
        style=sp.ObjectStyle(marker=MarkerStyle(symbol="square", size=12)),
        metadata={"object_id": "dso:m44"},
    )
    assert p.canvas is not None
    assert type(p.canvas) is RecordingCanvas

    svg = tmp_path / "map.svg"
    p.export(str(svg))
    assert svg.exists()

    result = p.export_html(
        tmp_path / "map.html",
        data_mode=DataMode.INLINE,
        library_mode="inline",
    )
    assert result.html_path.exists()
    html = result.html_path.read_text()
    assert "starplot" in html

    scene = p.compile_scene()
    interactive = [layer for layer in scene.layers if layer.interaction.value != "none"]
    assert len(interactive) == 2, "each identity marker gets a pick layer"
    assert all(layer.interaction.value == "hover-and-detail" for layer in interactive)
    object_ids = {
        str(value) for layer in interactive for value in layer.data["object_id"]
    }
    assert object_ids == {"dso:ngc2632", "dso:m44"}
    # The ellipse marker keeps exact native paint plus a pick-only batch.
    nodes = scene.native_display["nodes"]
    assert any(node["kind"] == "ellipse" for node in nodes)
    pick_nodes = [
        node
        for node in nodes
        if node["kind"] == "markers" and node["geometry"].get("pick_only")
    ]
    assert len(pick_nodes) == 2


def test_to_plotly_fails_closed_for_text_heavy_scenes(tmp_path):
    from starplot.interactive import InteractiveMapPlot

    p = InteractiveMapPlot(
        projection=sp.Miller(),
        ra_min=8.3 * 15,
        ra_max=8.8 * 15,
        dec_min=19.4,
        dec_max=19.8,
    )
    p.title("identity scene")
    with pytest.raises((NotImplementedError, ValueError)):
        p.to_plotly()
