"""B1 binds unchanged-source runtime exports, not sorted HTML guesses."""

import hashlib
import json
import os
import random
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from tools.visual_parity import harness
from tools.visual_parity.source_svg_reference import capture_native_exports


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_delivery_points_reuse_serialized_independent_reference_hit():
    capture = SimpleNamespace(ordinal=0, height=250)
    target = {"source_route": "(1, 2)"}
    cells = [
        {
            "key": ["example", 0, "inline", 1, "initial"],
            "frame": {"axes_box_source_css": [60, 50, 200, 100]},
            "observation": {"x_range": [10, 110], "y_range": [70, 170]},
            "identity": [
                {
                    "source_route": "(1, 2)",
                    "observed_event": {"type": "hover"},
                    "expected_css": [160, 100],
                }
            ],
        }
    ]
    result = harness.bind_delivery_reference_points(capture, cells, [target])
    assert result[0]["reference_source_point"] == pytest.approx([60, 130])
    assert "reference_source_point" not in target


def test_candidate_runner_preserves_explicit_environment_and_original_import_root(
    tmp_path, monkeypatch
):
    """The real subprocess must retain configured input/settings and seed zero."""
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    script = source_dir / "example.py"
    script.write_text(
        "from __future__ import annotations\n"
        "import json, os, random, sys\nimport numpy as np\n"
        "print(json.dumps([os.environ.get('STARPLOT_DATA_PATH'), "
        "os.environ.get('STARPLOT_LANGUAGE'), random.random(), np.random.random(), "
        "sys.argv[0]]))\n"
    )
    monkeypatch.setenv("STARPLOT_DATA_PATH", str(tmp_path))
    monkeypatch.setenv("STARPLOT_LANGUAGE", "zh-cn")
    env = os.environ.copy()
    log = tmp_path / "candidate.log"
    assert (
        harness.run_script(script, tmp_path, log, env=env, import_root=source_dir) == 0
    )
    assert json.loads(log.read_text().splitlines()[0]) == [
        str(tmp_path),
        "zh-cn",
        random.Random(0).random(),
        np.random.RandomState(0).random_sample(),
        str(script),
    ]


BODY = '''"""Unchanged, catalog-free actual stock plot fixture."""
from __future__ import annotations
from starplot import MapPlot, Miller
from pathlib import Path
from PIL import Image
from starplot.settings import settings
import hashlib, json, os, random, sys
import numpy as np
import starplot
from skyfield import iokit

assert Path(starplot.__file__).resolve().is_relative_to(Path(os.environ["B1_PRODUCT_ROOT"]))
assert (settings.data_path / "de440s.bsp").is_file()
def no_download(*args, **kwargs):
    raise AssertionError("B1 fixture must never download data")
iokit.download = no_download

Path("nested").mkdir()
def make():
    return MapPlot(projection=Miller(), ra_min=30, ra_max=60,
                   dec_min=-10, dec_max=20, resolution=120)
p = make()
q = make()
p.marker(ra=38, dec=12, metadata={"object_id": "p-before"})
p.export(f"nested/z-{1}.png")
p.marker(ra=42, dec=10, metadata={"object_id": "p-after"})
p.export("nested/middle.png")
q.marker(ra=48, dec=5, metadata={"object_id": "q"})
q.export("last.png")
with Image.open("last.png") as image:
    image.save("postprocessed.png")
Path("environment.json").write_text(json.dumps({
    "locator": os.environ["STARPLOT_DATA_PATH"],
    "settings_locator": str(settings.data_path),
    "language": settings.language, "precision": settings.precision,
    "font_setting": os.environ.get("STARPLOT_FONT_FIXTURE"),
    "random": [random.random(), np.random.random()],
    "argv": sys.argv, "file": __file__,
    "product_file": starplot.__file__,
    "product_file_sha256": hashlib.sha256(Path(starplot.__file__).read_bytes()).hexdigest(),
}))
p.ephemeris.close()
q.ephemeris.close()
'''


def make_pair(root, *, nested=True, suffix=""):
    name = "nested/fixture" if nested else "fixture"
    original = root / "examples" / f"{name}.py"
    paired = root / "examples/interactive" / f"{name}_interactive.py"
    original.parent.mkdir(parents=True)
    paired.parent.mkdir(parents=True)
    original.write_text(BODY + suffix)
    text = (
        (BODY + suffix)
        .replace(
            "from starplot import MapPlot, Miller",
            "from starplot import Miller\nfrom starplot.interactive import InteractiveMapPlot",
        )
        .replace("return MapPlot(", "return InteractiveMapPlot(")
    )
    for receiver, filename in (
        ("p", 'f"nested/z-{1}.png"'),
        ("p", '"nested/middle.png"'),
        ("q", '"last.png"'),
    ):
        line = f"{receiver}.export({filename})"
        html = filename.replace(".png", ".html")
        text = text.replace(
            line,
            line
            + f'\n{receiver}.export_html({html}, data_mode="inline", library_mode="inline")',
        )
    paired.write_text(text)
    return name, original, paired


@pytest.fixture
def configured_data(tmp_path, monkeypatch):
    """Only an existing readonly ephemeris is used; no catalogs/downloads."""
    locator = tmp_path / "configured-data"
    locator.mkdir()
    ephemeris = harness.ROOT / "de440s.bsp"
    assert ephemeris.is_file()
    (locator / "de440s.bsp").symlink_to(ephemeris)
    monkeypatch.setenv("STARPLOT_DATA_PATH", str(locator))
    monkeypatch.setenv("STARPLOT_LANGUAGE", "zh-cn")
    monkeypatch.setenv("STARPLOT_PRECISION", "5")
    monkeypatch.setenv("STARPLOT_FONT_FIXTURE", "inherited-font-setting")
    monkeypatch.setenv("B1_PRODUCT_ROOT", str(harness.ROOT))
    return locator


@pytest.fixture
def real_outputs(tmp_path, configured_data):
    _, original, paired = make_pair(tmp_path / "repo")
    captures = capture_native_exports(original, tmp_path / "native")
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        (str(harness.ROOT / "src"), env.get("PYTHONPATH", ""))
    )
    assert (
        harness.run_script(
            paired,
            candidate,
            candidate / "generator.log",
            env=env,
            import_root=paired.parent,
        )
        == 0
    )
    return captures, candidate


def test_complete_real_outputs_preserve_ordinal_receiver_and_snapshot(real_outputs):
    captures, candidate = real_outputs
    bindings = harness.bind_outputs(captures, candidate)
    assert [b.capture for b in bindings] == list(captures)
    assert [b.capture.ordinal for b in bindings] == [0, 1, 2]
    assert [b.capture.receiver_ordinal for b in bindings] == [0, 0, 1]
    assert [Path(b.html_path).relative_to(candidate).as_posix() for b in bindings] == [
        "nested/z-1.html",
        "nested/middle.html",
        "last.html",
    ]
    for binding in bindings:
        assert binding.html_sha256 == sha(Path(binding.html_path))
        assert "plotly" in Path(binding.html_path).read_text().lower()
        assert binding.source_snapshot_sha256 == sha(
            Path(binding.capture.svg_path).parent / "source-capture.json"
        )
    assert captures[0].svg_sha256 != captures[1].svg_sha256
    assert (Path(captures[0].svg_path).parent / "postprocessed.png").is_file()


@pytest.mark.parametrize(
    "damage",
    [
        "extra",
        "missing",
        "empty",
        "duplicate",
        "absolute",
        "parent",
        "symlink",
        "snapshot",
        "svg",
        "wrong-seed",
        "locator-provenance",
        "incomplete",
    ],
)
def test_binding_fails_closed_after_genuine_capture(real_outputs, damage):
    captures, candidate = real_outputs
    first = candidate / "nested/z-1.html"
    native = Path(captures[0].svg_path).parent
    if damage == "extra":
        (candidate / "aaa-first.html").write_bytes(first.read_bytes())
    elif damage == "missing":
        first.unlink()
    elif damage == "empty":
        first.write_bytes(b"")
    elif damage == "duplicate":
        captures = (*captures, captures[0])
    elif damage in {"absolute", "parent"}:
        name = str(first) if damage == "absolute" else "../outside.png"
        captures = (replace(captures[0], runtime_filename=name), *captures[1:])
    elif damage == "symlink":
        outside = candidate.parent / "outside.html"
        first.rename(outside)
        first.symlink_to(outside)
    elif damage == "snapshot":
        (native / "source-capture.json").write_text("[]")
    elif damage == "svg":
        Path(captures[0].svg_path).write_bytes(b"changed")
    elif damage == "wrong-seed":
        captures = (replace(captures[0], seed=1), *captures[1:])
    elif damage == "locator-provenance":
        provenance = json.loads((native / "source-provenance.json").read_text())
        provenance["source"]["original_sha256"] = "0" * 64
        (native / "source-provenance.json").write_text(json.dumps(provenance))
    else:
        captures = captures[:-1]
    with pytest.raises(ValueError):
        harness.bind_outputs(captures, candidate)


def test_transformed_generation_is_unchanged_nested_and_explicitly_unverified(
    tmp_path, monkeypatch, configured_data
):
    root = tmp_path / "repo"
    name, original, paired = make_pair(root)
    # Sibling import and __file__ resolve at the original paired source, not a copy.
    for parent in (original.parent, paired.parent):
        (parent / "sibling.txt").write_text("sibling data")
        (parent / "sibling_namespace").mkdir()
    extra = (
        "\nimport sibling_namespace\n"
        'assert Path(__file__).with_name("sibling.txt").read_text() == "sibling data"\n'
        'assert str(Path(__file__).parent / "sibling_namespace") in sibling_namespace.__path__\n'
    )
    original.write_text(original.read_text() + extra)
    paired.write_text(paired.read_text() + extra)
    fingerprints = [sha(original), sha(paired)]
    monkeypatch.setattr(harness, "ROOT", root)
    monkeypatch.setattr(
        harness, "browser_phase", lambda *a, **k: pytest.fail("legacy browser")
    )
    result = harness.run_example(
        name, tmp_path / "evidence", browser=False, contract="source-transformed-v1"
    )
    assert result["stem"] == name
    assert result["verdict"]["verdict"] == "UNVERIFIED"
    record = json.loads(Path(result["record_path"]).read_text())
    assert record["actual_read_provenance"]["status"] == (
        "OBSERVED_READER_INPUTS_V1:PASS"
    )
    assert record["browser"] == "NOT_RUN"
    assert record["scope_complete"] is False
    assert record["missing_obligations"] == ["C", "D"]
    assert record["generator_rc"] == {"native": 0, "interactive": 0}
    start, end = record["product_source_start"], record["product_source_end"]
    assert set(start["trees"]) == {"src", "examples"}
    assert start["trees"] == end["trees"]
    assert record["product_source_clean_stable"] == (
        not start["product_dirty"] and not end["product_dirty"]
    )
    assert len(record["bindings"]) == 3
    assert record["source"]["source_diff"]
    assert fingerprints == [sha(original), sha(paired)]
    native = Path(result["record_path"]).parent / "native"
    candidate = native.parent / "candidate"
    source_env = json.loads((native / "environment.json").read_text())
    candidate_env = json.loads((candidate / "environment.json").read_text())
    for values, script in ((source_env, original), (candidate_env, paired)):
        assert values["locator"] == values["settings_locator"] == str(configured_data)
        assert values["language"] == "zh-cn"
        assert values["precision"] == 5
        assert values["font_setting"] == "inherited-font-setting"
        assert values["random"] == [
            random.Random(0).random(),
            np.random.RandomState(0).random_sample(),
        ]
        assert values["argv"] == [str(script)]
        assert values["file"] == str(script)
        assert Path(values["product_file"]).is_relative_to(
            Path(os.environ["B1_PRODUCT_ROOT"])
        )
        assert values["product_file_sha256"] == sha(Path(values["product_file"]))
    assert os.environ["STARPLOT_DATA_PATH"] == str(configured_data)
    with pytest.raises(FileExistsError):
        harness.run_example(
            name, tmp_path / "evidence", contract="source-transformed-v1"
        )


def test_transformed_generation_binds_input_manifests_and_records_provenance(
    tmp_path, monkeypatch, configured_data
):
    root = tmp_path / "repo"
    name, original, paired = make_pair(root)
    monkeypatch.setattr(harness, "ROOT", root)
    result = harness.run_example(
        name, tmp_path / "evidence", browser=False, contract="source-transformed-v1"
    )
    record = json.loads(Path(result["record_path"]).read_text())
    provenance = record["actual_read_provenance"]
    assert provenance["status"] == "OBSERVED_READER_INPUTS_V1:PASS"
    native = Path(result["record_path"]).parent / "native"
    candidate = Path(result["record_path"]).parent / "candidate"
    source_manifest = json.loads(
        (native / "source-input-data.json").read_text()
    )
    candidate_manifest = json.loads(
        (candidate / "candidate-input-data.json").read_text()
    )
    for manifest, role, script in (
        (source_manifest, "source", original),
        (candidate_manifest, "candidate", paired),
    ):
        assert manifest["schema"] == "input-provenance-v1"
        assert manifest["role"] == role
        assert manifest["script"]["path"] == str(script)
        assert manifest["script"]["sha256"] == sha(script)
        assert manifest["completed"] is True
        assert manifest["status"] == "complete", manifest["reasons"]
        assert manifest["startup_clean"]["clean"] is True
        assert manifest["uncovered"]
    assert source_manifest["files"], "source child must record actual reads"
    assert candidate_manifest["files"]
    comparison = provenance["comparison"]
    assert comparison["status"] == "PASS"
    assert comparison["uncovered"]
    assert provenance["source_manifest_sha256"] == sha(
        native / "source-input-data.json"
    )
    assert provenance["candidate_manifest_sha256"] == sha(
        candidate / "candidate-input-data.json"
    )
    assert record["missing_obligations"] == ["C", "D"]
    assert record["verdict"]["missing_obligations"] == ["C", "D"]
    assert result["verdict"]["verdict"] == "UNVERIFIED"


def _git_fixture(root, monkeypatch):
    """Use a real temporary Git repository to exercise source tree boundaries."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    git("init", "-q")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "Fixture")
    interactive = root / "src/starplot/interactive/runtime.js"
    interactive.parent.mkdir(parents=True)
    interactive.write_text("old runtime")
    native = root / "src/starplot/native.py"
    native.write_text("old native")
    git("add", ".")
    git("commit", "-qm", "original")
    monkeypatch.setattr(harness, "_product_git", git)
    return git, interactive, native


def test_native_reuse_admits_only_committed_interactive_changes(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    make_pair(root)
    git, interactive, native = _git_fixture(root, monkeypatch)
    before = harness.product_source_provenance()
    generation = {
        "product_source_start": before,
        "product_source_end": before,
        "product_source_clean_stable": True,
    }
    interactive.write_text("updated runtime")
    with pytest.raises(ValueError, match="clean committed"):
        harness._reuse_product_origin(generation, harness.product_source_provenance(), None)
    git("add", ".")
    git("commit", "-qm", "interactive change")
    current = harness.product_source_provenance()
    recorded, changed = harness._reuse_product_origin(generation, current, None)
    assert recorded == before
    assert changed == ["src/starplot/interactive/runtime.js"]
    recorded, changed = harness._reuse_product_origin({}, current, before["revision"])
    assert recorded["legacy_revision_supplied"] is True
    assert recorded["trees"] == before["trees"]
    assert changed == ["src/starplot/interactive/runtime.js"]
    with pytest.raises(ValueError, match="explicit source-revision"):
        harness._reuse_product_origin({}, current, None)
    with pytest.raises(ValueError, match="legacy generation"):
        harness._reuse_product_origin(generation, current, before["revision"])
    bad = dict(generation, product_source_end=dict(before, product_dirty=True))
    with pytest.raises(ValueError, match="clean stable"):
        harness._reuse_product_origin(bad, current, before["revision"])
    bad = dict(generation, product_source_end=dict(before, trees=current["trees"]))
    with pytest.raises(ValueError, match="clean stable"):
        harness._reuse_product_origin(bad, current, None)
    native.write_text("changed native")
    git("add", ".")
    git("commit", "-qm", "noninteractive change")
    with pytest.raises(ValueError, match="noninteractive"):
        harness._reuse_product_origin(generation, harness.product_source_provenance(), None)
    original = root / "examples/nested/fixture.py"
    original.write_text(original.read_text() + "\n# changed source\n")
    git("add", ".")
    git("commit", "-qm", "example change")
    with pytest.raises(ValueError, match="noninteractive"):
        harness._reuse_product_origin(generation, harness.product_source_provenance(), None)


def test_native_reuse_reexports_candidate_without_mutating_original_evidence(
    tmp_path, monkeypatch, configured_data
):
    root = tmp_path / "repo"
    name, _, paired = make_pair(root)
    monkeypatch.setattr(harness, "ROOT", root)
    git, interactive, _ = _git_fixture(root, monkeypatch)
    result = harness.run_example(
        name, tmp_path / "prior", browser=False, contract="source-transformed-v1"
    )
    prior = Path(result["record_path"]).parent
    old = json.loads((prior / "generation.json").read_text())
    assert old["actual_read_provenance"]["status"] == "OBSERVED_READER_INPUTS_V1:PASS"
    assert old["product_source_clean_stable"] is True
    previous = {p.relative_to(prior): sha(p) for p in prior.rglob("*") if p.is_file()}
    interactive.write_text("current runtime")
    git("add", ".")
    git("commit", "-qm", "updated product")
    monkeypatch.setattr(
        harness, "capture_native_exports", lambda *a, **kw: pytest.fail("native was rerun")
    )
    runner = harness.run_script
    candidate_calls = []
    def rerun(script, *args, **kwargs):
        candidate_calls.append(script)
        return runner(script, *args, **kwargs)
    monkeypatch.setattr(harness, "run_script", rerun)
    result = harness.run_example(
        name, tmp_path / "current", browser=False, contract="source-transformed-v1",
        reuse_native_from=prior,
    )
    current = Path(result["record_path"]).parent
    record = json.loads((current / "generation.json").read_text())
    assert record["actual_read_provenance"]["status"] == "OBSERVED_READER_INPUTS_V1:PASS", record.get("actual_read_provenance")
    assert record["generator_rc"] == {"native": None, "interactive": 0}
    assert record["product_source_clean_stable"] is True
    assert candidate_calls == [paired]
    assert (current / "native").is_symlink()
    assert (current / "native").resolve() == prior / "native"
    reuse = record["native_reuse"]
    assert reuse["generation_sha256"] == previous[Path("generation.json")]
    assert reuse["source_manifest_sha256"] == old["actual_read_provenance"]["source_manifest_sha256"]
    assert reuse["changed_interactive_paths"] == ["src/starplot/interactive/runtime.js"]
    assert reuse["original_product"] == old["product_source_end"]
    assert reuse["current_product"] == record["product_source_end"]
    assert [b["source_svg_sha256"] for b in record["bindings"]] == [
        b["source_svg_sha256"] for b in old["bindings"]
    ]
    assert all(Path(b["html_path"]).is_relative_to(current) for b in record["bindings"])
    assert record["browser"] == "NOT_RUN"
    assert record["verdict"]["verdict"] == "UNVERIFIED"
    assert previous == {p.relative_to(prior): sha(p) for p in prior.rglob("*") if p.is_file()}

    with pytest.raises(ValueError, match="separate"):
        harness.run_example(name, prior / "new", browser=False,
            contract="source-transformed-v1", reuse_native_from=prior)

    case = harness.discover_examples(root).cases[0]
    product = harness.product_source_provenance()
    for damage in ("source", "manifest_hash", "svg_binding", "dirty"):
        broken = json.loads(json.dumps(old))
        if damage == "source":
            broken["source"]["original_sha256"] = "0" * 64
        elif damage == "manifest_hash":
            broken["actual_read_provenance"]["source_manifest_sha256"] = "0" * 64
        elif damage == "svg_binding":
            broken["bindings"][0]["source_svg_sha256"] = "0" * 64
        elif damage == "dirty":
            broken["product_source_end"]["product_dirty"] = True
        (prior / "generation.json").write_text(json.dumps(broken))
        with pytest.raises(ValueError):
            harness._prepare_native_reuse(prior, case, product, None)
    (prior / "generation.json").write_text(json.dumps(old))

    # Actual input and execution-context drift in a newly generated candidate
    # is never allowed to inherit the old reader-input PASS.
    manifest = current / "candidate/candidate-input-data.json"
    candidate_input = json.loads(manifest.read_text())
    candidate_input["settings_context"]["STARPLOT_LANGUAGE"] = "other"
    manifest.write_text(json.dumps(candidate_input))
    comparison = harness._compare_reused_inputs(
        prior / "native/source-input-data.json", manifest, case, reuse
    )
    assert comparison["status"] == "FAIL"
    assert "reused native settings_context differs" in comparison["differences"]


@pytest.mark.parametrize("failure", ["native", "candidate", "mutation"])
def test_failures_restore_parent_environment(
    tmp_path, monkeypatch, configured_data, failure
):
    root = tmp_path / "repo"
    suffix = ""
    if failure == "native":
        suffix = '\nraise RuntimeError("fixture failure")\n'
    elif failure == "candidate":
        suffix = '\nif "Interactive" in type(p).__name__: raise RuntimeError("fixture failure")\n'
    elif failure == "mutation":
        suffix = '\nif "Interactive" in type(p).__name__: Path(__file__).write_text("# changed")\n'
    name, _, _ = make_pair(root, suffix=suffix)
    monkeypatch.setattr(harness, "ROOT", root)
    # Relative configured locator must be restored byte-for-byte, even on failures.
    relative = os.path.relpath(configured_data, Path.cwd())
    monkeypatch.setenv("STARPLOT_DATA_PATH", relative)
    before = os.environ.copy()
    result = harness.run_example(
        name, tmp_path / "evidence", browser=False, contract="source-transformed-v1"
    )
    assert result["verdict"]["verdict"] == "UNVERIFIED"
    record = json.loads(Path(result["record_path"]).read_text())
    assert record["generation_error"]
    assert record["actual_read_provenance"]["status"] == (
        "OBSERVED_READER_INPUTS_V1:BLOCKED"
    )
    assert record["verdict"]["missing_obligations"] == ["B2", "C", "D"]
    assert dict(os.environ) == before
    assert record["environment"]["configured_data_locator"] == relative
    assert record["environment"]["bound_data_locator"] == str(configured_data)


def test_run_script_record_inputs_requires_inherited_environment(tmp_path):
    script = tmp_path / "noop.py"
    script.write_text("x = 1\n")
    with pytest.raises(ValueError, match="inherited environment"):
        harness.run_script(
            script,
            tmp_path,
            tmp_path / "log.txt",
            record_inputs_to=tmp_path / "manifest.json",
        )


def test_transformed_generation_provenance_fails_on_undeclared_candidate_extra(
    tmp_path, monkeypatch, configured_data
):
    root = tmp_path / "repo"
    extra = tmp_path / "extra-input.yaml"
    extra.write_text("marker: {size: 4}\n")
    suffix = (
        "\nif 'Interactive' in type(p).__name__:\n"
        f"    open({str(extra)!r}).read()\n"
    )
    name, _, _ = make_pair(root, suffix=suffix)
    monkeypatch.setattr(harness, "ROOT", root)
    result = harness.run_example(
        name, tmp_path / "evidence", browser=False, contract="source-transformed-v1"
    )
    record = json.loads(Path(result["record_path"]).read_text())
    provenance = record["actual_read_provenance"]
    assert provenance["status"] == "OBSERVED_READER_INPUTS_V1:FAIL"
    assert provenance["comparison"]["status"] == "FAIL"
    assert any(
        "candidate-only" in d for d in provenance["comparison"]["differences"]
    )
    assert record["missing_obligations"] == ["C", "D"]
    assert result["verdict"]["verdict"] == "UNVERIFIED"


def test_unimplemented_transport_and_invalid_locator_are_not_run(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    name, _, _ = make_pair(root)
    monkeypatch.setattr(harness, "ROOT", root)
    monkeypatch.setenv("STARPLOT_DATA_PATH", str(tmp_path / "absent"))
    with pytest.raises(ValueError, match="inline"):
        harness.run_example(
            name, tmp_path / "ev", transport="remote", contract="source-transformed-v1"
        )
    with pytest.raises(ValueError, match="data"):
        harness.run_example(name, tmp_path / "ev", contract="source-transformed-v1")


def test_default_locator_and_absent_parent_variables_are_restored(
    tmp_path, monkeypatch, configured_data
):
    root = tmp_path / "repo"
    name, _, _ = make_pair(root)
    (root / "de440s.bsp").symlink_to(configured_data / "de440s.bsp")
    monkeypatch.setattr(harness, "ROOT", root)
    monkeypatch.delenv("STARPLOT_DATA_PATH")
    monkeypatch.delenv("PYTHONHASHSEED", raising=False)
    before = os.environ.copy()
    result = harness.run_example(
        name, tmp_path / "ev", browser=False, contract="source-transformed-v1"
    )
    record = json.loads(Path(result["record_path"]).read_text())
    assert "generation_error" not in record
    assert record["environment"]["configured_data_locator"] is None
    assert record["environment"]["bound_data_locator"] == str(root)
    assert record["generator_rc"] == {"native": 0, "interactive": 0}
    assert dict(os.environ) == before
