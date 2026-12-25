"""Bounded opt-in source-order native surface; not whole migration acceptance."""

import base64
import json
from dataclasses import fields, replace
from pathlib import Path

import pytest

from starplot.interactive.arrow_transport import encode_layer_stream
from starplot.interactive.canvas import DeferredMarkerBatch
from starplot.interactive.native_display import validate_native_display
from starplot.interactive.native_html import preflight_native_html
from starplot.interactive.native_plotly import render_native_figure
from starplot.interactive.native_walker import compile_composition
from starplot.interactive.web_export import export_scene_html
from starplot.svg import elements as e
from starplot.svg.layout import Composition, RegionPlacement
from tests.test_interactive.test_native_composition import source_composition


def browser_composition():
    """Original-row source fixture with discriminating order and isolation."""
    stars = DeferredMarkerBatch(
        [150, 250, 350, 250, 79, 525, 81, 500],
        [150, 180, 230, 180, 100, 345, 61, 280],
        [22, 30, 24, 14, 10, 12, 8, 18],
        ["#dc2626", "#2563eb", "#16a34a", "#f59e0b"] * 2,
        [1] * 8, "circle", gid="original-stars",
        attrs={"stroke": "none"},
        metadata=[{"object_id": f"original:{i}", "name": f"Source {i}"} for i in range(8)],
        dense=True,
    )
    clip = {"clip-path": "url(#source-clip)"}
    svg = e.SVG(width=640, height=420, children=[
        e.Defs(children=[e.LinearGradient(id="source-gradient", x1=0, y1=0, x2=1, y2=1,
            children=[e.Stop(offset=0, attrs={"stop-color": "#dc2626"}),
                      e.Stop(offset=1, attrs={"stop-color": "#2563eb"})]),
            e.ClipPath(id="source-clip", children=[
            e.Rectangle(x=80, y=60, width=440, height=280),
        ])]),
        e.Rectangle(id="background", x=0, y=0, width=640, height=420,
                    attrs={"fill": "#ffffff", "stroke": "none"}),
        e.Group(id="stars-run", attrs=clip, children=[stars]),
        e.Line(id="fixed-tick", x1=230, y1=180, x2=270, y2=180,
               attrs={"stroke": "#111111", "stroke-width": 8}),
        e.Text(id="fixed-label", x=100, y=365, text="Fixed label",
               attrs={"font-size": 18, "font-family": "Inter", "fill": "#111111"}),
        e.Group(id="late-run", attrs=clip, children=[
            e.Line(id="late-line", x1=245, y1=150, x2=245, y2=210,
                   attrs={"stroke": "#a855f7", "stroke-width": 5}),
        ]),
        e.Group(id="outer-isolation", attrs={"opacity": 0.5}, children=[
            e.Rectangle(id="before-nested", x=390, y=95, width=80, height=70,
                        attrs={"fill": "#dc2626"}),
            e.Group(id="nested-isolation", attrs={"opacity": 0.5}, children=[
                e.Rectangle(id="inside-nested", x=410, y=115, width=80, height=70,
                            attrs={"fill": "#2563eb"}),
            ]),
            e.Rectangle(id="after-nested", x=430, y=135, width=80, height=70,
                        attrs={"fill": "#16a34a"}),
            e.Group(id="mixed-moving-run", attrs=clip, children=[
                e.Line(id="mixed-moving-line", x1=400, y1=155, x2=480, y2=155,
                       attrs={"stroke": "#111111", "stroke-width": 4}),
            ]),
            e.Text(id="attached", x=365, y=215, text="Attached",
                   data_anchor=(350, 230), attrs={"font-size": 16, "font-family": "Inter"}),
        ]),
        e.Group(id="clipped-isolation", attrs={**clip, "opacity": 0.6}, children=[
            e.Rectangle(id="clipped-fill", x=65, y=45, width=40, height=40,
                        attrs={"fill": "#38bdf8", "stroke": "#0c4a6e", "stroke-width": 4}),
            e.Circle(id="clipped-glyph", cx=100, cy=80, r=15,
                     attrs={"fill": "#e879f9"}),
        ]),
        e.Text(id="fixed-title", x=320, y=28, text="Source preorder",
               attrs={"font-size": 22, "font-family": "Inter", "text-anchor": "middle"}),
        e.Rectangle(id="fixed-gradient", x=390, y=300, width=110, height=60,
                    attrs={"fill": "url(#source-gradient)"}),
        e.Group(id="data-gradient-run", attrs=clip, children=[
            e.Ellipse(id="data-gradient", cx=450, cy=270, rx=35, ry=18,
                      attrs={"fill": "url(#source-gradient)"}),
        ]),
    ])
    return Composition(svg, {"axes": RegionPlacement(80, 60, 440, 280)})


def opted(composition):
    assert "native_paint_surface" in {f.name for f in fields(Composition)}, (
        "missing explicit internal Composition native paint surface"
    )
    return replace(composition, native_paint_surface="unified-leaf")


def plain(value):
    return json.loads(json.dumps(value, default=lambda v: dict(v) if hasattr(v, "keys") else list(v)))


def test_typed_source_order_opt_in_export_and_default_refusal(tmp_path):
    source = source_composition()
    before = source.svg.render()
    default = compile_composition(source)
    scene = compile_composition(opted(source))
    assert scene.native_display["version"] == 3
    assert scene.native_display["paint_surface"] == "unified-leaf"
    assert set(scene.native_display) == {"version", "nodes", "definitions", "paint_surface"}
    assert scene.native_display["nodes"] == default.native_display["nodes"]
    assert [encode_layer_stream(layer) for layer in scene.layers] == [
        encode_layer_stream(layer) for layer in default.layers
    ]
    assert source.svg.render() == before
    preflight_native_html(scene)
    with pytest.raises(NotImplementedError, match="interleaved paint planes"):
        preflight_native_html(default)
    with pytest.raises(NotImplementedError, match="unified-leaf"):
        render_native_figure(scene)
    result = export_scene_html(scene, tmp_path / "unified.html")
    assert json.loads(result.manifest_bytes)["minimum_loader_version"] == "1.4"


@pytest.mark.parametrize("mode", [False, True, "", "other", [], {}])
def test_only_exact_internal_mode_is_accepted(mode):
    source = opted(source_composition())
    with pytest.raises(ValueError, match="native_paint_surface"):
        compile_composition(replace(source, native_paint_surface=mode))


@pytest.mark.parametrize("change", [
    lambda d: d.pop("paint_surface"),
    lambda d: d.update(paint_surface=None),
    lambda d: d.update(paint_surface="other"),
    lambda d: d.update(version=True),
    lambda d: d.update(version=2),
    lambda d: d.update(extra=1),
    lambda d: d.update(__proto__={}),
    lambda d: d["nodes"][-2]["geometry"]["attachment"].update(extra=1),
])
def test_unified_envelope_is_strict(change):
    scene = compile_composition(opted(source_composition()))
    descriptor = plain(scene.native_display)
    change(descriptor)
    with pytest.raises(ValueError):
        validate_native_display(descriptor, [layer.id for layer in scene.layers])


@pytest.mark.parametrize("version", [1, 2])
def test_default_envelopes_reject_even_null_mode(version):
    scene = compile_composition(source_composition(text=version == 2))
    descriptor = plain(scene.native_display)
    descriptor["paint_surface"] = None
    with pytest.raises(ValueError, match="envelope"):
        validate_native_display(descriptor, [layer.id for layer in scene.layers])


def test_visible_sparse_batch_refuses_before_export(tmp_path):
    source = source_composition()
    source.svg.children[1].children[0].dense = False
    scene = compile_composition(opted(source))
    with pytest.raises(NotImplementedError, match="unified-leaf.*visible sparse"):
        export_scene_html(scene, tmp_path / "refused.html")
    assert not (tmp_path / "refused.html").exists()


@pytest.mark.parametrize("version", [1, 2])
def test_default_pre_edit_raw_bytes_are_unchanged(tmp_path, version):
    snapshot = json.loads((Path(__file__).parent / "fixtures/native-unified-default-bytes.json").read_text())
    expected = snapshot["cases"][str(version)]
    source = source_composition(opacity=False, text=version == 2)
    source.svg.children.pop(3)
    scene = compile_composition(source)
    result = export_scene_html(scene, tmp_path / f"native{version}.html")
    assert result.manifest_bytes == expected["manifest"].encode()
    assert plain(scene.native_display) == expected["descriptor"]
    assert source.svg.render() == expected["svg"]
    assert [encode_layer_stream(layer) for layer in scene.layers] == [
        base64.b64decode(value) for value in expected["arrow"]
    ]
