"""The native overlay remains one image between live vector layers."""

import base64
import io
import json
from dataclasses import replace

import pyarrow as pa
import pytest
from PIL import Image

from starplot.interactive.canvas import RecordingCanvas
from starplot.interactive.native_image import MAX_IMAGES
from starplot.interactive.native_plotly import render_native_figure
from starplot.interactive.native_walker import compile_composition
from starplot.interactive.scene_manifest import SceneManifestModel, _declared_scene_hash
from starplot.interactive.web_export import export_scene_html
from starplot.svg import elements as e
from starplot.svg.layout import Composition, RegionPlacement
from tests.test_interactive.test_canvas_bridge import canvas


def overlay():
    image = Image.new("RGBA", (32, 32), "blue")
    image.paste("red", (0, 0, 32, 16))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()


def test_native_export_does_not_change_callers_arrow_memory_pool(tmp_path, monkeypatch):
    c = canvas(RecordingCanvas)
    c.image(overlay(), 0, 0, 64, 48, zorder=2)
    scene = c.compile_scene()
    calls = []
    monkeypatch.setattr(pa, "set_memory_pool", calls.append)
    with pytest.raises(ValueError):
        export_scene_html(scene, tmp_path / "invalid.json")
    result = export_scene_html(scene, tmp_path / "valid.html", data_mode="inline")
    assert result.manifest_bytes
    assert calls == []


@pytest.mark.parametrize("mode", ["inline", "external"])
def test_canvas_image_roundtrip(mode, tmp_path):
    c = canvas(RecordingCanvas)
    uri = overlay()
    c.image(uri, 0, 0, 64, 48, zorder=2, opacity=0.7)
    scene = c.compile_scene()
    node = next(n for n in scene.native_display["nodes"] if n["kind"] == "image")
    layer = next(layer for layer in scene.layers if layer.id == node["layer"])
    assert node["attrs"]["opacity"] == 0.7
    assert layer.data["png"].tobytes() == base64.b64decode(uri.split(",")[1])
    assert layer.clip_id and not layer.hover_fields
    with pytest.raises(NotImplementedError, match="image overlay"):
        render_native_figure(scene)
    result = export_scene_html(
        scene,
        tmp_path / "chart.html",
        data_mode=mode,
        library_mode="inline" if mode == "inline" else "directory",
    )
    assert uri.encode() not in result.manifest_bytes
    manifest = json.loads(result.manifest_bytes)
    assert manifest["minimum_loader_version"] == "1.6"
    for incompatible in ("1.5", "1.7"):
        manifest["minimum_loader_version"] = incompatible
        with pytest.raises(ValueError, match="image"):
            SceneManifestModel.model_validate(manifest)
    manifest["extensions"]["native_display"].update(version=4, paint_surface="classic")
    manifest["minimum_loader_version"] = "1.7"
    manifest["content_hash"] = _declared_scene_hash(
        manifest, [layer["content_hash"] for layer in manifest["layers"]]
    )
    SceneManifestModel.model_validate(manifest)
    manifest["minimum_loader_version"] = "1.6"
    with pytest.raises(ValueError, match="image"):
        SceneManifestModel.model_validate(manifest)


@pytest.mark.parametrize(
    "uri",
    [
        "https://example.org/image.png",
        "data:image/svg+xml;base64,PHN2Zy8+",
        "data:image/png;base64,AA==",
        "data:image/png;base64,not!base64",
    ],
)
def test_reject_non_native_image(uri):
    c = canvas(RecordingCanvas)
    c.image(uri, 0, 0, 32, 32, 0)
    with pytest.raises(NotImplementedError, match="PNG"):
        c.compile_scene()


def test_excess_images_rejected_before_decoding():
    c = canvas(RecordingCanvas)
    for _ in range(MAX_IMAGES):
        c.image(overlay(), 0, 0, 32, 32, 0)
    c.image("not a PNG", 0, 0, 32, 32, 0)
    with pytest.raises(NotImplementedError, match="image overlay budget"):
        c.compile_scene()


def test_reject_oversized_header_before_decode():
    data = bytearray(base64.b64decode(overlay().split(",")[1]))
    data[16] = 1
    c = canvas(RecordingCanvas)
    c.image("data:image/png;base64," + base64.b64encode(data).decode(), 0, 0, 32, 32, 0)
    with pytest.raises(NotImplementedError, match="PNG dimensions"):
        c.compile_scene()


def composition():
    clip = e.ClipPath(
        id="frame", children=[e.Rectangle(x=40, y=40, width=240, height=160)]
    )
    svg = e.SVG(
        width=320,
        height=240,
        children=[
            e.Defs(children=[clip]),
            e.Rectangle(x=0, y=0, width=320, height=240, attrs={"fill": "white"}),
            e.Group(
                attrs={"clip-path": "url(#frame)"},
                children=[
                    e.Rectangle(
                        x=40, y=40, width=240, height=160, attrs={"fill": "green"}
                    ),
                    e.Image(
                        x=0,
                        y=35,
                        width=170,
                        height=110,
                        attrs={
                            "transform": "translate(10,20)",
                            "href": overlay(),
                            "preserveAspectRatio": "none",
                        },
                    ),
                    e.Rectangle(
                        x=125, y=65, width=20, height=20, attrs={"fill": "yellow"}
                    ),
                ],
            ),
        ],
    )
    return Composition(svg, {"axes": RegionPlacement(40, 40, 240, 160)})


@pytest.mark.parametrize("surface", [None, "unified-leaf"])
def test_chromium_image_affine_clip_and_order(tmp_path, surface):
    from tests.test_interactive.test_paint_order_parity import (
        _client_point,
        _open_rendered,
        _pixel_at,
        _system_chrome,
    )

    chart = replace(composition(), native_paint_surface=surface)
    path = tmp_path / "image.html"
    reference = tmp_path / "image.svg"
    reference.write_text(chart.svg.render(), encoding="utf-8")
    export_scene_html(
        compile_composition(chart), path, data_mode="inline", library_mode="inline"
    )
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=_system_chrome())
        page = browser.new_page(viewport={"width": 640, "height": 480})
        points = [
            (30, 80, (255, 255, 255)),
            (90, 80, (255, 0, 0)),
            (90, 130, (0, 0, 255)),
            (135, 75, (255, 255, 0)),
            (185, 80, (0, 128, 0)),
        ]
        _open_rendered(page, reference)
        for x, y, color in points:
            assert _pixel_at(page, {"x": x, "y": y}) == color
        _open_rendered(page, path)

        def pixels():
            for x, y, color in points:
                assert _pixel_at(page, _client_point(page, x, 240 - y)) == color

        pixels()
        page.evaluate(
            "Plotly.relayout('starplot-chart', {'xaxis.range':[20,220], 'yaxis.range':[30,225],width:410,height:260})"
        )
        pixels()
        start = _client_point(page, 90, 160)
        page.mouse.move(start["x"], start["y"])
        page.mouse.down()
        page.mouse.move(start["x"] + 28, start["y"], steps=8)
        page.mouse.up()
        page.mouse.move(1, 1)
        page.wait_for_function(
            "document.getElementById('starplot-chart')._fullLayout.xaxis.range[0] < 19"
        )
        assert _client_point(page, 90, 160)["x"] > start["x"] + 20
        pixels()
        browser.close()
