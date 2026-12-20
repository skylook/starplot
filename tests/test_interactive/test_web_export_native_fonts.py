"""Exact local native font delivery; synthetic font bytes are test-only."""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import replace
from html.parser import HTMLParser

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

from starplot.interactive.native_walker import compile_composition
from starplot.interactive.web_export import _font_assets, export_scene_html
from starplot.svg import elements as e
from starplot.svg import fonts
from starplot.svg.layout import Composition, RegionPlacement


def native_scene(family="DejaVu Serif", *, weight=400, style="normal", inherited=False):
    attrs = {"font-family": family, "font-weight": weight, "font-style": style,
             "font-size": 10, "fill": "white"}
    text = e.Text(id="source-label", x=15, y=25, text="AB", attrs={} if inherited else attrs)
    children = [e.Group(attrs=attrs, children=[text])] if inherited else [text]
    return compile_composition(Composition(
        e.SVG(width=180, height=100, children=children),
        {"axes": RegionPlacement(10, 10, 160, 80)},
    ))


@pytest.fixture
def local_regular_font(tmp_path, monkeypatch):
    """Generate a valid tiny face, not a redistributed or substituted product font."""
    directory = tmp_path / "local-fonts"
    directory.mkdir()
    source = directory / "DejaVuSerif.ttf"
    builder = FontBuilder(1000, isTTF=True)
    glyph_order = [".notdef", "A", "B"]
    builder.setupGlyphOrder(glyph_order)
    builder.setupCharacterMap({65: "A", 66: "B"})
    glyphs = {}
    for name in glyph_order:
        pen = TTGlyphPen(None)
        pen.moveTo((100, 0))
        pen.lineTo((100, 700))
        pen.lineTo((500, 700))
        pen.lineTo((500, 0))
        pen.closePath()
        glyphs[name] = pen.glyph()
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics({name: (600, 100) for name in glyph_order})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": "DejaVu Serif", "styleName": "Regular",
                            "uniqueFontIdentifier": "Starplot synthetic font fixture",
                            "fullName": "DejaVu Serif", "psName": "DejaVuSerif"})
    builder.setupOS2(usWeightClass=400, fsSelection=0x40,
                     sTypoAscender=800, sTypoDescender=-200,
                     usWinAscent=800, usWinDescent=200)
    builder.setupPost()
    builder.save(source)
    license_file = directory / "LICENSE_DEJAVU"
    license_file.write_text("Synthetic test-only face license, not product font bytes.\n")
    monkeypatch.setattr(fonts, "get_font_paths", lambda: [directory])
    fonts.build_font_index.cache_clear()
    assert fonts.build_font_index()[("dejavu serif", 400, False)] == source
    try:
        yield source, license_file
    finally:
        fonts.build_font_index.cache_clear()


@pytest.mark.parametrize("mode", ["inline", "external", "remote"])
@pytest.mark.parametrize("inherited", [False, True])
def test_native_exact_face_is_delivered_and_awaited(tmp_path, local_regular_font, mode, inherited):
    source, license_file = local_regular_font
    library = "directory" if mode == "external" else "inline"
    exported = export_scene_html(native_scene(inherited=inherited), tmp_path / f"{mode}.html",
                                 data_mode=mode, library_mode=library,
                                 data_url="http://127.0.0.1:8765/scene")
    html = exported.html_path.read_text()
    assert "font-family:'DejaVu Serif'" in html
    assert "normal 400 12px 'DejaVu Serif'" in html
    assert '.starplot-native-leaf text[font-family="DejaVu Serif"]' in html
    assert '{text-rendering:geometricPrecision}' in html
    assert license_file.read_text() in html
    assert html.index("document.fonts.load") < html.index("StarplotScene.renderScene(")
    if mode == "external":
        delivered = exported.bundle_path / "assets/fonts/DejaVuSerif.ttf"
        assert delivered.read_bytes() == source.read_bytes()
        assert (delivered.parent / "LICENSE_DEJAVU").read_bytes() == license_file.read_bytes()
    else:
        payloads = re.findall(r"data:font/ttf;base64,([A-Za-z0-9+/=]+)", html)
        assert source.read_bytes() in [base64.b64decode(payload) for payload in payloads]
    # Exported scene/manifest must not disclose local source/environment paths.
    assert str(source) not in html
    assert str(source) not in exported.manifest_bytes.decode()


def test_legacy_explicit_exact_font_uses_same_delivery(local_regular_font):
    source, _ = local_regular_font
    scene = native_scene("Inter")
    legacy = replace(scene, native_display=None,
                     style_info={"font_name": "DejaVu Serif", "font_weight": 400})
    css, loads = _font_assets(legacy, None, "")
    assert "font-family:'DejaVu Serif'" in css
    assert base64.b64encode(source.read_bytes()).decode() in css
    assert "DejaVu Serif" in loads


def test_requested_missing_local_face_refuses_instead_of_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(fonts, "build_font_index", dict)
    with pytest.raises((ValueError, FileNotFoundError), match="DejaVu Serif"):
        export_scene_html(native_scene(), tmp_path / "missing.html",
                          data_mode="inline", library_mode="inline")


def test_requested_face_without_license_refuses(tmp_path, local_regular_font):
    _, license_file = local_regular_font
    license_file.unlink()
    with pytest.raises((ValueError, FileNotFoundError), match="LICENSE_DEJAVU"):
        export_scene_html(native_scene(), tmp_path / "unlicensed.html",
                          data_mode="inline", library_mode="inline")


@pytest.mark.parametrize(("weight", "style"), [
    (700, "normal"), (400, "italic"), (400, "oblique"),
])
def test_unavailable_exact_variant_is_not_silently_regular(tmp_path, local_regular_font, weight, style):
    with pytest.raises(ValueError, match="DejaVu Serif"):
        export_scene_html(native_scene(weight=weight, style=style), tmp_path / "variant.html",
                          data_mode="inline", library_mode="inline")


def test_default_font_css_and_loads_remain_byte_identical():
    css, loads = _font_assets(native_scene("Inter"), None, "")
    assert hashlib.sha256(css.encode()).hexdigest() == (
        "75b0eb5954d4dffaca124328add1e56bb0a72b19a34c693c59813b81c29f0fac"
    )
    assert loads == '["normal 400 12px Inter"]'


def test_stale_registry_mapping_refuses_wrong_face(local_regular_font):
    source, _ = local_regular_font
    from fontTools.ttLib import TTFont

    with TTFont(source) as font:
        font["OS/2"].usWeightClass = 700
        font.save(source)
    assert fonts.build_font_index()[("dejavu serif", 400, False)] == source
    with pytest.raises(ValueError, match="DejaVu Serif"):
        _font_assets(native_scene(), None, "")


def test_empty_local_license_refuses(local_regular_font):
    _, license_file = local_regular_font
    license_file.write_text(" \n")
    with pytest.raises(ValueError, match="LICENSE_DEJAVU"):
        _font_assets(native_scene(), None, "")


def test_effective_native_attrs_preserve_dashed_variant(local_regular_font):
    scene = native_scene(inherited=True)
    layer = next(layer for layer in scene.layers if layer.style.get("native_attrs"))
    attrs = layer.style["native_attrs"]
    assert attrs["font-family"] == "DejaVu Serif"
    css, _ = _font_assets(scene, None, "")
    assert "font-family:'DejaVu Serif'" in css
    attrs = dict(attrs)
    attrs["font-weight"] = 700
    changed = replace(layer, style={**layer.style, "native_attrs": attrs})
    scene = replace(scene, layers=tuple(
        changed if item is layer else item for item in scene.layers
    ))
    with pytest.raises(ValueError, match="DejaVu Serif.*700"):
        _font_assets(scene, None, "")


def test_legacy_underscored_variant_refuses(local_regular_font):
    scene = replace(native_scene("Inter"), style_info={
        "label_font_name": "DejaVu Serif", "label_font_style": "oblique",
    })
    with pytest.raises(ValueError, match="DejaVu Serif.*oblique"):
        _font_assets(scene, None, "")


@pytest.mark.parametrize("weight", [400.9, True, False, float("inf"), float("nan")])
def test_legacy_noninteger_or_boolean_exact_weight_refuses(local_regular_font, weight):
    scene = replace(native_scene("Inter"), style_info={
        "font_name": "DejaVu Serif", "font_weight": weight,
    })
    with pytest.raises(ValueError, match="DejaVu Serif.*weight"):
        _font_assets(scene, None, "")


@pytest.mark.parametrize("weight", [400, "400", "normal", "regular"])
def test_legacy_regular_weight_spellings_deliver(local_regular_font, weight):
    scene = replace(native_scene("Inter"), style_info={
        "font_name": "DejaVu Serif", "font_weight": weight,
    })
    css, _ = _font_assets(scene, None, "")
    assert "font-family:'DejaVu Serif'" in css


@pytest.mark.parametrize("mode", ["inline", "external", "remote"])
def test_external_license_cannot_break_out_of_html_style(tmp_path, local_regular_font, mode):
    _, license_file = local_regular_font
    license_bytes = (
        b'External license\r\n*/</StYlE><div id="license-html-injection">'
        b'injected</div><style>/*\r\n'
    )
    license_file.write_bytes(license_bytes)
    exported = export_scene_html(
        native_scene(), tmp_path / f"{mode}.html", data_mode=mode,
        library_mode="directory" if mode == "external" else "inline",
        data_url="http://127.0.0.1:8765/scene/manifest.json",
    )

    class MarkupParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.injected = False

        def handle_starttag(self, tag, attrs):
            if ("id", "license-html-injection") in attrs:
                self.injected = True

    html = exported.html_path.read_text()
    parser = MarkupParser()
    parser.feed(html)
    assert not parser.injected
    assert '* /&lt;/StYlE>&lt;div id="license-html-injection">' in html
    if mode == "external":
        assert (exported.bundle_path / "assets/fonts/LICENSE_DEJAVU").read_bytes() == license_bytes
