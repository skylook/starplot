"""Fixed-pixel glyph anchors come only from native marker calls."""

from dataclasses import replace
from xml.etree.ElementTree import canonicalize

import numpy as np
import pytest

from starplot.interactive.canvas import RecordingCanvas
from starplot.interactive.native_walker import compile_composition
from starplot.styles import MarkerStyle, PolygonStyle
from starplot.svg.canvas import CoordinateSystem
from tests.test_interactive.test_canvas_bridge import canvas


def _anchor(target, ra, dec, translate=(0, 0)):
    dx, dy = target._to_display(ra, dec)
    composition = target.layout.compose(target.style, target.scale)
    axes = composition.placements["axes"]
    return (
        float(dx + axes.x + translate[0]),
        float(composition.height - dy - axes.y - translate[1]),
    )


def _fixed_nodes(scene):
    return [
        node
        for node in scene.native_display["nodes"]
        if "fixed_anchor" in node["geometry"]
    ]


def _draw(target):
    plus = MarkerStyle(symbol="plus", fill="red", size=4)
    target.marker(42, 0, plus, metadata={"object_id": "plus:identity"})
    target.marker(44, 0, plus)
    square = MarkerStyle(symbol="square", fill="blue", size=2)
    target.marker(45, 0, square)
    with target.group(gid="translated", attrs={"transform": "translate(3,4)"}):
        target.markers(
            np.array([46.0, 48.0]),
            np.array([1.0, -1.0]),
            MarkerStyle(symbol="circle_crosshair", fill="red", size=4),
            metadata=[{"object_id": "cross:1"}, {"object_id": "cross:2"}],
        )
    target.markers(
        np.array([49.0, 50.0]),
        np.array([0.0, 1.0]),
        MarkerStyle(symbol="diamond", fill="green", size=4),
    )
    target.polygon(
        [(10, 12), (12, 13), (11, 15), (10, 12)],
        PolygonStyle(fill="red"),
        cs=CoordinateSystem.DISPLAY,
        metadata={"object_id": "real:polygon"},
    )


def test_scalar_and_compound_batch_roots_bind_original_centers_and_paint_unchanged():
    native, recording = canvas(), canvas(RecordingCanvas)
    _draw(native)
    _draw(recording)
    assert canonicalize(recording.render(), strip_text=True) == canonicalize(
        native.render(), strip_text=True
    )
    scene = recording.compile_scene()
    assert canonicalize(recording.render(), strip_text=True) == canonicalize(
        native.render(), strip_text=True
    )
    assert scene.native_display["version"] == 4
    assert scene.native_display["paint_surface"] == "classic"
    fixed = _fixed_nodes(scene)
    assert len(fixed) == 15  # 2 plus, square, two five-leaf symbols, 2 diamonds
    for ra in (42, 44, 45, 49, 50):
        dec = 1 if ra == 50 else 0
        matching = [
            n
            for n in fixed
            if tuple(n["geometry"]["fixed_anchor"])
            == pytest.approx(_anchor(recording, ra, dec))
        ]
        assert len(matching) == 1
        assert matching[0]["kind"] == ("rect" if ra == 45 else "polygon")
    for ra, dec in ((46, 1), (48, -1)):
        matching = [
            n
            for n in fixed
            if tuple(n["geometry"]["fixed_anchor"])
            == pytest.approx(_anchor(recording, ra, dec, (3, 4)))
        ]
        assert len(matching) == 5
        assert sorted(n["kind"] for n in matching) == [
            "circle",
            "line",
            "line",
            "line",
            "line",
        ]
    # The identity carriers still transport only the explicitly supplied rows;
    # the actual data polygon is independently pickable and must not acquire
    # a fixed marker anchor just because it resembles a custom symbol.
    layers = {layer.id: layer for layer in scene.layers}
    carriers = [
        n for n in scene.native_display["nodes"] if n["geometry"].get("pick_only")
    ]
    assert sorted(
        oid for n in carriers for oid in layers[n["layer"]].data["object_id"]
    ) == ["cross:1", "cross:2", "plus:identity"]
    nodes = scene.native_display["nodes"]
    plus_pick = next(
        n for n in carriers if "plus:identity" in layers[n["layer"]].data["object_id"]
    )
    plus_paint = [
        n
        for n in fixed
        if any(
            tuple(n["geometry"]["fixed_anchor"])
            == pytest.approx(_anchor(recording, ra, 0))
            for ra in (42, 44)
        )
    ]
    # The metadata-less call must flush the prior compatible pick run before
    # adding paint; the source visible preorder remains unchanged.
    assert (
        nodes.index(plus_paint[0]) < nodes.index(plus_pick) < nodes.index(plus_paint[1])
    )
    real_polygon = next(
        n
        for n in nodes
        if n["layer"]
        and "object_id" in layers[n["layer"]].data.columns
        and next(iter(layers[n["layer"]].data["object_id"]), None) == "real:polygon"
    )
    assert "fixed_anchor" not in real_polygon["geometry"]


def test_fixed_glyph_wire_version_is_opt_in_and_unified_surface_retained():
    target = canvas(RecordingCanvas)
    target.marker(45, 0, MarkerStyle(symbol="circle"))
    target.marker(
        46, 0, MarkerStyle(symbol="ellipse"), metadata={"object_id": "ellipse:1"}
    )
    target.markers(np.array([47.0]), np.array([0.0]), MarkerStyle(symbol="square"))
    legacy = target.compile_scene()
    assert legacy.native_display["version"] == 1
    assert not _fixed_nodes(legacy)
    target.marker(48, 0, MarkerStyle(symbol="plus"))
    composition = target.layout.compose(target.style, target.scale)
    # Explicit typed composition without the call-capture sidecar remains the
    # old generic geometry contract; no symbol is inferred from its shape.
    generic = compile_composition(composition)
    assert generic.native_display["version"] == 1
    assert not _fixed_nodes(generic)
    unified = compile_composition(
        replace(composition, native_paint_surface="unified-leaf"),
        fixed_glyph_roots=target._fixed_glyph_roots,
    )
    assert unified.native_display["version"] == 4
    assert unified.native_display["paint_surface"] == "unified-leaf"
    assert len(_fixed_nodes(unified)) == 1
