"""Fixed glyph v4 wire admission, loader floors, and Figure refusal."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from starplot.interactive.native_display import validate_native_display
from starplot.interactive.native_html import preflight_native_html
from starplot.interactive.native_plotly import render_native_figure
from starplot.interactive.native_walker import compile_composition
from starplot.interactive.scene_manifest import SceneManifestModel, _plain_json_value
from starplot.interactive.web_export import export_scene_html
from tests.test_interactive.test_native_composition import source_composition
from tests.test_interactive.test_native_image import composition as image_composition


def _fixture(surface="classic"):
    composition = source_composition(opacity=False)
    composition.svg.children.pop(2)  # remove interleaved paper tick
    scene = compile_composition(composition)
    descriptor = _plain_json_value(scene.native_display)
    descriptor.update(version=4, paint_surface=surface)
    _glyph(descriptor)["geometry"]["fixed_anchor"] = [10, 88]
    return scene, descriptor


def _glyph(descriptor):
    return next(
        node for node in descriptor["nodes"] if node["source_id"] == "late-line"
    )


@pytest.mark.parametrize("surface", ["classic", "unified-leaf"])
def test_v4_export_loader_floor_and_v2_text_attachment_compatibility(tmp_path, surface):
    scene, descriptor = _fixture(surface)
    scene = replace(scene, native_display=descriptor)
    preflight_native_html(scene)
    with pytest.raises(
        NotImplementedError, match="fixed glyph anchor requires native HTML"
    ):
        render_native_figure(scene)
    exported = export_scene_html(scene, tmp_path / "fixed.html")
    manifest = json.loads(exported.manifest_bytes)
    assert manifest["minimum_loader_version"] == "1.7"
    wire = manifest["extensions"]["native_display"]
    assert wire["paint_surface"] == surface
    assert wire["version"] == 4
    assert _glyph(wire)["geometry"]["fixed_anchor"] == [10, 88]
    assert any("attachment" in node["geometry"] for node in wire["nodes"])
    SceneManifestModel.model_validate(manifest)

    tampered = deepcopy(manifest)
    _glyph(tampered["extensions"]["native_display"])["geometry"]["fixed_anchor"][0] += 1
    with pytest.raises(ValueError, match="hash"):
        SceneManifestModel.model_validate(tampered)
    for floor in ("1.4", "1.6"):
        lowered = dict(manifest, minimum_loader_version=floor)
        with pytest.raises(
            ValueError, match="version 4 requires minimum loader version 1.7"
        ):
            SceneManifestModel.model_validate(lowered)


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.pop("paint_surface"),
        lambda d: d.update(paint_surface="other"),
        lambda d: d.update(paint_surface=None),
        lambda d: d.update(version=2),
        lambda d: d.update(version=3),
        lambda d: d.update(version=True),
        lambda d: _glyph(d)["geometry"].update(fixed_anchor=[True, 1]),
        lambda d: _glyph(d)["geometry"].update(fixed_anchor=[1, float("inf")]),
        lambda d: _glyph(d)["geometry"].update(fixed_anchor=[1, float("nan")]),
        lambda d: _glyph(d)["geometry"].update(fixed_anchor=[1]),
        lambda d: _glyph(d)["geometry"].update(fixed_anchor=[1, 2, 3]),
        lambda d: _glyph(d)["geometry"].update(fixed_anchor={"x": 1, "y": 2}),
        lambda d: _glyph(d).update(
            kind="text",
            geometry={
                "x": 1,
                "y": 2,
                "text": "label",
                "fixed_anchor": [1, 2],
            },
        ),
        lambda d: next(n for n in d["nodes"] if n["id"] == _glyph(d)["parent"])[
            "attrs"
        ].pop("clip-path"),
    ],
)
def test_descriptor_refuses_invalid_v4_anchors_and_envelope(change):
    scene, descriptor = _fixture()
    change(descriptor)
    with pytest.raises(ValueError):
        validate_native_display(descriptor, [layer.id for layer in scene.layers])


@pytest.mark.parametrize(
    "kind,geometry",
    [
        ("line", {"x1": 1, "y1": 2, "x2": 2, "y2": 3}),
        ("polyline", {"points": [[1, 2], [2, 3]]}),
        ("polygon", {"points": [[1, 2], [2, 3], [1, 3]]}),
        ("rect", {"x": 1, "y": 2, "width": 4, "height": 5}),
        ("circle", {"cx": 1, "cy": 2, "r": 3}),
        ("ellipse", {"cx": 1, "cy": 2, "rx": 3, "ry": 4}),
    ],
)
def test_fixed_anchor_geometry_kinds_are_explicitly_bounded(kind, geometry):
    scene, descriptor = _fixture()
    _glyph(descriptor).update(kind=kind, geometry={**geometry, "fixed_anchor": [1, 2]})
    validate_native_display(descriptor, [layer.id for layer in scene.layers])


@pytest.mark.parametrize(
    "field,value",
    [
        ("clip_id", None),
        ("clip_id", "other"),
        ("coordinate_space", "paper"),
    ],
)
def test_manifest_fixed_anchor_matches_layer_clip_and_plane(tmp_path, field, value):
    scene, descriptor = _fixture()
    scene = replace(scene, native_display=descriptor)
    exported = export_scene_html(scene, tmp_path / "fixed.html")
    manifest = json.loads(exported.manifest_bytes)
    leaf = _glyph(manifest["extensions"]["native_display"])
    next(layer for layer in manifest["layers"] if layer["id"] == leaf["layer"])[
        field
    ] = value
    with pytest.raises(
        ValueError, match="fixed glyph requires a clipped data glyph leaf"
    ):
        SceneManifestModel.model_validate(manifest)


def test_v4_coexists_with_image_floor(tmp_path):
    scene = compile_composition(image_composition())
    descriptor = _plain_json_value(scene.native_display)
    descriptor.update(version=4, paint_surface="classic")
    node = descriptor["nodes"][-1]
    assert node["kind"] == "rect"
    node["geometry"]["fixed_anchor"] = [125, 175]
    scene = replace(scene, native_display=descriptor)
    export = export_scene_html(scene, tmp_path / "image-fixed.html")
    manifest = json.loads(export.manifest_bytes)
    assert manifest["minimum_loader_version"] == "1.7"
    assert any(layer["kind"] == "image" for layer in manifest["layers"])
    SceneManifestModel.model_validate(manifest)
