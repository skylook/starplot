"""Independent source-clone arithmetic and genuine stock source evidence."""

import base64
import hashlib
import io
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest


def api():
    path = (
        Path(__file__).parents[2] / "tools/visual_parity/transformed_svg_reference.py"
    )
    assert path.exists(), "independent transformed-source helper is unavailable"
    from tools.visual_parity import transformed_svg_reference

    return transformed_svg_reference


def state(name="initial", **overrides):
    values = dict(
        name=name,
        source_svg_sha256="0" * 64,
        source_snapshot_sha256="1" * 64,
        x_range=(80.0, 520.0),
        y_range=(80.0, 360.0),
        axes_box_css=(80.0, 60.0, 440.0, 280.0),
        figure_clip_css=(0.0, 0.0, 640.0, 420.0),
        canvas_css=(800, 504),
        paper_scale=(1.0, 1.0),
        paper_policy_id="raw-initial-v1",
        dpr=1,
    )
    values.update(overrides)
    return api().ReferenceState(**values)


def test_helper_available():
    assert callable(api().build_reference)
    assert callable(api().resolve_source_fonts)


def test_data_paper_and_screen_fixed_glyph_arithmetic():
    initial = state()
    assert api().point(api().data_matrix(initial, 420), (150, 150)) == pytest.approx(
        (150, 150)
    )
    pan = state("pan", x_range=(140.0, 580.0), y_range=(100.0, 380.0))
    assert api().point(api().data_matrix(pan, 420), (150, 150)) == pytest.approx(
        (90, 170)
    )
    resize = state(
        "resize",
        axes_box_css=(100.0, 45.0, 550.0, 210.0),
        paper_scale=(1.25, 0.75),
        paper_policy_id="integer-fixture-v1",
    )
    assert api().point(api().data_matrix(resize, 420), (150, 150)) == pytest.approx(
        (187.5, 112.5)
    )
    glyph = api().world_motion("glyph", api().IDENTITY, (150, 150), resize, 420)
    assert api().point(glyph, (144, 144)) == pytest.approx((181.5, 106.5))
    assert api().point(glyph, (156, 156)) == pytest.approx((193.5, 118.5))
    assert api().point(api().data_matrix(resize, 420), (144, 144)) == pytest.approx(
        (180, 108)
    )
    assert api().point(api().data_matrix(resize, 420), (156, 156)) == pytest.approx(
        (195, 117)
    )
    assert api().point(api().paper_matrix(resize), (100, 365)) == pytest.approx(
        (125, 273.75)
    )
    attached = api().world_motion(
        "attached-text", api().IDENTITY, (350, 230), resize, 420
    )
    assert api().point(attached, (365, 215)) == pytest.approx((452.5, 157.5))


def test_local_glyph_and_fractional_initial_calibration():
    local = api().parse_transform("translate(30,40)")
    special = state(
        "zoom",
        x_range=(-2.5, 217.5),
        y_range=(283.5, 423.5),
        axes_box_css=(0.0, 0.0, 440.0, 280.0),
    )
    # D(q)=2q+(5,7), specified independently in final source coordinates.
    glyph = api().world_motion("glyph", local, (10, 20), special, 420)
    assert api().point(glyph, (40, 60)) == pytest.approx((85, 127))
    assert api().point(glyph, (43, 58)) == pytest.approx((88, 125))
    fractional = state(
        x_range=(49.125, 718.725),
        y_range=(37.698437, 481.218437),
        axes_box_css=(49.125, 22.318125, 669.6, 443.52),
        figure_clip_css=(0.0, 0.0, 734.543225, 503.536562),
        canvas_css=(735, 504),
    )
    assert api().point(
        api().data_matrix(fractional, 503.536562), (344.443096, 57.521421)
    ) == pytest.approx((344.443096, 57.521421), abs=1e-10)
    with pytest.raises(ValueError, match="policy"):
        state(paper_policy_id="guess-from-candidate")
    with pytest.raises(ValueError):
        state(x_range=(0, float("nan")))


SOURCE = """from starplot import MapPlot
import copy, logging
from starplot.svg.canvas import Canvas
from starplot.svg.layout import Region
from starplot.svg import elements as e
from starplot.styles import PlotStyle, MarkerStyle
from starplot.projections import PlateCarree, CoordinateReferenceSystem

class Native:
    def __init__(self):
        style = PlotStyle()
        style.figure.padding = 0
        self.canvas = Canvas(resolution=440, projection=PlateCarree(), bounds=[10,-40,80,40],
            style=style, crs=CoordinateReferenceSystem.WNU, logger=logging.getLogger("source-fixture"))
    def export(self, filename, **kwargs):
        self.canvas.export(filename, **kwargs)

p = Native()
c = p.canvas
def batch(x, y, size, symbol, color, metadata):
    c._emit_marker_batch([x], [y], [size], [color], [1.], MarkerStyle(symbol=symbol), "duplicate", metadata=metadata)
    return c.layout.axes.elements.pop()[1].children[0]
square = batch(150,150,12,"square","#dc2626",None)
ordinary = copy.deepcopy(square)
first = batch(250,180,30,"circle","url(#source-gradient)",[])
late = batch(250,180,14,"circle","#2563eb",None)
c.marker(30,0,MarkerStyle(symbol="satellite",size=30,fill="#16a34a"),metadata={})
satellite = c.layout.axes.elements.pop()[1]
text_attrs = {"font-family":"Inter", "font-weight":400, "font-style":"normal", "font-size":18, "fill":"#111111"}
clip = {"clip-path":"url(#source-clip)"}
defs = e.Defs(children=[
    e.ClipPath(id="source-clip", children=[e.Rectangle(x=80,y=60,width=440,height=280)]),
    e.LinearGradient(id="source-gradient",x1=0,y1=0,x2=1,y2=1, children=[
        e.Stop(offset=0,attrs={"stop-color":"#dc2626"}), e.Stop(offset=1,attrs={"stop-color":"#facc15"})])])
roots = [defs,
    e.Group(id="data-before",attrs=clip,children=[square,
        e.Group(attrs={"transform":"translate(50,0)"},children=[ordinary]),first,
        e.Line(x1=90,y1=90,x2=400,y2=250,attrs={"stroke":"#a855f7","stroke-width":2}),
        e.Line(id="scaled-stroke",x1=50,y1=150,x2=100,y2=160,attrs={"transform":"scale(2)","stroke":"#0f766e","stroke-width":2}),
        e.Line(id="rotated-stroke",x1=90,y1=110,x2=130,y2=120,attrs={"transform":"rotate(10) scale(2)","stroke":"#9f1239","stroke-width":2})]),
    e.Line(id="fixed-tick",x1=230,y1=180,x2=270,y2=180,attrs={"stroke":"#111111","stroke-width":8}),
    e.Group(id="data-after",attrs=clip,children=[late,satellite]),
    e.Group(id="outer-opacity",attrs={"opacity":.5},children=[
        e.Rectangle(x=390,y=95,width=80,height=70,attrs={"fill":"#dc2626"}),
        e.Group(attrs={"opacity":.5},children=[e.Rectangle(x=410,y=115,width=80,height=70,attrs={"fill":"#2563eb"})])]),
    e.Group(id="sliver",attrs=clip,children=[e.Rectangle(x=70,y=75,width=25,height=40,attrs={"fill":"#111111"})]),
    e.SVG(id="nested-viewport",x=540,y=25,width=45,height=35,children=[
        e.Rectangle(id="nested-overflow",x=-10,y=-10,width=70,height=55,attrs={"fill":"#0891b2"})]),
    e.Text(id="fixed-label",x=100,y=365,text="Fixed",attrs=text_attrs),
    e.Text(id="attached",x=365,y=215,text="Attached",data_anchor=(350,230),attrs=text_attrs),
    e.Group(attrs=clip,children=[e.Text(id="halo",x=350,y=100,text="Halo",attrs={**text_attrs,"stroke":"#ffffff","stroke-width":2,"stroke-opacity":1,"paint-order":"stroke fill"})])]
# Approved fixture-only stock Region: interleave unclipped paper and clipped data
# while retaining real Canvas-created glyph objects, Layout.compose and export.
c.layout.axes = Region(width=640,height=420,elements=list(enumerate(roots)))
c.layout.axes_border = Region()
c.style.axes.border = None
c.layout.axes_frame = Region()
p.export("fixture.svg",text_as_path=False)
p.export("fixture-outline.svg",text_as_path=True)
"""


def capture_source(root, source=SOURCE):
    from tools.visual_parity.source_svg_reference import capture_native_exports

    examples = root / "examples"
    (examples / "interactive").mkdir(parents=True)
    original = examples / "fixture.py"
    original.write_text(source)
    paired = source.replace(
        "from starplot import MapPlot",
        "from starplot.interactive import InteractiveMapPlot",
    )
    for stem, mode in (("fixture", "False"), ("fixture-outline", "True")):
        export = f'p.export("{stem}.svg",text_as_path={mode})'
        paired = paired.replace(
            export,
            export
            + f'\np.export_html("{stem}.html",data_mode="inline",library_mode="inline")',
        )
    (examples / "interactive/fixture_interactive.py").write_text(paired)
    return capture_native_exports(original, root / "capture")


@pytest.fixture(scope="module")
def captures(tmp_path_factory):
    return capture_source(tmp_path_factory.mktemp("transformed-source"))


def capture_state(capture, name="initial", **overrides):
    return state(
        name,
        source_svg_sha256=capture.svg_sha256,
        source_snapshot_sha256=hashlib.sha256(
            (Path(capture.svg_path).parent / "source-capture.json").read_bytes()
        ).hexdigest(),
        **overrides,
    )


@pytest.mark.parametrize("mode", [0, 1])
def test_original_roots_metadata_none_motion_text_and_clip_binding(
    captures, tmp_path, mode
):
    capture = captures[mode]
    fonts = api().resolve_source_fonts(capture)
    resize = capture_state(
        capture,
        "resize",
        axes_box_css=(100.0, 45.0, 550.0, 210.0),
        figure_clip_css=(0.0, 0.0, 800.0, 315.0),
        paper_scale=(1.25, 0.75),
        paper_policy_id="integer-fixture-v1",
    )
    artifact = api().build_reference(capture, resize, fonts, tmp_path / "reference")
    source_square = next(
        n
        for n in capture.nodes
        if n.source_call is not None and n.source_call["symbol"] == "square"
    )
    glyph = next(r for r in artifact.routes if r.route == source_square.route)
    assert glyph.motion == "glyph"
    assert api().point(glyph.reference_ctm, (144, 144)) == pytest.approx((181.5, 106.5))
    ordinary = next(
        n
        for n in capture.nodes
        if n.kind == "rect"
        and n.properties == source_square.properties
        and n.source_call is None
    )
    copied = next(r for r in artifact.routes if r.route == ordinary.route)
    assert copied.motion == "data-geometry"
    assert api().point(copied.reference_ctm, (144, 144)) == pytest.approx((242.5, 108))
    attached = next(n for n in capture.nodes if n.source_id == "attached")
    bound = next(r for r in artifact.routes if r.route == attached.route)
    assert api().point(bound.reference_ctm, (365, 215)) == pytest.approx((452.5, 157.5))
    halo = next(n for n in capture.nodes if n.source_id == "halo")
    halo_root = next(r for r in artifact.routes if r.route == halo.route)
    assert halo_root.xml_tag == ("g" if mode else "text")
    assert halo_root.motion == "data-text"
    assert Path(artifact.svg_path).is_file() and Path(artifact.html_path).is_file()
    assert (
        artifact.svg_sha256
        == hashlib.sha256(Path(artifact.svg_path).read_bytes()).hexdigest()
    )
    assert capture.svg_bytes == Path(capture.svg_path).read_bytes()
    with pytest.raises((AttributeError, TypeError)):
        glyph.route[0] = 100


def test_overlay_moves_both_corners_with_data_geometry(tmp_path):
    from PIL import Image

    pixels = io.BytesIO()
    Image.new("RGBA", (8, 4), (20, 50, 100, 200)).save(pixels, format="PNG")
    href = "data:image/png;base64," + base64.b64encode(pixels.getvalue()).decode()
    source = SOURCE.replace(
        "roots = [defs,",
        f"c.image({href!r}, x=10, y=20, width=8, height=4, zorder=3, opacity=0.7)\n"
        "overlay = c.layout.axes.elements.pop()[1]\n"
        'overlay.attrs["transform"] = "translate(10,20)"\n'
        'roots = [defs, e.Group(attrs={**clip,"transform":"translate(90,60)"},children=[overlay]),',
    )
    capture = capture_source(tmp_path / "source", source)[0]
    view = capture_state(
        capture,
        "zoom",
        x_range=(100, 320),
        y_range=(230, 370),
        axes_box_css=(80, 60, 440, 210),
    )
    artifact = api().build_reference(
        capture, view, api().resolve_source_fonts(capture), tmp_path / "reference"
    )
    image = next(r for r in artifact.routes if r.xml_tag == "image")
    assert image.motion == "data-geometry"
    assert api().point(image.reference_ctm, (10, 20)) == pytest.approx((100, 135))
    assert api().point(image.reference_ctm, (18, 24)) == pytest.approx((116, 141))
    clone = ET.parse(artifact.svg_path).getroot()
    for index in image.clone_route:
        clone = clone[index]
    assert clone.get("href") == href
    assert clone.get("preserveAspectRatio") == "none"
    assert float(clone.get("opacity")) == 0.7


@pytest.mark.parametrize(
    "href",
    [
        "https://example.invalid/image.png",
        "file:///tmp/image.png",
        "data:image/svg+xml;base64,PHN2Zy8+",
        "data:image/png;base64,PHN2Zy8+",
        "data:image/png;base64,iVBORw0KGgo=",
        "data:image/png;base64,!!!",
        "",
    ],
)
def test_overlay_rejects_unverified_image_sources(href):
    assert not api()._embedded_png(href)


def test_external_image_stays_blocked_before_writing_reference(tmp_path):
    source = SOURCE.replace(
        "roots = [defs,",
        'c.image("https://example.invalid/image.png", 10, 20, 8, 4, zorder=3)\n'
        "roots = [defs, c.layout.axes.elements.pop()[1],",
    )
    capture = capture_source(tmp_path / "source", source)[0]
    with pytest.raises(ValueError, match="image resource"):
        api().build_reference(
            capture,
            capture_state(capture),
            api().resolve_source_fonts(capture),
            tmp_path / "blocked",
        )
    assert not (tmp_path / "blocked").exists()


def test_non_image_href_stays_blocked(tmp_path):
    source = SOURCE.replace(
        '"stroke":"#111111","stroke-width":8',
        '"stroke":"#111111","stroke-width":8,"href":"https://example.invalid/"',
    )
    capture = capture_source(tmp_path / "source", source)[0]
    with pytest.raises(ValueError, match="resource"):
        api().build_reference(
            capture,
            capture_state(capture),
            api().resolve_source_fonts(capture),
            tmp_path / "blocked",
        )


def test_provenance_font_and_unsupported_source_fail_closed(captures, tmp_path):
    capture = captures[1]
    fonts = api().resolve_source_fonts(capture)
    assert fonts and all(Path(f.path).is_file() for f in fonts)
    with pytest.raises(ValueError, match="hash"):
        api().build_reference(
            capture,
            replace(capture_state(capture), source_svg_sha256="0" * 64),
            fonts,
            tmp_path / "wronghash",
        )
    with pytest.raises(ValueError, match="font"):
        api().build_reference(
            capture,
            capture_state(capture),
            (replace(fonts[0], sha256="0" * 64),),
            tmp_path / "wrongfont",
        )
    with pytest.raises(ValueError, match="font"):
        api().build_reference(
            capture, capture_state(capture), (), tmp_path / "missingfont"
        )
    with pytest.raises(ValueError, match="fractional.*unresolved"):
        api().build_reference(
            replace(capture, width=640.2),
            capture_state(capture, "resize", paper_policy_id="integer-fixture-v1"),
            fonts,
            tmp_path / "fractional",
        )


def test_png_halo_is_one_verified_opaque_root(captures, tmp_path):
    capture = captures[1]
    assert b'transform="None"' in capture.svg_bytes  # Actual stock serialization quirk.
    artifact = api().build_reference(
        capture,
        capture_state(capture),
        api().resolve_source_fonts(capture),
        tmp_path / "halo",
    )
    original = ET.fromstring(capture.svg_bytes)
    clone = ET.parse(artifact.svg_path).getroot()
    halo = next(n for n in capture.nodes if n.source_id == "halo")
    mapped = next(r for r in artifact.routes if r.route == halo.route)
    source_node = original
    cloned_node = clone
    for index in halo.route:
        source_node = source_node[index]
    for index in mapped.clone_route:
        cloned_node = cloned_node[index]
    assert [api()._canonical(c) for c in source_node] == [
        api()._canonical(c) for c in cloned_node
    ]
    assert b'transform="None"' in Path(artifact.svg_path).read_bytes()
    assert not any(
        r.route[: len(halo.route)] == halo.route and len(r.route) > len(halo.route)
        for r in artifact.routes
    )


@pytest.mark.parametrize(
    "transform,admit",
    [("scale(2)", True), ("rotate(30) scale(2)", True), ("scale(2,1)", False)],
)
def test_source_stroke_physical_scale_or_explicit_refusal(tmp_path, transform, admit):
    source = SOURCE.replace(
        'attrs={"stroke":"#a855f7","stroke-width":2}',
        f'attrs={{"stroke":"#a855f7","stroke-width":2,"transform":"{transform}"}}',
    )
    capture = capture_source(tmp_path / "source", source)[0]
    fonts = api().resolve_source_fonts(capture)
    zoom = capture_state(
        capture, "zoom", x_range=(140.0, 360.0), y_range=(170.0, 310.0)
    )
    if not admit:
        with pytest.raises(ValueError, match="BLOCKED.*route.*non-similarity.*stroke"):
            api().build_reference(capture, zoom, fonts, tmp_path / "blocked")
    else:
        artifact = api().build_reference(capture, zoom, fonts, tmp_path / "zoom")
        line = next(n for n in capture.nodes if n.attrs.get("stroke") == "#a855f7")
        route = next(r for r in artifact.routes if r.route == line.route)
        element = ET.parse(artifact.svg_path).getroot()
        for index in route.clone_route:
            element = element[index]
        assert float(element.get("stroke-width")) == pytest.approx(4)
        assert element.get("vector-effect") == "non-scaling-stroke"
        initial = api().build_reference(
            capture, capture_state(capture), fonts, tmp_path / "initial"
        )
        original = ET.parse(initial.svg_path).getroot()
        for index in route.clone_route:
            original = original[index]
        assert original.get("vector-effect") is None
        assert original.get("stroke-width") == "2"


def fractional_source():
    return (
        ("from starplot.settings import settings\nsettings.precision=9\n" + SOURCE)
        .replace(
            "Region(width=640,height=420", "Region(width=734.543225,height=503.536562"
        )
        .replace(
            "x=80,y=60,width=440,height=280",
            "x=49.125,y=22.318125,width=669.6,height=443.52",
        )
        .replace(
            "children=[square,",
            'children=[e.Line(id="tiny",x1=344.043096,y1=57.521421,x2=344.843096,y2=57.521421,attrs={"stroke":"black","stroke-width":.25}),square,',
        )
    )


@pytest.fixture(scope="module")
def fractional_capture(tmp_path_factory):
    return capture_source(
        tmp_path_factory.mktemp("fractional-policy-source"), fractional_source()
    )[0]


def fractional_state(capture, name="initial", **overrides):
    values = dict(
        x_range=(49.125, 718.725),
        y_range=(37.698437, 481.218437),
        axes_box_css=(49.125, 22.318125, 669.6, 443.52),
        figure_clip_css=(0.0, 0.0, 734.543225, 503.536562),
        canvas_css=(735, 504),
    )
    values.update(overrides)
    return capture_state(capture, name, **values)


def fractional_target_state(capture, target, **overrides):
    width, height = target
    values = dict(
        # Source axes and the initial PUBLIC canvas are independent inputs.
        axes_box_css=(
            49.125 * width / 735,
            22.318125 * height / 504,
            669.6 * width / 735,
            443.52 * height / 504,
        ),
        figure_clip_css=(0.0, 0.0, width, height),
        canvas_css=(max(735, width), max(504, height)),
        paper_scale=(width / 734.543225, height / 503.536562),
        paper_policy_id="raw-figure-target-v1",
    )
    values.update(overrides)
    return fractional_state(capture, "resize", **values)


@pytest.mark.parametrize("target", [(919, 378), (600, 700)])
def test_fractional_target_reference_uses_raw_paper_and_public_data_axes(
    fractional_capture, tmp_path, target
):
    capture = fractional_capture
    width, height = target
    fonts = api().resolve_source_fonts(capture)
    before = capture.svg_bytes
    requested = fractional_target_state(capture, target)
    artifact = api().build_reference(capture, requested, fonts, tmp_path / "target")
    assert (capture.width, capture.height) == (734.543225, 503.536562)
    assert Path(capture.svg_path).read_bytes() == before
    assert api().data_matrix(requested, 503.536562) == pytest.approx(
        (width / 735, 0, 0, height / 504, 0, 0), abs=1e-12
    )
    # The y inversion uses the RAW height, not the public 504-pixel frame.
    assert api().point(
        api().data_matrix(requested, 503.536562), (49.125, 503.536562 - 481.218437)
    ) == pytest.approx((49.125 * width / 735, 22.318125 * height / 504))
    paper = api().point(api().paper_matrix(requested), (100, 365))
    assert paper == pytest.approx(
        (100 * width / 734.543225, 365 * height / 503.536562), abs=1e-10
    )
    assert paper != pytest.approx((100 * width / 735, 365 * height / 504), abs=1e-4)
    if target == (919, 378):
        assert paper == pytest.approx((125.1117658868884, 274.0019502297829))
        assert requested.axes_box_css == pytest.approx(
            (61.42295918367347, 16.73859375, 837.2277551020409, 332.64)
        )
    mapped = {r.route: r for r in artifact.routes}
    glyph = next(
        n
        for n in capture.nodes
        if n.source_call and n.source_call["symbol"] == "square"
    )
    route = mapped[glyph.route]
    assert route.motion == "glyph"
    assert api().point(route.reference_ctm, (144, 144)) == pytest.approx(
        (150 * width / 735 - 6, 150 * height / 504 - 6)
    )
    assert api().point(route.reference_ctm, (156, 156)) == pytest.approx(
        (150 * width / 735 + 6, 150 * height / 504 + 6)
    )
    for identity, source_point, expected in (
        ("fixed-label", (100, 365), paper),
        ("attached", (365, 215), (350 * width / 735 + 15, 230 * height / 504 - 15)),
    ):
        node = next(n for n in capture.nodes if n.source_id == identity)
        assert api().point(
            mapped[node.route].reference_ctm, source_point
        ) == pytest.approx(expected)
    tree = ET.parse(artifact.svg_path).getroot()
    assert (int(tree.get("width")), int(tree.get("height"))) == (
        max(735, width),
        max(504, height),
    )
    viewport = tree[1][0]
    assert tuple(float(viewport.get(key)) for key in ("x", "y", "width", "height")) == (
        0,
        0,
        width,
        height,
    )
    clip = next(
        e for e in tree[0] if e.get("id", "").startswith("reference-source-clip")
    )
    assert api().point(
        api().parse_transform(clip.get("transform")), (49.125, 22.318125)
    ) == pytest.approx(requested.axes_box_css[:2])
    assert api().point(
        api().parse_transform(clip.get("transform")), (718.725, 465.838125)
    ) == pytest.approx(
        (
            requested.axes_box_css[0] + requested.axes_box_css[2],
            requested.axes_box_css[1] + requested.axes_box_css[3],
        )
    )
    sidecar = json.loads(Path(artifact.sidecar_path).read_text())
    assert sidecar["state"]["paper_policy_id"] == "raw-figure-target-v1"
    assert sidecar["state"]["paper_scale"] == list(requested.paper_scale)
    assert sidecar["state"]["figure_clip_css"] == [0, 0, width, height]
    assert sidecar["source_svg_sha256"] == hashlib.sha256(before).hexdigest()
    assert sidecar["source_snapshot_sha256"] == requested.source_snapshot_sha256
    assert sidecar["transparent_padding_css"] == [
        max(735, width) - width,
        max(504, height) - height,
    ]
    assert [f["sha256"] for f in sidecar["fonts"]] == [f.sha256 for f in fonts]
    for i, font in enumerate(fonts):
        assert (
            hashlib.sha256(
                (
                    Path(artifact.svg_path).parent
                    / f"source-font-{i}{Path(font.path).suffix}"
                ).read_bytes()
            ).hexdigest()
            == font.sha256
        )


@pytest.mark.parametrize("name", ["initial", "pan", "zoom", "reset"])
def test_fractional_raw_initial_navigation_and_reset_keep_unit_paper(
    fractional_capture, tmp_path, name
):
    capture = fractional_capture
    navigation = {
        "pan": {"x_range": (109.125, 778.725), "y_range": (57.698437, 501.218437)},
        "zoom": {"x_range": (109.125, 443.925), "y_range": (137.698437, 359.458437)},
    }
    requested = fractional_state(capture, name, **navigation.get(name, {}))
    artifact = api().build_reference(
        capture, requested, api().resolve_source_fonts(capture), tmp_path / name
    )
    assert requested.paper_policy_id == "raw-initial-v1"
    assert requested.paper_scale == (1, 1)
    assert requested.figure_clip_css == (0, 0, 734.543225, 503.536562)
    assert requested.canvas_css == (735, 504)
    assert Path(capture.svg_path).read_bytes() == capture.svg_bytes
    if name in ("initial", "reset"):
        original, clone = (
            ET.fromstring(capture.svg_bytes),
            ET.parse(artifact.svg_path).getroot(),
        )
        for route in artifact.routes:
            if route.motion == "container":
                continue
            left, right = original, clone
            for index in route.route:
                left = left[index]
            for index in route.clone_route:
                right = right[index]
            assert left.get("transform") == right.get("transform")


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"paper_scale": (919 / 735, 378 / 504)}, "raw figure target.*scale"),
        (
            {"figure_clip_css": (1, 0, 919, 378), "canvas_css": (920, 504)},
            "raw figure target.*origin",
        ),
        ({"canvas_css": (918, 504)}, "common canvas"),
        ({"canvas_css": (919, 503)}, "common canvas"),
    ],
)
def test_fractional_target_refuses_invalid_policy_before_artifacts(
    fractional_capture, tmp_path, overrides, reason
):
    capture = fractional_capture
    out = tmp_path / "refused"
    with pytest.raises(ValueError, match=reason):
        api().build_reference(
            capture,
            fractional_target_state(capture, (919, 378), **overrides),
            api().resolve_source_fonts(capture),
            out,
        )
    assert not out.exists()


def test_fractional_public_noop_is_not_a_target_policy_witness(
    fractional_capture, tmp_path
):
    capture = fractional_capture
    out = tmp_path / "noop"
    with pytest.raises(ValueError, match="raw figure target.*no-op"):
        api().build_reference(
            capture,
            fractional_target_state(capture, (735, 504)),
            api().resolve_source_fonts(capture),
            out,
        )
    assert not out.exists()
    with pytest.raises(ValueError, match="fractional.*unresolved"):
        api().build_reference(
            capture,
            fractional_target_state(
                capture, (919, 378), paper_policy_id="integer-fixture-v1"
            ),
            api().resolve_source_fonts(capture),
            tmp_path / "integer",
        )


@pytest.mark.parametrize(
    "attribute", ['"opacity":.5', '"clip-path":"url(#source-clip)"', '"fill-opacity":0']
)
def test_png_typed_paint_omissions_are_blocked_not_repaired(tmp_path, attribute):
    source = SOURCE.replace(
        'id="fixed-label",x=100,y=365,text="Fixed",attrs=text_attrs',
        'id="fixed-label",x=100,y=365,text="Fixed",attrs={**text_attrs,'
        + attribute
        + "}",
    )
    capture = capture_source(tmp_path / "source", source)[1]
    with pytest.raises(ValueError, match="BLOCKED.*route.*typed.*paint"):
        api().build_reference(
            capture,
            capture_state(capture),
            api().resolve_source_fonts(capture),
            tmp_path / "blocked",
        )


def test_nested_viewport_translation_clip_and_original_local_frame(captures, tmp_path):
    capture = captures[0]
    artifact = api().build_reference(
        capture,
        capture_state(capture, "pan", x_range=(140.0, 580.0), y_range=(100.0, 380.0)),
        api().resolve_source_fonts(capture),
        tmp_path / "nested",
    )
    node = next(n for n in capture.nodes if n.source_id == "nested-overflow")
    route = next(r for r in artifact.routes if r.route == node.route)
    assert api().point(route.source_ctm, (0, 0)) == pytest.approx((540, 25))
    assert api().point(route.reference_ctm, (0, 0)) == pytest.approx((480, 45))
    viewport = next(r for r in artifact.routes if r.route == node.route[:-1])
    tree = ET.parse(artifact.svg_path).getroot()
    for index in viewport.clone_route:
        tree = tree[index]
    assert tree.tag.endswith("g")
    assert tree.get("clip-path").startswith("url(#reference-source-clip-")


def test_initial_preserves_original_paint_root_transform_spelling(captures, tmp_path):
    capture = captures[0]
    artifact = api().build_reference(
        capture,
        capture_state(capture),
        api().resolve_source_fonts(capture),
        tmp_path / "identity",
    )
    original = ET.fromstring(capture.svg_bytes)
    clone = ET.parse(artifact.svg_path).getroot()
    for mapped in artifact.routes:
        if mapped.motion == "container":
            continue
        left, right = original, clone
        for index in mapped.route:
            left = left[index]
        for index in mapped.clone_route:
            right = right[index]
        assert right.get("transform") == left.get("transform"), mapped.route


def test_source_tree_order_isolation_and_glyph_interiors_are_not_rebuilt(
    captures, tmp_path
):
    capture = captures[0]
    artifact = api().build_reference(
        capture,
        capture_state(
            capture,
            "resize",
            axes_box_css=(100.0, 45.0, 550.0, 210.0),
            figure_clip_css=(0.0, 0.0, 800.0, 315.0),
            paper_scale=(1.25, 0.75),
            paper_policy_id="integer-fixture-v1",
        ),
        api().resolve_source_fonts(capture),
        tmp_path / "tree",
    )
    source = ET.fromstring(capture.svg_bytes)
    clone = ET.parse(artifact.svg_path).getroot()[1][0]
    assert [child.get("id") for child in source[1]] == [
        child.get("id") for child in clone[1]
    ]
    for identity in ("source-gradient", "outer-opacity"):
        left = next(e for e in source.iter() if e.get("id") == identity)
        right = next(e for e in clone.iter() if e.get("id") == identity)
        assert [(e.tag, e.get("opacity")) for e in left.iter()] == [
            (e.tag, e.get("opacity")) for e in right.iter()
        ]
        if identity == "source-gradient":
            assert api()._canonical(left) == api()._canonical(right)
    satellite = next(
        n
        for n in capture.nodes
        if n.source_call and n.source_call["symbol"] == "satellite"
    )
    left, right = source, clone
    for index in satellite.route:
        left, right = left[index], right[index]
    assert [api()._canonical(e) for e in left] == [api()._canonical(e) for e in right]


def test_negative_motion_controls_disagree_with_independent_expected_constants():
    resize = state(
        "resize",
        axes_box_css=(100.0, 45.0, 550.0, 210.0),
        figure_clip_css=(0.0, 0.0, 800.0, 315.0),
        paper_scale=(1.25, 0.75),
        paper_policy_id="integer-fixture-v1",
    )
    wrong_glyph = api().point(api().data_matrix(resize, 420), (144, 144))
    assert wrong_glyph != pytest.approx((181.5, 106.5))
    wrong_ordinary = api().point((1.0, 0.0, 0.0, 1.0, 100.0, -37.5), (144, 144))
    assert wrong_ordinary != pytest.approx((242.5, 108.0))
    assert api().point(api().paper_matrix(resize), (365, 215)) != pytest.approx(
        (452.5, 157.5)
    )
    assert api().point(
        api().data_matrix(
            state("pan", x_range=(140.0, 580.0), y_range=(100.0, 380.0)), 420
        ),
        (100, 365),
    ) != pytest.approx((100, 365))
    assert (80, 60) != pytest.approx((100, 45))  # stale clip boundary
    assert (125, 33.75) != pytest.approx((100, 45))  # twice-applied clip motion


def test_fractional_raw_source_viewport_is_not_rounded_or_stretched(tmp_path):
    capture = capture_source(tmp_path / "source", fractional_source())[0]
    raw = capture_state(
        capture,
        x_range=(49.125, 718.725),
        y_range=(37.698437, 481.218437),
        axes_box_css=(49.125, 22.318125, 669.6, 443.52),
        figure_clip_css=(0.0, 0.0, 734.543225, 503.536562),
        canvas_css=(735, 504),
    )
    artifact = api().build_reference(
        capture, raw, api().resolve_source_fonts(capture), tmp_path / "raw"
    )
    tiny = next(n for n in capture.nodes if n.source_id == "tiny")
    root = next(r for r in artifact.routes if r.route == tiny.route)
    assert api().point(root.reference_ctm, (344.443096, 57.521421)) == pytest.approx(
        (344.443096, 57.521421), abs=1e-10
    )
    tree = ET.parse(artifact.svg_path).getroot()
    viewport = tree[1][0]
    assert float(viewport.get("width")) == 734.543225
    assert float(viewport.get("height")) == 503.536562
    assert tree.get("width") == "735" and tree.get("height") == "504"
    wrong = (735 / 734.543225, 0, 0, 504 / 503.536562, 0, 0)
    assert api().point(wrong, (344.443096, 57.521421)) != pytest.approx(
        (344.443096, 57.521421), abs=1e-4
    )


BROWSER = r'''
import sys
sys.modules["readline"] = None
import hashlib, json, threading, functools
from pathlib import Path
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from playwright.sync_api import sync_playwright
from PIL import Image, ImageChops
config = json.load(sys.stdin)
root = Path(config["root"])
class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        if self.path=="/favicon.ico":
            self.send_response(204);self.end_headers()
        else: super().do_GET()
server = ThreadingHTTPServer(("127.0.0.1",0),functools.partial(Quiet,directory=str(root)))
threading.Thread(target=server.serve_forever,daemon=True).start()
records = []
with sync_playwright() as p:
    # This is an exact source-clone self-equivalence control, not a product
    # performance/rendering test. GPU raster dithering can change even two
    # byte-identical source pages by one color level; keep the exact pixel
    # assertion and use the same explicit software raster path for both.
    raster_args = ["--disable-gpu", "--disable-gpu-rasterization"]
    browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",headless=True,args=raster_args)
    version = browser.version
    for dpr in (1,2):
        context = browser.new_context(viewport={"width":800,"height":504},device_scale_factor=dpr)
        for item in config["pages"]:
            if item.get("dpr", dpr) != dpr: continue
            page = context.new_page()
            page.set_viewport_size(item.get("canvas", {"width":800,"height":504}))
            errors, resources, console, responses = [], [], [], []
            page.on("console",lambda message:console.append({"type":message.type,"text":message.text}))
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.on("requestfailed",lambda request:errors.append(request.url+":"+str(request.failure)))
            page.on("response",lambda value:responses.append(value))
            page.goto("http://127.0.0.1:%d/%s"%(server.server_port,item["path"]),wait_until="networkidle")
            faces = page.evaluate("""async () => {await Promise.all([...document.fonts].map(f=>f.load()));await document.fonts.ready; return [...document.fonts].map(f=>({family:f.family,status:f.status,weight:f.weight,style:f.style}));}""")
            for value in responses:
                body = value.body()
                digest = hashlib.sha256(body).hexdigest()
                target = root/"resources"/digest
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(body)
                resources.append({"url":value.url,"status":value.status,"sha256":digest,"length":len(body)})
            assert all(face["status"]=="loaded" for face in faces)
            assert not errors, errors
            assert all(r["status"]==200 for r in resources),resources
            assert set(config["font_hashes"]) <= {r["sha256"] for r in resources},resources
            assert all(message["type"]!="error" or ('attribute transform' in message["text"] and 'None' in message["text"]) for message in console),console
            name = item["name"]+"-dpr"+str(dpr)
            screenshot = root/(name+".png")
            page.screenshot(path=str(screenshot),omit_background=True,full_page=True)
            image = Image.open(screenshot)
            crop_records = []
            for label,box in item.get("crops", config["crops"]).items():
                crop_path = root/(name+"-"+label+".png")
                cropped = image.crop(tuple(int(v*dpr) for v in box))
                cropped.save(crop_path)
                crop_records.append({"path":str(crop_path),"dimensions":cropped.size,"sha256":hashlib.sha256(crop_path.read_bytes()).hexdigest()})
            records.append({"name":name,"faces":faces,"errors":errors,"console":console,"resources":resources,"png_path":str(screenshot),"png_dimensions":image.size,"png_sha256":hashlib.sha256(screenshot.read_bytes()).hexdigest(),"crops":crop_records})
            page.close()
        context.close()
    browser.close()
server.shutdown()
(root/"browser-resources.json").write_text(json.dumps({"chrome":version,"raster_args":raster_args,"records":records},indent=2))
comparisons=[]
for dpr in (1,2):
    for pair in config["equal"]:
        left,right=[Image.open(root/(name+"-dpr"+str(dpr)+".png")).convert("RGBA") for name in pair]
        assert left.size==right.size
        delta=ImageChops.difference(left,right)
        bbox=next((channel.getbbox() for channel in delta.split() if channel.getbbox()),None)
        assert bbox is None,(pair,dpr,bbox)
        comparisons.append({"pair":pair,"dpr":dpr,"identical":True})
    for good,bad,crop in config["different"]:
        left,right=[Image.open(root/(name+"-dpr"+str(dpr)+"-"+crop+".png")).convert("RGB") for name in (good,bad)]
        bbox=ImageChops.difference(left,right).getbbox()
        assert bbox is not None,(good,bad,crop,dpr)
        comparisons.append({"pair":[good,bad],"crop":crop,"dpr":dpr,"difference_bbox":bbox})
(root/"browser-evidence.json").write_text(json.dumps({"chrome":version,"raster_args":raster_args,"records":records,"comparisons":comparisons},indent=2))
'''


@pytest.mark.skipif(
    not os.environ.get("STARPLOT_REFERENCE_BROWSER"),
    reason="explicit existing-Chrome evidence gate",
)
def test_genuine_source_browser_gate(tmp_path):
    root = Path(
        os.environ.get("STARPLOT_REFERENCE_ARTIFACTS", str(tmp_path / "browser"))
    )
    root.mkdir(parents=True, exist_ok=False)
    captures = capture_source(root / "source")
    pages, equal, different = [], [], []
    font_hashes = set()
    crops = {
        "glyph": (130, 85, 210, 135),
        "ordinary": (225, 95, 270, 135),
        "text": (90, 130, 570, 380),
        "halo": (330, 45, 510, 115),
        "clip": (55, 45, 135, 130),
        "opacity": (380, 60, 650, 200),
        "gradient": (215, 105, 340, 200),
        "whole": (0, 0, 800, 504),
        "tiny": (342, 55, 347, 60),
    }

    def page(name, path):
        pages.append({"name": name, "path": str(path.relative_to(root))})

    def mutate(artifact, name, change, good, crop):
        tree = ET.parse(artifact.svg_path)
        change(tree.getroot())
        html = Path(artifact.html_path).read_text()
        old = Path(artifact.svg_path).read_text()
        target = Path(artifact.html_path).parent / (name + ".html")
        target.write_text(
            html.replace(old, ET.tostring(tree.getroot(), encoding="unicode"))
        )
        page(name, target)
        different.append((good, name, crop))

    def element(tree, route):
        for index in route:
            tree = tree[index]
        return tree

    for mode, capture in enumerate(captures):
        fonts = api().resolve_source_fonts(capture)
        font_hashes.update(font.sha256 for font in fonts)
        artifacts = {}
        states = {
            "initial": {},
            "reset": {},
            "pan": {"x_range": (140.0, 580.0), "y_range": (100.0, 380.0)},
            "zoom": {"x_range": (140.0, 360.0), "y_range": (170.0, 310.0)},
            "resize": {
                "axes_box_css": (100.0, 45.0, 550.0, 210.0),
                "figure_clip_css": (0.0, 0.0, 800.0, 315.0),
                "paper_scale": (1.25, 0.75),
                "paper_policy_id": "integer-fixture-v1",
            },
        }
        for name, kwargs in states.items():
            artifact = api().build_reference(
                capture,
                capture_state(capture, name, **kwargs),
                fonts,
                root / f"mode{mode}-{name}",
            )
            artifacts[name] = artifact
            page(f"mode{mode}-{name}", Path(artifact.html_path))
        initial = artifacts["initial"]
        wrapper = Path(initial.html_path).read_text()
        source_wrapper = wrapper.replace(
            Path(initial.svg_path).read_text(),
            '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="504">'
            + capture.svg_bytes.decode()
            + "</svg>",
        )
        original_path = Path(initial.html_path).parent / "original.html"
        original_path.write_text(source_wrapper)
        page(f"mode{mode}-original", original_path)
        equal.extend(
            [
                (f"mode{mode}-original", f"mode{mode}-initial"),
                (f"mode{mode}-initial", f"mode{mode}-reset"),
            ]
        )
        resize = artifacts["resize"]
        by_id = {n.source_id: n for n in capture.nodes if n.source_id}
        mapped = {r.route: r for r in resize.routes}
        square = next(
            n
            for n in capture.nodes
            if n.source_call and n.source_call["symbol"] == "square"
        )
        ordinary = next(
            n
            for n in capture.nodes
            if n.kind == "rect"
            and n.properties == square.properties
            and not n.source_call
        )
        mutations = [
            (
                "glyph-geometric",
                square,
                api().data_matrix(
                    capture_state(capture, "resize", **states["resize"]), 420
                ),
                "glyph",
            ),
            (
                "ordinary-frozen",
                ordinary,
                (1.0, 0.0, 0.0, 1.0, 100.0, -37.5),
                "ordinary",
            ),
            (
                "fixed-data",
                by_id["fixed-label"],
                (1.0, 0.0, 0.0, 1.0, 50.0, 0.0),
                "text",
            ),
            (
                "attached-scaled",
                by_id["attached"],
                (1.25, 0.0, 0.0, 0.75, 0.0, 0.0),
                "text",
            ),
            ("halo-scaled", by_id["halo"], (1.25, 0.0, 0.0, 0.75, 0.0, 0.0), "halo"),
        ]
        for label, node, matrix, crop in mutations:
            route = mapped[node.route].clone_route
            mutate(
                resize,
                f"mode{mode}-{label}",
                lambda tree, r=route, m=matrix: element(tree, r).set(
                    "transform", api()._matrix(m)
                ),
                f"mode{mode}-resize",
                crop,
            )
        mutate(
            resize,
            f"mode{mode}-stale-clip",
            lambda tree: [
                clip.set("transform", "matrix(1 0 0 1 0 0)")
                for clip in tree[0]
                if clip.get("id", "").startswith("reference-source-clip")
            ],
            f"mode{mode}-resize",
            "clip",
        )
        satellite = next(
            n
            for n in capture.nodes
            if n.source_call and n.source_call["symbol"] == "satellite"
        )
        satellite_route = mapped[satellite.route].clone_route
        mutate(
            resize,
            f"mode{mode}-descendant-double",
            lambda tree, r=satellite_route: element(tree, (*r, 0)).set(
                "transform", "scale(1.5)"
            ),
            f"mode{mode}-resize",
            "whole",
        )
        mutate(
            resize,
            f"mode{mode}-clip-double",
            lambda tree: [
                clip.set("transform", "matrix(1.5625 0 0 0.5625 0 0)")
                for clip in tree[0]
                if clip.get("id", "").startswith("reference-source-clip")
            ],
            f"mode{mode}-resize",
            "clip",
        )
        if mode == 0:
            mutate(
                initial,
                "mode0-wrong-source-font",
                lambda tree: [
                    e.set("font-family", "serif")
                    for e in tree.iter()
                    if e.tag.endswith("text")
                ],
                "mode0-initial",
                "text",
            )
        mutate(
            initial,
            f"mode{mode}-flatten-opacity",
            lambda tree: [
                e.set("opacity", "1") for e in tree.iter() if e.get("opacity") == "0.5"
            ],
            f"mode{mode}-initial",
            "opacity",
        )

        def reorder(tree, initial=initial, by_id=by_id):
            tick = element(
                tree,
                next(
                    r.clone_route
                    for r in initial.routes
                    if r.route == by_id["fixed-tick"].route
                ),
            )
            parent = next(e for e in tree.iter() if tick in list(e))
            parent.remove(tick)
            parent.append(tick)

        mutate(
            initial,
            f"mode{mode}-wrong-order",
            reorder,
            f"mode{mode}-initial",
            "gradient",
        )

        def gradient(tree):
            for e in tree.iter():
                if e.get("id") == "source-gradient":
                    e.set("gradientUnits", "userSpaceOnUse")

        mutate(
            initial,
            f"mode{mode}-shared-gradient",
            gradient,
            f"mode{mode}-initial",
            "gradient",
        )
    # A raw fractional source is independently captured, not a fabricated snapshot.
    fractional = capture_source(root / "fractional-source", fractional_source())[0]
    fstate = capture_state(
        fractional,
        x_range=(49.125, 718.725),
        y_range=(37.698437, 481.218437),
        axes_box_css=(49.125, 22.318125, 669.6, 443.52),
        figure_clip_css=(0.0, 0.0, 734.543225, 503.536562),
        canvas_css=(800, 504),
    )
    artifact = api().build_reference(
        fractional, fstate, api().resolve_source_fonts(fractional), root / "fractional"
    )
    page("fractional", Path(artifact.html_path))
    original_path = Path(artifact.html_path).parent / "original.html"
    original_path.write_text(
        Path(artifact.html_path)
        .read_text()
        .replace(
            Path(artifact.svg_path).read_text(),
            '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="504">'
            + fractional.svg_bytes.decode()
            + "</svg>",
        )
    )
    page("fractional-original", original_path)
    equal.append(("fractional-original", "fractional"))
    mutate(
        artifact,
        "fractional-stretched",
        lambda tree: tree[1].set(
            "transform", f"scale({735 / 734.543225},{504 / 503.536562})"
        ),
        "fractional",
        "tiny",
    )
    config = {
        "root": str(root),
        "pages": pages,
        "equal": equal,
        "different": different,
        "crops": crops,
        "font_hashes": sorted(font_hashes),
    }
    (root / "browser-driver.py").write_text(BROWSER)
    (root / "browser-config.json").write_text(json.dumps(config, indent=2))
    result = subprocess.run(
        [sys.executable, "-c", BROWSER],
        input=json.dumps(config),
        text=True,
        capture_output=True,
        check=False,
    )
    (root / "browser-stdout.log").write_text(result.stdout)
    (root / "browser-stderr.log").write_text(result.stderr)
    assert result.returncode == 0, result.stderr
    assert (root / "browser-evidence.json").is_file()


@pytest.mark.skipif(
    not os.environ.get("STARPLOT_REFERENCE_BROWSER"),
    reason="explicit existing-Chrome evidence gate",
)
def test_fractional_policy_browser_controls(tmp_path):
    root = (
        Path(os.environ.get("STARPLOT_REFERENCE_ARTIFACTS", str(tmp_path)))
        / "fractional-policy"
    )
    root.mkdir(parents=True, exist_ok=False)
    capture = capture_source(root / "source", fractional_source())[0]
    fonts = api().resolve_source_fonts(capture)
    source_hashes = {
        "svg": capture.svg_sha256,
        "snapshot": fractional_state(capture).source_snapshot_sha256,
        "fonts": {f.path: f.sha256 for f in fonts},
    }
    pages, different = [], []
    states = {
        "initial": fractional_state(capture),
        "target919x378": fractional_target_state(capture, (919, 378)),
        "target600x700": fractional_target_state(capture, (600, 700)),
    }
    states = {
        f"{name}-dpr{dpr}": replace(value, dpr=dpr)
        for name, value in states.items()
        for dpr in (1, 2)
    }
    for identity, requested in states.items():
        name = identity.removesuffix(f"-dpr{requested.dpr}")
        artifact = api().build_reference(capture, requested, fonts, root / identity)
        canvas = dict(zip(("width", "height"), requested.canvas_css, strict=True))
        pages.append(
            {
                "name": name,
                "path": str(Path(artifact.html_path).relative_to(root)),
                "canvas": canvas,
                "dpr": requested.dpr,
            }
        )
        wrapper, svg = (
            Path(artifact.html_path).read_text(),
            Path(artifact.svg_path).read_text(),
        )
        if name == "initial":
            original = Path(artifact.html_path).parent / "original.html"
            original.write_text(
                wrapper.replace(
                    svg,
                    '<svg xmlns="http://www.w3.org/2000/svg" width="735" height="504">'
                    + capture.svg_bytes.decode()
                    + "</svg>",
                )
            )
            pages.append(
                {
                    "name": "original",
                    "path": str(original.relative_to(root)),
                    "canvas": canvas,
                    "dpr": requested.dpr,
                }
            )
            continue
        width, height = requested.figure_clip_css[2:]
        # Intentionally wrong control: only ordinary paper uses the rounded
        # public denominator. Source data and clips remain unchanged.
        wrong = ET.fromstring(svg)
        mapped = {r.route: r for r in artifact.routes}
        for route in artifact.routes:
            if route.motion != "paper":
                continue
            element = wrong
            for index in route.clone_route:
                element = element[index]
            parent = mapped[route.route[:-1]].reference_ctm
            desired = api().multiply(
                (width / 735, 0, 0, height / 504, 0, 0), route.source_ctm
            )
            element.set(
                "transform",
                api()._matrix(api().multiply(api().inverse(parent), desired)),
            )
        rounded = Path(artifact.html_path).parent / "wrong-rounded.html"
        rounded.write_text(wrapper.replace(svg, ET.tostring(wrong, encoding="unicode")))
        pages.append(
            {
                "name": name + "-wrong-rounded",
                "path": str(rounded.relative_to(root)),
                "canvas": canvas,
                "dpr": requested.dpr,
            }
        )
        different.append((name, name + "-wrong-rounded", "paper"))
        # Intentionally wrong control: globally stretch the ORIGINAL SVG,
        # including glyph silhouettes, text offsets and source clip owners.
        stretch = ET.Element(
            "{" + api().NS + "}svg",
            {"width": str(canvas["width"]), "height": str(canvas["height"])},
        )
        source = ET.fromstring(capture.svg_bytes)
        source.set("width", repr(width))
        source.set("height", repr(height))
        source.set("preserveAspectRatio", "none")
        stretch.append(source)
        stretched = Path(artifact.html_path).parent / "wrong-stretched.html"
        stretched.write_text(
            wrapper.replace(svg, ET.tostring(stretch, encoding="unicode"))
        )
        pages.append(
            {
                "name": name + "-wrong-stretched",
                "path": str(stretched.relative_to(root)),
                "canvas": canvas,
                "dpr": requested.dpr,
            }
        )
        different.extend(
            (name, name + "-wrong-stretched", crop) for crop in ("glyph", "clip")
        )
    crops = {
        "initial": {
            "paper": (90, 340, 190, 380),
            "glyph": (130, 130, 180, 170),
            "clip": (525, 10, 600, 75),
        },
        "target919x378": {
            "paper": (115, 250, 235, 290),
            "glyph": (170, 95, 220, 135),
            "clip": (660, 5, 750, 65),
        },
        "target600x700": {
            "paper": (70, 470, 165, 545),
            "glyph": (100, 190, 150, 230),
            "clip": (425, 20, 495, 100),
        },
    }
    for item in pages:
        base = (
            "initial"
            if item["name"] == "original"
            else item["name"].split("-wrong-")[0]
        )
        item["crops"] = crops[base]
    different = list(dict.fromkeys(different))
    config = {
        "root": str(root),
        "pages": pages,
        "equal": [("original", "initial")],
        "different": different,
        "crops": {},
        "font_hashes": [f.sha256 for f in fonts],
        "source_hashes": source_hashes,
        "states": {name: api()._plain(value) for name, value in states.items()},
    }
    (root / "browser-driver.py").write_text(BROWSER)
    (root / "browser-config.json").write_text(json.dumps(config, indent=2))
    result = subprocess.run(
        [sys.executable, "-c", BROWSER],
        input=json.dumps(config),
        text=True,
        capture_output=True,
        check=False,
    )
    (root / "browser-stdout.log").write_text(result.stdout)
    (root / "browser-stderr.log").write_text(result.stderr)
    assert result.returncode == 0, result.stderr
    evidence = json.loads((root / "browser-evidence.json").read_text())
    assert len(evidence["records"]) == 16
    for record in evidence["records"]:
        dpr = int(record["name"][-1])
        name = record["name"].removesuffix(f"-dpr{dpr}")
        item = next(
            item for item in pages if item["name"] == name and item["dpr"] == dpr
        )
        assert record["png_dimensions"] == [
            item["canvas"]["width"] * dpr,
            item["canvas"]["height"] * dpr,
        ]
        assert (
            record["png_sha256"]
            == hashlib.sha256(Path(record["png_path"]).read_bytes()).hexdigest()
        )
        for crop in record["crops"]:
            assert (
                crop["sha256"]
                == hashlib.sha256(Path(crop["path"]).read_bytes()).hexdigest()
            )
    assert Path(capture.svg_path).read_bytes() == capture.svg_bytes
    assert (
        hashlib.sha256(
            (Path(capture.svg_path).parent / "source-capture.json").read_bytes()
        ).hexdigest()
        == source_hashes["snapshot"]
    )
    for font in fonts:
        assert hashlib.sha256(Path(font.path).read_bytes()).hexdigest() == font.sha256
