"""Source capture is independent of candidate compilation and rendering."""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def api():
    path = Path(__file__).parents[2] / "tools/visual_parity/source_svg_reference.py"
    assert path.exists(), "original source capture helper is unavailable"
    from tools.visual_parity import source_svg_reference

    return source_svg_reference


def pair(root, name="nested/example", body=None):
    original = root / "examples" / f"{name}.py"
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_text(
        body
        or 'from starplot import MapPlot\np = MapPlot()\np.export(f"out-{1}.png")\n'
    )
    interactive = root / "examples/interactive" / f"{name}_interactive.py"
    interactive.parent.mkdir(parents=True, exist_ok=True)
    text = (
        original.read_text()
        .replace(
            "from starplot import MapPlot",
            "from starplot.interactive import InteractiveMapPlot",
        )
        .replace("MapPlot()", "InteractiveMapPlot()")
    )
    text += (
        '\np.export_html(f"out-{1}.html", data_mode="inline", library_mode="inline")\n'
    )
    interactive.write_text(text)
    return original, interactive


@pytest.mark.parametrize("replacement", ["", "plot_class=OpticPlot,"])
def test_factory_requires_the_imported_interactive_class(replacement):
    examples = Path(__file__).parents[2] / "examples"
    original = (examples / "optic_solar_eclipse.py").read_text()
    paired = (examples / "interactive/optic_solar_eclipse_interactive.py").read_text()
    bad = paired.replace("plot_class=InteractiveOpticPlot,", replacement)
    assert bad != paired
    with pytest.raises(ValueError, match="factory substitution"):
        api()._source_contract(original, bad)


def test_api_available():
    assert callable(api().discover_examples)
    assert callable(api().capture_native_exports)


def test_official_examples_preserve_draw_calls_and_share_overlay_asset():
    root = Path(__file__).resolve().parents[2]
    inventory = api().discover_examples(root)
    assert {item.path for item in inventory.exclusions} == {"examples/examples.py"}
    originals = {case.original for case in inventory.cases}
    assert originals == {
        str(path.relative_to(root))
        for path in (root / "examples").rglob("*.py")
        if "interactive" not in path.relative_to(root).parts
        and path != root / "examples/examples.py"
    }
    assert "examples/optic_image_overlay.py" in originals
    assert all(case.outputs for case in inventory.cases)


@pytest.mark.parametrize(
    "replacement",
    [
        'Path(__file__).parent / "andromeda.jpeg"',
        'Path(__file__).parent.parent / "other.jpeg"',
    ],
)
def test_overlay_pair_rejects_different_asset(tmp_path, replacement):
    folder = tmp_path / "examples"
    (folder / "interactive").mkdir(parents=True)
    scripts = Path(__file__).resolve().parents[2] / "examples"
    original = "optic_image_overlay.py"
    twin = "interactive/optic_image_overlay_interactive.py"
    (folder / original).write_text((scripts / original).read_text())
    (folder / "andromeda.jpeg").write_bytes((scripts / "andromeda.jpeg").read_bytes())
    (folder / twin).write_text(
        (scripts / twin)
        .read_text()
        .replace('Path(__file__).parent.parent / "andromeda.jpeg"', replacement)
    )
    with pytest.raises(ValueError, match="overlay asset"):
        api().discover_examples(tmp_path)


def test_discovery_nested_runner_and_source_controls(tmp_path):
    original, interactive = pair(tmp_path)
    (tmp_path / "examples/examples.py").write_text("# auxiliary example runner\n")
    inventory = api().discover_examples(tmp_path)
    assert len(inventory.cases) == 1
    case = inventory.cases[0]
    assert case.original == "examples/nested/example.py"
    assert case.original_sha256 == hashlib.sha256(original.read_bytes()).hexdigest()
    assert inventory.exclusions[0].path == "examples/examples.py"
    assert case.source_diff
    interactive.write_text(interactive.read_text() + "p.stars()\n")
    with pytest.raises(ValueError, match="drawing/data/style"):
        api().discover_examples(tmp_path)


@pytest.mark.parametrize(
    "change", ["receiver", "filename", "missing", "duplicate", "delivery"]
)
def test_pair_rejects_wrong_outputs(tmp_path, change):
    _, interactive = pair(tmp_path)
    text = interactive.read_text()
    if change == "receiver":
        text = text.replace("p.export_html", "op.export_html")
    elif change == "filename":
        text = text.replace("out-{1}.html", "wrong-{1}.html")
    elif change == "missing":
        text = text[: text.index("p.export_html")]
    elif change == "duplicate":
        text += text[text.index("p.export_html") :]
    else:
        text = text.replace('data_mode="inline"', 'data_mode="remote"')
    interactive.write_text(text)
    with pytest.raises(ValueError):
        api().discover_examples(tmp_path)


@pytest.mark.parametrize(
    "position", ["before_draw", "before_native", "after_mutation", "other_receiver"]
)
def test_pair_rejects_html_from_a_different_export_state(position):
    original = (
        "from starplot import MapPlot\n"
        "p = MapPlot()\nq = MapPlot()\n"
        'p.stars()\np.export("p.png")\np.stars()\n'
        'q.stars()\nq.export("q.png")\nq.stars()\n'
    )
    interactive = original.replace(
        "from starplot import MapPlot",
        "from starplot.interactive import InteractiveMapPlot",
    ).replace("MapPlot()", "InteractiveMapPlot()")
    p_html = 'p.export_html("p.html", data_mode="inline", library_mode="inline")\n'
    q_html = 'q.export_html("q.html", data_mode="inline", library_mode="inline")\n'
    if position == "before_draw":
        interactive = interactive.replace("p.stars()\n", p_html + "p.stars()\n", 1)
    elif position == "before_native":
        interactive = interactive.replace(
            'p.export("p.png")\n', p_html + 'p.export("p.png")\n'
        )
    elif position == "after_mutation":
        interactive = interactive.replace(
            'p.export("p.png")\np.stars()\n', 'p.export("p.png")\np.stars()\n' + p_html
        )
    else:
        interactive = interactive.replace(
            'q.export("q.png")\n', 'q.export("q.png")\n' + p_html
        )
    interactive = (
        interactive.replace('q.export("q.png")\n', 'q.export("q.png")\n' + q_html)
        if position != "other_receiver"
        else interactive.replace(p_html, p_html + q_html)
    )
    with pytest.raises(ValueError, match="immediately follow.*native export"):
        api()._source_contract(original, interactive)


def test_pair_accepts_each_native_boundary_before_raster_postprocessing():
    original = (
        "from starplot import MapPlot\n"
        "p = MapPlot()\nq = MapPlot()\n"
        'p.stars()\np.export(f"p-{1}.png")\np.stars()\n'
        'q.stars()\nq.export("q.png")\npostprocess("q.png")\n'
    )
    interactive = original.replace(
        "from starplot import MapPlot",
        "from starplot.interactive import InteractiveMapPlot",
    ).replace("MapPlot()", "InteractiveMapPlot()")
    interactive = interactive.replace(
        'p.export(f"p-{1}.png")\n',
        'p.export(f"p-{1}.png")\np.export_html(f"p-{1}.html", data_mode="inline", library_mode="inline")\n',
    )
    interactive = interactive.replace(
        'q.export("q.png")\n',
        'q.export("q.png")\nq.export_html("q.html", data_mode="inline", library_mode="inline")\n',
    )
    assert len(api()._source_contract(original, interactive)) == 2


FIXTURE = """from starplot import MapPlot
import starplot
import logging
from starplot.mixins import CreateOpticMixin
from starplot.plots.base import BasePlot
from starplot.svg.canvas import Canvas
from starplot.svg.layout import Layout
from starplot.svg.elements import Text, Group, Polygon
from starplot.styles import PlotStyle, MarkerStyle
from PIL import Image
import numpy as np

# No astronomy catalogs: exercise the actual stock native Canvas and renderer.
def make():
    c = object.__new__(Canvas)
    c.layout = Layout()
    c.layout.axes.width = 120
    c.layout.axes.height = 80
    c.style = PlotStyle()
    c.style.axes.border = None
    c.scale = 1
    c._group_stack = []
    c._to_display = lambda x, y: (x, y)
    return c

class Native:
    def __init__(self, **kwargs):
        self.canvas = make()
        self.logger = logging.getLogger("native-source-fixture")
    export = BasePlot.export

class Factory(CreateOpticMixin):
    ra = 0
    dec = 0

# Replace only the astronomy-heavy constructor in this disposable unit fixture.
# The documented factory and ordinary native export implementation remain real.
starplot.OpticPlot = Native
m = Factory()
op = m.create_optic()
style = MarkerStyle()
op.canvas.marker(10, 20, style, metadata={"object_id": 0, "ra": 0})
op.canvas.markers(np.array([30, 40]), np.array([40, 50]), style,
    metadata=[{"object_id": "a"}, {"object_id": "b", "optional": None}])
op.canvas._add_element(5, Group(id="axes", attrs={"opacity": .5}, children=[
    Text(x=1, y=2, text="attached", data_anchor=(0, 0)),
    Polygon(points=[(0, 0), (1, 1)], metadata={"object_id": "polygon"})]))
op.export(f"first-{1}.svg")
# Post-export source mutation must not affect the captured value snapshot.
op.canvas.layout.axes.elements[-1][1].children[0].data_anchor = (9, 9)
other = Native()
other.canvas.marker(1, 2, style)
other.export("second.png")
im = Image.open("second.png")
im.save("postprocessed.png")
"""


def capture_pair(tmp_path, source=FIXTURE):
    original, interactive = pair(tmp_path, "fixture", source)
    text = source.replace(
        "from starplot import MapPlot",
        "from starplot.interactive import InteractiveOpticPlot",
    )
    text = text.replace(
        "m.create_optic()", "m.create_optic(plot_class=InteractiveOpticPlot)"
    )
    text = text.replace(
        'op.export(f"first-{1}.svg")',
        'op.export(f"first-{1}.svg")\nop.export_html(f"first-{1}.html", data_mode="inline", library_mode="inline")',
    )
    text = text.replace(
        'other.export("second.png")\n',
        'other.export("second.png")\nother.export_html("second.html", data_mode="inline", library_mode="inline")\n',
    )
    interactive.write_text(text)
    return original


def test_actual_native_exports_metadata_attachments_and_immutable_snapshots(tmp_path):
    source = capture_pair(tmp_path)
    before = source.read_bytes()
    captures = api().capture_native_exports(source, tmp_path / "evidence", seed=17)
    assert [c.runtime_filename for c in captures] == ["first-1.svg", "second.png"]
    assert [c.receiver_names for c in captures] == [("op",), ("other",)]
    first = captures[0]
    assert first.ordinal == 0 and first.seed == 17
    assert first.svg_bytes == (tmp_path / "evidence/first-1.svg").read_bytes()
    assert first.svg_sha256 == hashlib.sha256(first.svg_bytes).hexdigest()
    assert api().load_native_captures(source, tmp_path / "evidence", seed=17) == captures
    assert (tmp_path / "evidence/postprocessed.png").exists()
    metadata = [n.metadata for n in first.nodes if n.metadata is not None]
    assert [m["object_id"] for m in metadata] == [0, "a", "b", "polygon"]
    assert metadata[0]["ra"] == 0 and "optional" not in metadata[1]
    assert metadata[2]["optional"] is None
    text = next(n for n in first.nodes if n.kind == "text")
    assert text.properties["data_anchor"] == (0.0, 0.0)
    assert len({n.route for n in first.nodes}) == len(first.nodes)
    assert len([n for n in first.nodes if n.source_id == "axes"]) >= 2
    assert first.placements["axes"]["width"] == 120
    with pytest.raises(TypeError):
        metadata[0]["object_id"] = "candidate mutation"
    assert source.read_bytes() == before
    assert first.svg_bytes == (tmp_path / "evidence/first-1.svg").read_bytes()

    with pytest.raises(ValueError, match="snapshot/provenance mismatch"):
        api().load_native_captures(source, tmp_path / "evidence", seed=0)
    snapshot = tmp_path / "evidence/source-capture.json"
    snapshot.write_bytes(snapshot.read_bytes() + b" ")
    with pytest.raises(ValueError, match="snapshot/provenance mismatch"):
        api().load_native_captures(source, tmp_path / "evidence", seed=17)


def test_exception_and_duplicate_exports_fail_without_parent_patch_leak(tmp_path):
    from starplot.svg.canvas import Canvas
    from starplot.svg.layout import Layout

    original = (Canvas.marker, Canvas._add_element, Canvas.export, Layout.compose)
    source = capture_pair(tmp_path, FIXTURE + '\nraise RuntimeError("source boom")\n')
    with pytest.raises(RuntimeError, match="source boom"):
        api().capture_native_exports(source, tmp_path / "failure", seed=0)
    assert original == (
        Canvas.marker,
        Canvas._add_element,
        Canvas.export,
        Layout.compose,
    )
    source = capture_pair(tmp_path, FIXTURE + '\nop.export(f"first-{1}.svg")\n')
    with pytest.raises((RuntimeError, ValueError), match="output|export"):
        api().capture_native_exports(source, tmp_path / "duplicate", seed=0)


def test_no_candidate_oracle_imports():
    path = Path(importlib.util.find_spec(api().__name__).origin)
    text = path.read_text()
    for forbidden in (
        "native_walker",
        "native_display",
        "arrow_transport",
        "plotly-scene-adapter",
    ):
        assert forbidden not in text


@pytest.mark.parametrize(
    "mutation, message",
    [
        (
            "op.canvas.layout.axes.elements.append(op.canvas.layout.axes.elements[0])",
            "ambiguous shared",
        ),
        ("op.canvas.layout.axes.elements.pop(0)", "dropped source metadata"),
    ],
)
def test_ambiguous_or_dropped_source_references_fail_closed(
    tmp_path, mutation, message
):
    source = capture_pair(
        tmp_path,
        FIXTURE.replace(
            'op.export(f"first-{1}.svg")', mutation + '\nop.export(f"first-{1}.svg")'
        ),
    )
    with pytest.raises(RuntimeError, match=message):
        api().capture_native_exports(source, tmp_path / "evidence")


def test_capture_record_inputs_writes_completed_source_sidecar(tmp_path):
    source = capture_pair(tmp_path)
    api().capture_native_exports(
        source, tmp_path / "evidence", seed=0, record_inputs=True
    )
    manifest = json.loads(
        (tmp_path / "evidence" / "source-input-data.json").read_text()
    )
    assert manifest["schema"] == "input-provenance-v1"
    assert manifest["role"] == "source"
    assert manifest["script"]["path"] == str(source.resolve())
    assert manifest["script"]["sha256"] == hashlib.sha256(
        source.read_bytes()
    ).hexdigest()
    assert manifest["completed"] is True
    assert manifest["status"] == "complete", manifest["reasons"]
    assert manifest["startup_clean"]["clean"] is True
    assert manifest["files"], "observer must record actual reads"
    assert manifest["uncovered"]


def test_capture_record_inputs_outputs_byte_identical_to_unobserved(tmp_path):
    source = capture_pair(tmp_path)
    api().capture_native_exports(source, tmp_path / "plain", seed=17)
    api().capture_native_exports(
        source, tmp_path / "observed", seed=17, record_inputs=True
    )
    for filename in (
        "source-capture.json",
        "first-1.svg",
        "second.png",
        "postprocessed.png",
    ):
        assert (tmp_path / "plain" / filename).read_bytes() == (
            tmp_path / "observed" / filename
        ).read_bytes()


def test_capture_record_inputs_off_by_default(tmp_path):
    source = capture_pair(tmp_path)
    captures = api().capture_native_exports(source, tmp_path / "evidence")
    assert captures
    assert not (tmp_path / "evidence" / "source-input-data.json").exists()


def test_capture_record_inputs_missing_sidecar_fails_closed(tmp_path):
    source = capture_pair(
        tmp_path,
        FIXTURE
        + "\nfrom pathlib import Path\nPath('source-input-data.json').mkdir()\n",
    )
    with pytest.raises(ValueError, match="manifest missing"):
        api().capture_native_exports(
            source, tmp_path / "evidence", seed=0, record_inputs=True
        )


def test_stock_svg_png_and_postprocessing_equal_uninstrumented_execution(tmp_path):
    source = capture_pair(tmp_path)
    baseline = tmp_path / "baseline"
    baseline.mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).parents[2] / "src")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, runpy; sys.modules['readline']=None; runpy.run_path(sys.argv[1], run_name='__main__')",
            str(source),
        ],
        cwd=baseline,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    api().capture_native_exports(source, tmp_path / "captured")
    for filename in ("first-1.svg", "second.png", "postprocessed.png"):
        assert (baseline / filename).read_bytes() == (
            tmp_path / "captured" / filename
        ).read_bytes()


def test_child_spies_restore_exact_slots_on_exception(tmp_path, monkeypatch):
    import starplot
    from starplot.svg import symbols
    from starplot.svg.canvas import Canvas
    from starplot.svg.layout import Layout

    classes = [
        (Canvas, "marker"),
        (Canvas, "_emit_marker_batch"),
        (Canvas, "_add_element"),
        (Canvas, "export"),
        (Canvas, "render"),
        (Layout, "compose"),
        (symbols, "create"),
    ]
    slots = {(cls, name): cls.__dict__[name] for cls, name in classes}
    monkeypatch.setattr(starplot, "OpticPlot", starplot.OpticPlot)
    source = capture_pair(
        tmp_path, FIXTURE + '\nraise RuntimeError("restoration witness")\n'
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["capture", str(source), "0"])
    with pytest.raises(RuntimeError, match="restoration witness"):
        api()._run()
    assert all(cls.__dict__[name] is value for (cls, name), value in slots.items())


@pytest.mark.parametrize("change", ["fill", "extra", "batch_order"])
def test_source_sidecar_discriminates_source_mutations(tmp_path, change):
    source = capture_pair(tmp_path)
    first = api().capture_native_exports(source, tmp_path / "before")[0]
    if change == "fill":
        modified = FIXTURE.replace(
            "style = MarkerStyle()", 'style = MarkerStyle(fill="red")'
        )
    elif change == "extra":
        modified = FIXTURE.replace(
            "op.canvas._add_element(5,",
            "op.canvas.marker(9, 9, style)\nop.canvas._add_element(5,",
        )
    else:
        modified = FIXTURE.replace("[30, 40]", "[40, 30]").replace(
            '[{"object_id": "a"}, {"object_id": "b", "optional": None}]',
            '[{"object_id": "b", "optional": None}, {"object_id": "a"}]',
        )
    capture_pair(tmp_path, modified)
    second = api().capture_native_exports(source, tmp_path / "after")[0]
    assert first.svg_sha256 != second.svg_sha256
    if change == "batch_order":
        assert [
            n.metadata["object_id"] for n in second.nodes if n.metadata is not None
        ] == [0, "b", "a", "polygon"]


ORIGIN_FIXTURE = """from starplot import MapPlot
import copy
import logging
import numpy as np
from starplot.plots.base import BasePlot
from starplot.projections import PlateCarree, CoordinateReferenceSystem
from starplot.styles import MarkerStyle, PlotStyle
from starplot.svg.canvas import Canvas

class Native:
    def __init__(self):
        self.logger = logging.getLogger("source-origin-fixture")
        self.canvas = Canvas(resolution=100, projection=PlateCarree(),
            bounds=[10, -40, 80, 40], style=PlotStyle(),
            crs=CoordinateReferenceSystem.WNU, logger=self.logger)
    export = BasePlot.export

p = Native()
style = MarkerStyle(symbol="square")
xs, ys, sizes = np.array([30., 10.]), np.array([40., 20.]), [8., 12.]
with p.canvas.group(gid="same-id", attrs={"clip-path": "url(#axes-clip-path)", "opacity": .4}):
    p.canvas._emit_marker_batch(xs, ys, sizes, ["red", "blue"], [1., .5],
        style, "same-id", metadata=None)
holder = p.canvas.layout.axes.elements[-1][1]
holder.children[0].children.reverse()
# Same geometry, attrs, IDs, nesting and clips, but no marker call origin.
p.canvas._add_element(style.zorder, copy.deepcopy(holder))
# No aliases to inputs may survive in the source-call snapshot.
xs[:] = 999
ys[:] = 888
sizes[:] = [777, 666]
style.symbol = "circle"
p.export(f"out-{1}.svg")
"""


@pytest.mark.parametrize("symbol", ["circle", "square", "satellite"])
@pytest.mark.parametrize("metadata", ["None", "[]"])
def test_marker_origin_is_independent_of_business_metadata(tmp_path, symbol, metadata):
    source = ORIGIN_FIXTURE.replace('symbol="square"', f'symbol="{symbol}"').replace(
        "metadata=None", f"metadata={metadata}"
    )
    script, _ = pair(tmp_path, body=source)
    capture = api().capture_native_exports(script, tmp_path / "evidence")[0]
    glyphs = [n for n in capture.nodes if getattr(n, "source_call", None) is not None]
    assert len(glyphs) == 2, "actual marker-call origin is missing"
    assert [n.row_ordinal for n in glyphs] == [1, 0]
    assert [n.source_call["anchor"] for n in glyphs] == [(10.0, 20.0), (30.0, 40.0)]
    assert [n.source_call["size"] for n in glyphs] == [12.0, 8.0]
    for glyph in glyphs:
        assert glyph.source_call["method"] == "_emit_marker_batch"
        assert glyph.source_call["symbol"] == symbol
        assert glyph.source_call["ordinal"] == 0
        assert glyph.source_call["metadata_state"] == (
            "none" if metadata == "None" else "empty"
        )
        assert glyph.metadata is None and glyph.metadata_ordinal is None
        assert len(glyph.effective_clips) == 2
        assert any(
            n.source_call is None
            and n.kind == glyph.kind
            and n.properties == glyph.properties
            and n.attrs == glyph.attrs
            and n.effective_clips[-1][1] == glyph.effective_clips[-1][1]
            for n in capture.nodes
        )
        assert all(
            n.source_call is None
            for n in capture.nodes
            if len(n.route) > len(glyph.route)
            and n.route[: len(glyph.route)] == glyph.route
        )
    with pytest.raises(TypeError):
        glyphs[0].source_call["anchor"][0] = 123
    with pytest.raises(TypeError):
        glyphs[0].source_call["symbol"] = "candidate substitution"
    assert capture.svg_bytes == (tmp_path / "evidence/out-1.svg").read_bytes()


@pytest.mark.parametrize("metadata", ["None", "{}"])
def test_scalar_origin_uses_actual_symbol_call_without_second_projection(
    tmp_path, metadata
):
    setup = ORIGIN_FIXTURE[: ORIGIN_FIXTURE.index("style = MarkerStyle")]
    source = (
        setup
        + """from starplot.svg import symbols
from pathlib import Path
import json
calls = []
project = p.canvas._to_display
p.canvas.scale = 1.5
def project_once(*args, **kwargs):
    calls.append("projection")
    return project(*args, **kwargs)
p.canvas._to_display = project_once
square = symbols.SYMBOL_FUNCTIONS["square"]
witness = []
def observed_square(x, y, size, attrs):
    witness.append([x, y, size])
    return square(x, y, size, attrs)
symbols.SYMBOL_FUNCTIONS["square"] = observed_square
try:
    p.canvas.marker(30, 0, MarkerStyle(symbol="square", size=8), metadata=METADATA)
finally:
    symbols.SYMBOL_FUNCTIONS["square"] = square
assert calls == ["projection"]
Path("scalar-call.json").write_text(json.dumps(witness))
p.export(f"out-{1}.svg")
""".replace("METADATA", metadata)
    )
    script, _ = pair(tmp_path, body=source)
    capture = api().capture_native_exports(script, tmp_path / "evidence")[0]
    glyphs = [n for n in capture.nodes if getattr(n, "source_call", None) is not None]
    assert len(glyphs) == 1, "actual scalar symbol-call origin is missing"
    actual = json.loads((tmp_path / "evidence/scalar-call.json").read_text())[0]
    assert glyphs[0].source_call["anchor"] == tuple(actual[:2])
    assert glyphs[0].source_call["size"] == actual[2]
    assert actual[2] == 12
    assert glyphs[0].source_call["symbol"] == "square"
    assert glyphs[0].source_call["method"] == "marker"
    assert glyphs[0].metadata == (None if metadata == "None" else {})


@pytest.mark.parametrize("failure", [False, True])
def test_source_origin_spies_restore_on_success_or_inside_symbol_exception(
    tmp_path, monkeypatch, failure
):
    from starplot.svg import symbols
    from starplot.svg.canvas import Canvas
    from starplot.svg.layout import Layout

    slots = {
        (owner, name): owner.__dict__[name]
        for owner, name in [
            (Canvas, "marker"),
            (Canvas, "_emit_marker_batch"),
            (Canvas, "_add_element"),
            (Canvas, "export"),
            (Canvas, "render"),
            (Layout, "compose"),
            (symbols, "create"),
        ]
    }
    source = ORIGIN_FIXTURE
    if failure:
        monkeypatch.setitem(
            symbols.SYMBOL_FUNCTIONS, "square", symbols.SYMBOL_FUNCTIONS["square"]
        )
        source = source.replace(
            "style = MarkerStyle",
            """from starplot.svg import symbols
def broken_symbol(*args, **kwargs):
    raise RuntimeError("inside source symbol")
symbols.SYMBOL_FUNCTIONS["square"] = broken_symbol
style = MarkerStyle""",
        )
    script, _ = pair(tmp_path, body=source)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["capture", str(script), "0"])
    if failure:
        with pytest.raises(RuntimeError, match="inside source symbol"):
            api()._run()
    else:
        api()._run()
        assert (
            sum(
                n["source_call"] is not None
                for n in json.loads(Path("source-capture.json").read_text())[0]["nodes"]
            )
            == 2
        )
    assert all(owner.__dict__[name] is value for (owner, name), value in slots.items())


def test_business_metadata_ordinals_do_not_count_metadata_less_glyph_rows(tmp_path):
    source = ORIGIN_FIXTURE.replace(
        'p.export(f"out-{1}.svg")',
        'p.canvas.marker(30, 0, MarkerStyle(), metadata={"object_id": 0})\np.export(f"out-{1}.svg")',
    )
    script, _ = pair(tmp_path, body=source)
    capture = api().capture_native_exports(script, tmp_path / "evidence")[0]
    business = [n for n in capture.nodes if n.metadata is not None]
    assert len(business) == 1
    assert business[0].metadata["object_id"] == 0
    assert business[0].source_call["ordinal"] == 1
    assert business[0].metadata_ordinal == 0
