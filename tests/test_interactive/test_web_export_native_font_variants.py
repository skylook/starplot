"""Native text must use the same shipped faces as legacy font requests."""

import base64
import hashlib
import json
import re
from dataclasses import replace

import pytest

from starplot.interactive.native_walker import compile_composition
from starplot.interactive.web_export import (
    _FONT_ASSETS,
    _font_assets,
    export_scene_html,
)
from starplot.svg import elements as e
from starplot.svg.layout import Composition, RegionPlacement


def test_bundled_inter_bold_is_available_to_native_layout_without_system_fonts(monkeypatch):
    from starplot.svg import fonts

    monkeypatch.setattr(fonts.sys, "platform", "darwin")
    monkeypatch.setattr(fonts, "FONTS_PATH", _FONT_ASSETS / "absent")
    assert _FONT_ASSETS / "Inter-Bold.ttf" in fonts.get_font_filenames()


def native_scene(family="Inter", weight=400, style="normal", *, inherited=False):
    attrs = {"font-family": family, "font-weight": weight, "font-style": style}
    text = e.Text(x=20, y=30, text="Native face", attrs={} if inherited else attrs)
    children = [e.Group(attrs=attrs, children=[text])] if inherited else [text]
    return compile_composition(Composition(
        e.SVG(width=240, height=80, children=children),
        {"axes": RegionPlacement(0, 0, 240, 80)},
    ))


@pytest.mark.parametrize("inherited", [False, True])
@pytest.mark.parametrize(("family", "weight", "style", "filename"), [
    ("Inter", 200, "normal", "Inter-ExtraLight.ttf"),
    ("Inter", 700, "normal", "Inter-Bold.ttf"),
    ("Inter", 800, "normal", "Inter-ExtraBold.ttf"),
    ("Inter", 700, "italic", "Inter-BoldItalic.ttf"),
    ("GFS Didot", 400, "normal", "GFSDidot-Regular.ttf"),
])
@pytest.mark.parametrize("mode", ["inline", "external", "remote"])
def test_normal_export_delivers_requested_native_face(tmp_path, inherited, family,
                                                       weight, style, filename, mode):
    scene = native_scene(family, weight, style, inherited=inherited)
    css, loads = _font_assets(scene, None, "")
    css_family = "Inter" if family == "Inter" else "'GFS Didot'"
    assert f"{style} {weight} 12px {css_family}" in json.loads(loads)
    source = (_FONT_ASSETS / filename if family == "Inter" else
              _FONT_ASSETS.parent / "gfs-didot" / filename)
    exported = export_scene_html(
        scene, tmp_path / f"{mode}.html", data_mode=mode,
        library_mode="directory" if mode == "external" else "inline",
        data_url="http://127.0.0.1:8765/external.scene/manifest.json",
    )
    html = exported.html_path.read_text()
    assert html.index("document.fonts.load") < html.index("StarplotScene.renderScene(")
    assert base64.b64encode(source.read_bytes()).decode() in css
    license_source = _FONT_ASSETS / "LICENSE.txt" if family == "Inter" else source.parent / "OFL.txt"
    assert license_source.read_text() in html
    if mode == "external":
        font_dir = exported.bundle_path / "assets/fonts"
        assert (font_dir / filename).read_bytes() == source.read_bytes()
        license_name = "LICENSE.txt" if family == "Inter" else "GFSDidot-OFL.txt"
        # Preserve the existing bundled-license newline normalization policy.
        assert (font_dir / license_name).read_bytes() == license_source.read_text().encode()
    else:
        payloads = re.findall(r"data:font/ttf;base64,([A-Za-z0-9+/=]+)", html)
        assert source.read_bytes() in [base64.b64decode(value) for value in payloads]


@pytest.mark.parametrize("family", ["Inter", "GFS Didot", "Unknown Family"])
@pytest.mark.parametrize("weight", [200, 300, 400, 500, 600, 700, 800, 900,
                                    "bold", "heavy", "nonsense"])
@pytest.mark.parametrize("style", ["normal", "italic", "oblique"])
def test_native_and_legacy_requests_share_selector(family, weight, style):
    native = native_scene(family, weight, style)
    legacy = replace(native_scene(), style_info={
        "label_font_name": family, "label_font_weight": weight,
        "label_font_style": style,
    })
    assert _font_assets(native, None, "") == _font_assets(legacy, None, "")


def test_nontext_and_empty_groups_do_not_request_native_faces():
    svg = e.SVG(width=240, height=80, children=[
        e.Group(attrs={"font-family": "Inter", "font-weight": 800}, children=[
            e.Circle(cx=30, cy=30, r=5),
            e.Text(x=20, y=60, text="Regular override", attrs={"font-weight": 400}),
        ]),
        e.Group(attrs={"font-family": "GFS Didot"}),
    ])
    scene = compile_composition(Composition(svg, {"axes": RegionPlacement(0, 0, 240, 80)}))
    css, loads = _font_assets(scene, None, "")
    assert loads == '["normal 400 12px Inter"]'
    assert hashlib.sha256(css.encode()).hexdigest() == (
        "75b0eb5954d4dffaca124328add1e56bb0a72b19a34c693c59813b81c29f0fac"
    )


def test_mixed_native_legacy_requests_dedupe_actual_face():
    scene = replace(native_scene(weight=700), style_info={"font_weight": "bold"})
    css, loads = _font_assets(scene, None, "")
    assert json.loads(loads) == ["normal 400 12px Inter", "normal 700 12px Inter"]
    assert css.count("font-weight:700;") == 1


def test_delivery_modes_preserve_canonical_scene_and_arrow(tmp_path):
    scene = native_scene(weight=800, inherited=True)
    exports = [export_scene_html(
        scene, tmp_path / f"{mode}.html", data_mode=mode,
        library_mode="directory" if mode == "external" else "inline",
        data_url="http://127.0.0.1:8765/external.scene/manifest.json",
    ) for mode in ["inline", "external", "remote"]]
    assert len({result.scene_hash for result in exports}) == 1
    assert all(result.manifest_bytes == exports[0].manifest_bytes for result in exports)
    assert all(result.layer_bytes == exports[0].layer_bytes for result in exports)
