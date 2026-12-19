"""H2 observed reader-input provenance — contract tests.

The observer is child-local by contract: tests exercise it in fresh Python
subprocesses so a polluted pytest process can never weaken the startup witness.
``compare_input_records`` is a pure parent-side function and is tested in
process.  See ``docs/handoffs/2026-10-24/H2-provenance-contract.md``.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools.visual_parity import input_data_provenance as idp

ROOT = Path(__file__).resolve().parents[2]
EPHEMERIS = ROOT / "de440s.bsp"
FONT_DIR = ROOT / "src/starplot/styles/fonts-library"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def child_env(tmp_path, *, data_path=None, extra=None):
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        (str(ROOT), str(ROOT / "src"), env.get("PYTHONPATH", ""))
    )
    env["PYTHONHASHSEED"] = "0"
    if data_path is not None:
        env["STARPLOT_DATA_PATH"] = str(data_path)
    for key, value in (extra or {}).items():
        env[key] = str(value)
    return env


def run_observed(tmp_path, body, *, role="candidate", env=None, pre="", tail=""):
    """Run ``body`` under record_input_data in a fresh child process."""
    script = tmp_path / "case.py"
    script.write_text(body)
    workdir = tmp_path / "work"
    workdir.mkdir()
    bootstrap = (
        "import sys\nsys.modules['readline'] = None\nsys.argv = sys.argv[1:]\n"
        + pre
        + "import builtins as _b\n_open_before = _b.open\n"
        + "from tools.visual_parity.input_data_provenance import record_input_data\n"
        + "try:\n"
        + "    with record_input_data('input-data.json', role="
        + repr(role)
        + ", script=sys.argv[0], seed=0):\n"
        + "        import runpy\n"
        + "        runpy.run_path(sys.argv[0], run_name='__main__')\n"
        + "except BaseException as _e:\n"
        + "    _child_exc = _e\n"
        + "else:\n"
        + "    _child_exc = None\n"
        + tail
    )
    proc = subprocess.run(
        [sys.executable, "-c", bootstrap, str(script)],
        cwd=workdir,
        env=env if env is not None else child_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    manifest_path = workdir / "input-data.json"
    manifest = (
        json.loads(manifest_path.read_text()) if manifest_path.is_file() else None
    )
    return proc, manifest, workdir


def resolved_paths(manifest):
    return {f["resolved"] for f in manifest["files"]}


def test_module_importable_without_starplot(tmp_path):
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import tools.visual_parity.input_data_provenance; "
                "assert not any(m.split('.')[0] in {'starplot','skyfield','jplephem',"
                "'fontTools','ibis','duckdb','pandas','pyarrow'} for m in sys.modules)"
            ),
        ],
        cwd=tmp_path,
        env=child_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_records_parquet_outside_configured_data_path(tmp_path):
    configured = tmp_path / "configured"
    configured.mkdir()
    decoy = configured / "never-read.parquet"
    outside = tmp_path / "outside.parquet"
    body = (
        "import os\n"
        "from pathlib import Path\n"
        "import pyarrow as pa, pyarrow.parquet as pq\n"
        "outside = Path(os.environ['OUTSIDE_PQ'])\n"
        "pq.write_table(pa.table({'a': [1, 2]}), outside)\n"
        "import ibis\n"
        "con = ibis.duckdb.connect()\n"
        "t = con.read_parquet(str(outside))\n"
        "assert int(t.count().execute()) == 2\n"
    )
    env = child_env(
        tmp_path, data_path=configured, extra={"OUTSIDE_PQ": outside}
    )
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    assert manifest["status"] == "complete", manifest["reasons"]
    paths = resolved_paths(manifest)
    assert str(outside.resolve()) in paths
    assert str(decoy.resolve()) not in paths
    assert any(
        e["api"].endswith("read_parquet") for e in manifest["events"]
    )


def test_same_path_byte_mutation_between_call_and_completion_blocks(tmp_path):
    target = tmp_path / "mutated.parquet"
    body = (
        "import os\nfrom pathlib import Path\n"
        "import pyarrow as pa, pyarrow.parquet as pq\n"
        "p = Path(os.environ['TARGET'])\n"
        "pq.write_table(pa.table({'a': [1]}), p)\n"
        "import ibis\n"
        "con = ibis.duckdb.connect()\n"
        "con.read_parquet(str(p))\n"
        "p.write_bytes(b'mutated-bytes-after-read')\n"
    )
    env = child_env(tmp_path, extra={"TARGET": target})
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    entry = next(
        f for f in manifest["files"] if f["resolved"] == str(target.resolve())
    )
    assert entry["stable"] is False
    assert entry["sha256_before"] != entry["sha256_after"]
    assert manifest["status"] == "blocked"


def test_glob_expansion_recorded_and_reexpansion_detects_set_change(tmp_path):
    data = tmp_path / "globbed"
    data.mkdir()
    body = (
        "import os\nfrom pathlib import Path\n"
        "import pyarrow as pa, pyarrow.parquet as pq\n"
        "d = Path(os.environ['GLOB_DIR'])\n"
        "pq.write_table(pa.table({'a': [1]}), d / 'a.parquet')\n"
        "pq.write_table(pa.table({'a': [2]}), d / 'b.parquet')\n"
        "import ibis\n"
        "con = ibis.duckdb.connect()\n"
        "con.read_parquet(str(d / '*.parquet'))\n"
        "pq.write_table(pa.table({'a': [3]}), d / 'c.parquet')\n"
    )
    env = child_env(tmp_path, extra={"GLOB_DIR": data})
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    expansion = manifest["glob_expansions"][0]
    assert len(expansion["files_before"]) == 2
    assert len(expansion["files_after"]) == 3
    assert expansion["stable"] is False
    assert manifest["status"] == "blocked"


def test_missing_literal_binds_as_call_error_and_unmatched_glob_expands_empty(
    tmp_path,
):
    missing = tmp_path / "absent.parquet"
    body = (
        "import os\nimport ibis\n"
        "con = ibis.duckdb.connect()\n"
        "for spelled in (os.environ['MISSING'], os.environ['NOMATCH']):\n"
        "    try:\n        con.read_parquet(spelled)\n"
        "    except Exception:\n        pass\n"
    )
    env = child_env(
        tmp_path,
        extra={
            "MISSING": missing,
            "NOMATCH": str(tmp_path / "emptydir" / "*.parquet"),
        },
    )
    (tmp_path / "emptydir").mkdir()
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    errors = [
        e
        for e in manifest["events"]
        if e["api"].endswith("read_parquet") and e["result"] == "error"
    ]
    assert len(errors) == 2
    assert all(
        g["files_before"] == [] for g in manifest["glob_expansions"]
    )
    assert manifest["unsupported"] == []
    assert manifest["status"] == "complete"


def test_directory_spelled_input_is_unsupported_and_blocks(tmp_path):
    body = (
        "import os\nimport ibis\n"
        "con = ibis.duckdb.connect()\n"
        "try:\n    con.read_parquet(os.environ['ADIR'])\n"
        "except Exception:\n    pass\n"
    )
    env = child_env(tmp_path, extra={"ADIR": tmp_path})
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    assert manifest["status"] == "blocked"
    assert manifest["unsupported"]


def test_remote_parquet_url_is_unsupported_and_blocks(tmp_path):
    body = (
        "import ibis\n"
        "con = ibis.duckdb.connect()\n"
        "try:\n"
        "    con.read_parquet('https://data.invalid/remote.parquet')\n"
        "except Exception:\n    pass\n"
    )
    proc, manifest, _ = run_observed(tmp_path, body)
    assert proc.returncode == 0, proc.stderr
    assert manifest["status"] == "blocked"
    assert any("read_parquet" in u["api"] for u in manifest["unsupported"])


def test_pkg_resources_record_skyfield_npz_payloads_before_starplot_import(
    tmp_path,
):
    body = (
        "from skyfield.api import load\n"
        "ts = load.timescale()\n"
        "assert ts is not None\n"
    )
    proc, manifest, _ = run_observed(tmp_path, body)
    assert proc.returncode == 0, proc.stderr
    resources = manifest["package_resources"]
    assert resources, "skyfield bundled npz payloads must be recorded"
    for entry in resources:
        assert entry["package"].split(".")[0] == "skyfield"
        assert entry["payload_sha256"]
        if entry["resolved_path"]:
            assert Path(entry["resolved_path"]).is_file()
            assert sha(entry["resolved_path"]) == entry["sha256_before"]
            assert entry["stable"] is True
    assert manifest["status"] == "complete", manifest["reasons"]


def test_late_observer_after_skyfield_import_is_blocked(tmp_path):
    _, manifest, _ = run_observed(
        tmp_path, "x = 1\n", pre="import skyfield\n"
    )
    assert manifest["startup_clean"]["clean"] is False
    assert "skyfield" in manifest["startup_clean"]["preimported"]
    assert manifest["status"] == "blocked"


def test_spk_open_records_actual_ephemeris_and_stable_hash(tmp_path):
    body = (
        "import os\n"
        "from jplephem.spk import SPK\n"
        "k = SPK.open(os.environ['BSP'])\n"
        "assert k.segments\n"
        "k.close()\n"
        "from skyfield.api import Loader\n"
        "eph = Loader(os.environ['BSP_DIR'])('de440s.bsp')\n"
        "assert eph.segments\n"
    )
    env = child_env(tmp_path, extra={"BSP": EPHEMERIS, "BSP_DIR": ROOT})
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    entry = next(
        f
        for f in manifest["files"]
        if f["resolved"] == str(EPHEMERIS.resolve())
    )
    assert entry["sha256_before"] == sha(EPHEMERIS)
    assert entry["stable"] is True
    apis = {e["api"] for e in manifest["events"]}
    assert "jplephem.spk.SPK.open" in apis
    assert "skyfield.iokit.Loader._assure" in apis
    assert manifest["status"] == "complete", manifest["reasons"]


def test_loader_open_local_path_records_via_joined_path(tmp_path):
    body = (
        "import os\n"
        "from skyfield.api import Loader\n"
        "f = Loader(os.environ['BSP_DIR']).open('de440s.bsp')\n"
        "f.close()\n"
    )
    env = child_env(tmp_path, extra={"BSP_DIR": ROOT})
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    event = next(
        e
        for e in manifest["events"]
        if e["api"] == "skyfield.iokit.Loader.open"
    )
    assert event["result"] == "ok"
    assert event["normalized"] == str((ROOT / "de440s.bsp").resolve())
    assert str(EPHEMERIS.resolve()) in resolved_paths(manifest)


def test_ttfont_index_and_selected_font_reads_preserved_in_order(tmp_path):
    first = FONT_DIR / "inter/Inter-Regular.ttf"
    second = FONT_DIR / "gfs-didot/GFSDidot-Regular.ttf"
    body = (
        "import os\n"
        "from fontTools.ttLib import TTFont\n"
        "a = TTFont(os.environ['FONT_A'])\n"
        "b = TTFont(os.environ['FONT_B'])\n"
        "assert a is not b\n"
    )
    env = child_env(tmp_path, extra={"FONT_A": first, "FONT_B": second})
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    events = [
        e for e in manifest["events"] if e["api"] == "fontTools.ttLib.TTFont"
    ]
    assert [e["normalized"] for e in events] == [
        str(first.resolve()),
        str(second.resolve()),
    ]
    assert events[0]["seq"] < events[1]["seq"]
    assert manifest["status"] == "complete", manifest["reasons"]


def test_ttfont_stream_input_is_unsupported_and_blocks(tmp_path):
    body = (
        "import io\n"
        "from fontTools.ttLib import TTFont\n"
        "data = open(r'%s', 'rb').read()\n"
        "t = TTFont(io.BytesIO(data))\n"
        "assert t is not None\n" % (FONT_DIR / "inter/Inter-Regular.ttf")
    )
    proc, manifest, _ = run_observed(tmp_path, body)
    assert proc.returncode == 0, proc.stderr
    assert manifest["status"] == "blocked"
    assert any(
        u["api"] == "fontTools.ttLib.TTFont" for u in manifest["unsupported"]
    )


def test_style_yaml_reads_recorded_and_other_opens_pass_through(tmp_path):
    body = (
        "import starplot\n"
        "from pathlib import Path\n"
        "Path('script-own.txt').write_text('own data')\n"
        "Path('script-own.txt').read_text()\n"
    )
    proc, manifest, workdir = run_observed(tmp_path, body)
    assert proc.returncode == 0, proc.stderr
    paths = resolved_paths(manifest)
    assert any(
        "/styles/ext/" in p and p.endswith(".yml") for p in paths
    ), "starplot style YAML import reads must be recorded"
    assert str((workdir / "script-own.txt").resolve()) not in paths
    assert manifest["status"] == "complete", manifest["reasons"]


def test_overlay_image_open_records_real_input_but_not_generated_png(tmp_path):
    original = ROOT / "examples/andromeda.jpeg"
    body = """import os
from pathlib import Path
from PIL import Image
with Image.open(Path(os.environ["OVERLAY"])) as image:
    image.thumbnail((20, 20))
    image.save("result.png")
with Image.open("result.png") as postprocess:
    postprocess.load()
"""
    proc, manifest, cwd = run_observed(
        tmp_path, body, env=child_env(tmp_path, extra={"OVERLAY": original})
    )
    assert proc.returncode == 0, proc.stderr
    assert manifest["status"] == "complete", manifest["reasons"]
    assert (cwd / "result.png").is_file()
    assert str((cwd / "result.png").resolve()) not in resolved_paths(manifest)
    events = [
        e for e in manifest["events"] if e["normalized"] == str(original.resolve())
    ]
    assert len(events) == 1 and events[0]["caller"] == "PIL.Image"
    entry = next(
        f for f in manifest["files"] if f["resolved"] == str(original.resolve())
    )
    assert entry["stable"] and entry["sha256_before"] == entry["sha256_after"] == sha(
        original
    )


def test_output_readback_under_child_cwd_is_not_recorded(tmp_path):
    outside = tmp_path / "outside-style.yml"
    outside.write_text("{}\n")
    body = (
        "import os\n"
        "from pathlib import Path\n"
        "from starplot.styles import PlotStyle\n"
        "Path('in-cwd.yml').write_text('{}\\n')\n"
        "for target in ('in-cwd.yml', os.environ['OUTSIDE_YML']):\n"
        "    try:\n        PlotStyle.load_from_file(target)\n"
        "    except Exception:\n        pass\n"
    )
    env = child_env(tmp_path, extra={"OUTSIDE_YML": outside})
    proc, manifest, workdir = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    paths = resolved_paths(manifest)
    assert str(outside.resolve()) in paths
    assert str((workdir / "in-cwd.yml").resolve()) not in paths


def test_path_read_bytes_records_starplot_caller_via_frame_walk(tmp_path):
    target = tmp_path / "payload.bin"
    target.write_bytes(b"frame-walk-target")
    helper = tmp_path / "helpermod.py"
    helper.write_text(
        "from pathlib import Path\ndef readit(p):\n    return Path(p).read_bytes()\n"
    )
    body = (
        "import importlib.util, os\n"
        "helper = os.environ['HELPER']\n"
        "target = os.environ['TARGET']\n"
        "for name in ('starplot.fakecaller', 'tools.visual_parity.fakecaller'):\n"
        "    spec = importlib.util.spec_from_file_location(name, helper)\n"
        "    mod = importlib.util.module_from_spec(spec)\n"
        "    spec.loader.exec_module(mod)\n"
        "    assert mod.readit(target) == b'frame-walk-target'\n"
        "spec = importlib.util.spec_from_file_location('plainmod', helper)\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "mod.readit(target)\n"
    )
    env = child_env(tmp_path, extra={"HELPER": helper, "TARGET": target})
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    events = [
        e for e in manifest["events"] if e["normalized"] == str(target.resolve())
    ]
    assert len(events) == 2
    assert {e["caller"] for e in events} == {
        "starplot.fakecaller",
        "tools.visual_parity.fakecaller",
    }


def test_candidate_manifest_records_export_html_asset_reads(tmp_path):
    pytest.importorskip("plotly", reason="interactive export needs plotly")
    locator = tmp_path / "data"
    locator.mkdir()
    (locator / "de440s.bsp").symlink_to(EPHEMERIS)
    body = (
        "from starplot import Miller\n"
        "from starplot.interactive import InteractiveMapPlot\n"
        "p = InteractiveMapPlot(projection=Miller(), ra_min=30, ra_max=60,\n"
        "    dec_min=-10, dec_max=20, resolution=120)\n"
        "p.marker(ra=38, dec=12)\n"
        "p.export_html('x.html', data_mode='inline', library_mode='inline')\n"
        "p.ephemeris.close()\n"
    )
    env = child_env(tmp_path, data_path=locator)
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    paths = resolved_paths(manifest)
    assert any(
        "/src/starplot/interactive/" in p for p in paths
    ), "export_html vendor/asset reads must enter the candidate manifest"
    assert manifest["status"] == "complete", manifest["reasons"]


def test_download_event_recorded_with_url_and_target(tmp_path):
    body = (
        "import starplot.data.utils as utils\n"
        "try:\n"
        "    utils.download('http://127.0.0.1:1/never.bin', 'never.bin')\n"
        "except Exception:\n    pass\n"
    )
    proc, manifest, _ = run_observed(tmp_path, body)
    assert proc.returncode == 0, proc.stderr
    assert manifest["downloads"] == [
        {
            "api": "starplot.data.utils.download",
            "url": "http://127.0.0.1:1/never.bin",
            "target": "never.bin",
        }
    ]


def test_child_exception_writes_incomplete_manifest_and_restores_slots(tmp_path):
    tail = (
        "import builtins as _b, io as _io\n"
        "assert _b.open is _open_before and _io.open is _open_before, 'open not restored'\n"
        "assert _child_exc is not None and 'fixture boom' in str(_child_exc)\n"
        "print('RESTORED')\n"
    )
    proc, manifest, _ = run_observed(
        tmp_path, 'raise RuntimeError("fixture boom")\n', tail=tail
    )
    assert proc.returncode == 0, proc.stderr
    assert "RESTORED" in proc.stdout
    assert manifest["completed"] is False
    assert manifest["status"] == "incomplete"


def test_forwarded_arguments_and_return_identity_unchanged(tmp_path):
    target = tmp_path / "args.parquet"
    locator = tmp_path / "data"
    locator.mkdir()
    (locator / "de440s.bsp").symlink_to(EPHEMERIS)
    body = (
        "import os\nfrom pathlib import Path\n"
        "import pyarrow as pa, pyarrow.parquet as pq\n"
        "p = Path(os.environ['TARGET'])\n"
        "pq.write_table(pa.table({'a': [1, 2, 3]}), p)\n"
        "import ibis\n"
        "con = ibis.duckdb.connect()\n"
        "t = con.read_parquet(str(p), table_name='myname')\n"
        "assert int(con.table('myname').count().execute()) == 3\n"
        "from skyfield.api import Loader\n"
        "k = Loader(os.environ['BSP_DIR'])('de440s.bsp')\n"
        "assert k.segments\n"
    )
    env = child_env(
        tmp_path,
        data_path=locator,
        extra={"TARGET": target, "BSP_DIR": locator},
    )
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    event = next(
        e for e in manifest["events"] if e["api"].endswith("read_parquet")
    )
    assert "myname" in event["options"]
    assert manifest["status"] == "complete", manifest["reasons"]


def test_sentinel_reader_apis_mark_unsupported(tmp_path):
    csv_path = tmp_path / "in.csv"
    csv_path.write_text("a\n1\n")
    pq_path = tmp_path / "in.parquet"
    body = (
        "import os\n"
        "import pyarrow as pa, pyarrow.parquet as pq\n"
        "pq.write_table(pa.table({'a': [1]}), os.environ['PQP'])\n"
        "import ibis\n"
        "con = ibis.duckdb.connect()\n"
        "try:\n    con.read_csv(os.environ['CSVP'])\n"
        "except Exception:\n    pass\n"
        "try:\n    pq.read_table(os.environ['PQP'])\n"
        "except Exception:\n    pass\n"
        "import duckdb\n"
        "try:\n    duckdb.read_parquet(os.environ['PQP'])\n"
        "except Exception:\n    pass\n"
    )
    env = child_env(
        tmp_path, extra={"CSVP": csv_path, "PQP": pq_path}
    )
    proc, manifest, _ = run_observed(tmp_path, body, env=env)
    assert proc.returncode == 0, proc.stderr
    assert manifest["status"] == "blocked"
    apis = {u["api"] for u in manifest["unsupported"]}
    assert "ibis.backends.duckdb.Backend.read_csv" in apis
    assert "pyarrow.parquet.read_table" in apis
    assert "duckdb.read_parquet" in apis


def test_uncovered_routes_listed_machine_readable(tmp_path):
    body = "import starplot\n"
    proc, manifest, _ = run_observed(tmp_path, body)
    assert proc.returncode == 0, proc.stderr
    routes = " ".join(u["route"] for u in manifest["uncovered"])
    for needle in (
        "proj.db",
        "DuckDBPyConnection",
        "raw_sql",
        "cairosvg",
        "os.open",
        "certifi",
        "Image.open on file-like streams",
    ):
        assert needle in routes
    assert manifest["ambient_context"], "ambient context must bind pyproj/proj.db"
    pyproj = next(
        a for a in manifest["ambient_context"] if a["kind"] == "pyproj"
    )
    assert pyproj["version"]
    assert Path(pyproj["proj_db"]["path"]).is_file()
    assert len(pyproj["proj_db"]["sha256"]) == 64


# --- compare_input_records (parent-side pure function, tested in process) ---


def _file(resolved, digest="a" * 64):
    return {
        "spelled": [resolved],
        "resolved": resolved,
        "size": 1,
        "sha256_before": digest,
        "sha256_after": digest,
        "stable": True,
    }


def _manifest(role="source", files=(), **kw):
    base = {
        "schema": "input-provenance-v1",
        "role": role,
        "completed": True,
        "status": "complete",
        "startup_clean": {"clean": True},
        "unsupported": [],
        "files": list(files),
        "package_resources": [],
        "glob_expansions": [],
        "downloads": [],
        "uncovered": [{"route": "r1", "reason": "x"}],
    }
    base.update(kw)
    return base


def test_compare_equal_for_identical_inputs():
    files = [_file("/data/a.parquet"), _file("/data/de440s.bsp", "b" * 64)]
    source = _manifest("source", files)
    candidate = _manifest("candidate", files)
    result = idp.compare_input_records(source, candidate)
    assert result["status"] == "PASS"
    assert result["differences"] == []
    assert result["uncovered"]


def test_compare_allows_declared_candidate_extras_but_fails_on_undeclared():
    shared = _file("/data/a.parquet")
    declared = _file("/repo/src/starplot/interactive/assets/v.js")
    undeclared = _file("/repo/data/sneak.parquet")
    source = _manifest("source", [shared])
    candidate = _manifest("candidate", [shared, declared])
    result = idp.compare_input_records(source, candidate)
    assert result["status"] == "PASS"
    assert result["extras"]["candidate"] == [declared["resolved"]]
    candidate_bad = _manifest("candidate", [shared, declared, undeclared])
    result = idp.compare_input_records(source, candidate_bad)
    assert result["status"] == "FAIL"
    assert undeclared["resolved"] in " ".join(result["differences"])
    source_extra = _manifest("source", [shared, _file("/repo/src/starplot/x")])
    result = idp.compare_input_records(
        source_extra, _manifest("candidate", [shared])
    )
    assert result["status"] == "FAIL"


def test_compare_reports_different_paths_or_bytes_and_uncovered():
    a = _file("/data/a.parquet", "a" * 64)
    b = _file("/data/a.parquet", "b" * 64)
    result = idp.compare_input_records(
        _manifest("source", [a]), _manifest("candidate", [b])
    )
    assert result["status"] == "FAIL"
    assert any("/data/a.parquet" in d for d in result["differences"])
    result = idp.compare_input_records(
        _manifest("source", [a, _file("/data/only-source.bin")]),
        _manifest("candidate", [a]),
    )
    assert result["status"] == "FAIL"
    result = idp.compare_input_records(
        _manifest("source", [a], uncovered=[{"route": "u1", "reason": "s"}]),
        _manifest("candidate", [a], uncovered=[{"route": "u2", "reason": "c"}]),
    )
    assert result["status"] == "PASS"
    assert {u["route"] for u in result["uncovered"]} == {"u1", "u2"}
    incomplete = _manifest("candidate", [a], completed=False, status="incomplete")
    assert (
        idp.compare_input_records(_manifest("source", [a]), incomplete)["status"]
        == "BLOCKED"
    )
    unstable = _manifest(
        "candidate",
        [{**a, "stable": False}],
    )
    assert (
        idp.compare_input_records(_manifest("source", [a]), unstable)["status"]
        == "BLOCKED"
    )
    unsupported = _manifest(
        "candidate", [a], unsupported=[{"api": "x", "reason": "y"}]
    )
    assert (
        idp.compare_input_records(_manifest("source", [a]), unsupported)[
            "status"
        ]
        == "BLOCKED"
    )
