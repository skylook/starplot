"""P4 probes must keep polygon identity separate from marker row identity."""

import hashlib
import json

import pyarrow as pa
import pytest

from tools.visual_parity import harness

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")


@pytest.fixture
def page():
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except playwright_api.Error:
            browser = pw.chromium.launch(
                executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                headless=True,
            )
        page = browser.new_page(viewport={"width": 400, "height": 400})
        page.set_content('<style>body{margin:0}</style><div id="starplot-chart"><svg width="300" height="300"><path id="path" '
                         'd="M100 100L220 100L100 220Z" fill="red"/></svg></div>')
        page.evaluate("""() => {
            const gd = document.getElementById('starplot-chart');
            gd._fullLayout = {xaxis:{_offset:0,_length:300,l2p:x=>x},
                              yaxis:{_offset:0,_length:300,l2p:y=>y}};
            gd._fullData = [];
            gd._starplotGridPick = {entries: [{kind:'path', layerId:'polygon',
                nodeId:'node', x:null,y:null,size:null,rows:null,
                pathElement:document.getElementById('path'),
                names:['name','object_id'],fieldColumns:[['Corrupt'],['wrong']]}]};
        }""")
        yield page
        browser.close()


def source():
    return [{"layer": "polygon", "node": "node", "fields": ["name", "object_id"],
             "payload": ["Nebula", "dso-1"],
             "rings": [[[100, 100], [220, 100], [100, 220], [100, 100]]],
             "clip": [[0, 0], [300, 0], [300, 300], [0, 300]]}]


@pytest.mark.parametrize("mixed", [False, True])
def test_path_only_and_mixed_probes_use_source_metadata(page, mixed):
    if mixed:
        page.evaluate("""() => document.getElementById('starplot-chart')
            ._starplotGridPick.entries.push({x:[50],y:[50],size:[10],
            lineWidth:0,names:['name','object_id'],fieldColumns:[['Star'],['star-1']]})""")
    targets = page.evaluate(harness._PROBE_JS, source())
    paths = [t for t in targets if t["kind"] == "path"]
    assert paths, targets
    assert paths[0]["expected"] == ["Nebula", "dso-1"]
    assert any(t["kind"] == "grid" for t in targets) == mixed


def test_no_entry_control(page):
    page.evaluate("document.getElementById('starplot-chart')._starplotGridPick.entries=[]")
    assert page.evaluate(harness._PROBE_JS, []) == []


@pytest.mark.parametrize("mutation", ["valid", "wrong_id", "wrong_fields", "outside", "clip", "absent", "synthetic", "overlap"])
def test_path_verification_fails_closed(page, mutation):
    page.evaluate("""() => document.getElementById('starplot-chart')._starplotGridPick.entries = [{kind:'path',
        layerId:'polygon',nodeId:'node',x:null,y:null,size:null,
        pathElement:document.getElementById('path')}]""")
    objects = source()
    point = {"customdata": ["Nebula", "dso-1"], "pointIndex": -1,
             "curveNumber": -1, "layer": "polygon", "node": "node"}
    pointer = {"x": 130, "y": 130, "trusted": True}
    if mutation == "wrong_id":
        point["customdata"][1] = "wrong"
    elif mutation == "wrong_fields":
        point["customdata"][0] = "Wrong"
    elif mutation == "outside":
        pointer.update(x=210, y=210)
    elif mutation == "clip":
        objects[0]["clip"] = [[0, 0], [110, 0], [110, 110], [0, 110]]
    elif mutation == "absent":
        objects = []
    elif mutation == "overlap":
        objects.append({**objects[0], "layer": "other", "node": "other"})
    elif mutation == "synthetic":
        pointer["trusted"] = False
    verification = page.evaluate(
        f"args => ({harness._VERIFY_JS})(...args)",
        [{"kind": "path", "entry": 0, "layer": "polygon", "node": "node",
          "expected": ["Nebula", "dso-1"]},
         point, pointer, True, objects],
    )
    assert verification["match"] == ("exact" if mutation == "valid" else None)


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("transport", ["inline", "external", "remote"])
def test_actual_export_trusted_path_probes_after_navigation(tmp_path, monkeypatch, mixed, transport):
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.styles import PolygonStyle

    monkeypatch.chdir(tmp_path)
    plot = InteractiveMapPlot(projection=Miller(), ra_min=30, ra_max=60,
                              dec_min=-10, dec_max=20, resolution=300)
    plot.polygon(points=[(42, 0), (49, 0), (49, 8), (42, 8)],
                 style=PolygonStyle(fill="red", stroke="black"),
                 metadata={"object_id": "m:17", "name": "Source DSO", "type": "dso"})
    if mixed:
        plot.marker(ra=38, dec=12, metadata={"object_id": "star-1", "name": "Source Star", "type": "star"})
    server = harness.serve(tmp_path, 0)
    monkeypatch.setattr(harness, "PORT", server.server_address[1])
    try:
        if transport == "remote":
            plot.export_html("control.html", data_mode="external", library_mode="directory")
            plot.export_html("control.html", data_mode="remote", library_mode="inline",
                             data_url=f"http://127.0.0.1:{harness.PORT}/control.scene/manifest.json")
        else:
            plot.export_html("control.html", data_mode=transport,
                             library_mode="inline" if transport == "inline" else "directory")
        result = harness.browser_phase(tmp_path, "control.html")
    finally:
        server.shutdown()
        server.server_close()
    (tmp_path / "browser-results.json").write_text(json.dumps(result, indent=2))
    (tmp_path / "provenance.json").write_text(json.dumps(
        harness.provenance(transport=transport, dpr=1, browser_version=result.get("browser_version")),
        indent=2,
    ))
    assert not result.get("render_incomplete"), result.get("path_probes")
    assert result["counts"]["pathEntries"] == result["counts"]["pathObjects"] == 1
    if mixed:
        for kind in ("hover", "click"):
            assert result[kind]["expected"]["kind"] == "grid"
            assert result[kind]["actual"]["customdata"] == ["Source Star", "star", "star-1"]
            assert result[kind]["verification"]["match"] == "exact"
            assert result[kind]["pointer"]["trusted"]
    assert set(result["path_probes"]) == {"initial", "pan", "zoom", "reset", "resize"}
    for probes in result["path_probes"].values():
        for probe in probes.values():
            assert probe["verification"]["match"] == "exact"
            assert probe["pointer"]["trusted"]
            assert probe["actual"]["customdata"] == probe["expected"]["expected"]


@pytest.fixture
def exported_polygon(tmp_path, monkeypatch):
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.styles import PolygonStyle

    monkeypatch.chdir(tmp_path)
    plot = InteractiveMapPlot(projection=Miller(), ra_min=30, ra_max=60,
                              dec_min=-10, dec_max=20, resolution=300)
    plot.polygon(points=[(42, 0), (49, 0), (49, 8), (42, 8)],
                 style=PolygonStyle(fill="red", stroke="black"),
                 metadata={"object_id": "m:17", "name": "Source DSO", "type": "dso"})
    plot.export_html("source.html", data_mode="external", library_mode="directory")
    manifest = json.loads((tmp_path / "source.scene" / "manifest.json").read_bytes())
    return tmp_path, manifest


@pytest.mark.parametrize("mutation,expected", [
    ("hash", "source hash mismatch"),
    ("compound", "unsupported compound polygon"),
    ("ambiguous", "ambiguous polygon node"),
])
def test_original_source_extraction_guards(exported_polygon, mutation, expected):
    evidence, manifest = exported_polygon
    layer = next(l for l in manifest["layers"] if l["kind"] == "polygon" and l["interaction"] != "none")
    if mutation == "hash":
        layer["content_hash"] = "sha256:" + "0" * 64
    elif mutation == "ambiguous":
        nodes = manifest["extensions"]["native_display"]["nodes"]
        node = next(n for n in nodes if n.get("layer") == layer["id"])
        nodes.append({**node, "id": "ambiguous-node"})
    else:
        path = evidence / "source.scene" / layer["data_source"]["uri"]
        table = pa.ipc.open_stream(path.read_bytes()).read_all()
        rings = [0] * table.num_rows
        rings[0] = 1
        table = table.set_column(table.schema.get_field_index("ring_id"), "ring_id", pa.array(rings, type=pa.uint32()))
        stream = pa.BufferOutputStream()
        with pa.ipc.new_stream(stream, table.schema) as writer:
            writer.write_table(table)
        raw = stream.getvalue().to_pybytes()
        path.write_bytes(raw)
        layer["content_hash"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError, match=expected):
        harness._source_path_objects(evidence, "source.html", manifest)


@pytest.mark.parametrize("mutation", ["valid", "manifest_hash", "missing", "ambiguous", "wrong_location"])
def test_original_manifest_exact_authority(exported_polygon, mutation):
    evidence, manifest = exported_polygon
    html = evidence / "source.html"
    manifest_path = evidence / "source.scene" / "manifest.json"
    expected_error = ValueError
    if mutation == "manifest_hash":
        manifest["scene_id"] = "tampered-source"
        manifest_path.write_text(json.dumps(manifest))
    elif mutation == "missing":
        manifest_path.rename(manifest_path.with_name("wrong-manifest.json"))
        expected_error = FileNotFoundError
    elif mutation == "ambiguous":
        html.write_text(html.read_text() + 'const source=new StarplotScene.StaticSceneSource({baseUrl:"source.scene/"});')
    elif mutation == "wrong_location":
        html.write_text(html.read_text().replace('baseUrl:"source.scene/"', 'baseUrl:"other.scene/"'))
    if mutation == "valid":
        assert harness._source_manifest(evidence, "source.html") == manifest
    else:
        with pytest.raises(expected_error):
            harness._source_manifest(evidence, "source.html")


@pytest.mark.parametrize("transport", ["svg", "inline", "external", "remote"])
def test_generated_overlay_reads_from_original_example_tree(tmp_path, transport):
    examples = tmp_path / "examples with spaces"
    (examples / "interactive").mkdir(parents=True)
    (examples / "andromeda.jpeg").write_bytes(b"original image")
    dest = tmp_path / "evidence"
    dest.mkdir()
    generated = dest / "run.py"
    original = examples / "overlay.py"
    parent = "parent"
    if transport != "svg":
        original = examples / "interactive" / "overlay.py"
        parent += ".parent"
    original.write_text(f'''from __future__ import annotations
from pathlib import Path
IMAGE = Path(__file__).{parent} / "andromeda.jpeg"
class Recorder:
    def export(self, filename):
        Path(filename).write_bytes(IMAGE.read_bytes())
    def export_html(self, filename, **opts):
        self.export(filename)
p = Recorder()
p.export("overlay.png")
p.export_html("overlay.html", data_mode="inline", library_mode="inline")
''')
    if transport == "svg":
        harness.make_svg_source(original, generated)
    else:
        harness.make_interactive_source(original, generated, transport)
    log = dest / "generated.log"
    assert harness.run_script(generated, dest, log) == 0, log.read_text()
    output = "overlay.svg" if transport == "svg" else "overlay.html"
    assert (dest / output).read_bytes() == b"original image"
    assert not (original.parent / output).exists()


def test_remote_generated_source_preserves_non_p_receiver(tmp_path):
    source = tmp_path / "original.py"
    generated = tmp_path / "remote.py"
    source.write_text('''import json
class Recorder:
    def __init__(self): self.calls = []; self.draws = 0
    def draw(self): self.draws += 1
    def export_html(self, filename, **options):
        self.calls.append([filename, options["data_mode"], options["library_mode"]])
op = Recorder()
op.draw()
op.export_html("optic.html", data_mode="inline", library_mode="inline")
print(json.dumps({"calls": op.calls, "draws": op.draws}))
''')
    harness.make_interactive_source(source, generated, "remote")
    log = tmp_path / "generated.log"
    assert harness.run_script(generated, tmp_path, log) == 0, log.read_text()
    actual = json.loads(log.read_text().splitlines()[0])
    assert actual == {"calls": [["optic.html", "external", "directory"],
                                 ["optic.html", "remote", "inline"]], "draws": 1}
