"""Controls for supplemental stage evidence, not measured performance samples."""

import copy
import hashlib
import importlib.util
import json
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "benchmarks/representative_family_workloads.py"


@pytest.fixture
def sampler():
    if not TOOL.is_file():

        class MissingSampler:
            def __getattr__(self, name):
                pytest.fail(f"supplemental sampler missing required interface: {name}")

        return MissingSampler()
    spec = importlib.util.spec_from_file_location("family_sampler", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_exact_five_source_contracts(sampler):
    assert list(sampler.FAMILIES) == ["map", "zenith", "horizon", "optic", "galaxy"]
    assert [v[0] for v in sampler.FAMILIES.values()] == [
        "map_orion",
        "star_chart_detail",
        "horizon_double_cluster",
        "optic_orion_nebula",
        "galaxy",
    ]
    for family in sampler.FAMILIES:
        contract = sampler.source_contract(ROOT, family)
        assert contract["original_delivery"] == {
            "data_mode": "inline",
            "library_mode": "inline",
        }
        assert contract["native_export"]["args"][0].endswith(".png")


def test_missing_numeric_event_is_json_safe_without_weakening_identity(sampler):
    from benchmarks.interactive_scene_pipeline import _source_identity_match

    expected = {"layerId": "source", "sourceRow": 2, "x": 1.0, "y": 2.0,
                "fields": ["name", "magnitude", "object_id"],
                "customdata": ["NGC1498", None, "ngc:1498"]}
    event = {**expected, "customdata": ["NGC1498", float("nan"), "ngc:1498"]}
    sampler.normalize_family_event(expected, event)
    assert event["customdata"] == expected["customdata"]
    assert event["nonfinite_metadata"] == [{"index": 1, "field": "magnitude", "value": "NaN", "source_missing": True}]
    assert _source_identity_match(expected, event) is True
    json.dumps(event, allow_nan=False)
    persisted = json.loads(json.dumps(event, allow_nan=False))
    assert sampler.family_identity_match(expected, persisted) is True
    for key, value in (("value", "Infinity"), ("source_missing", False), ("field", "name"), ("index", 0)):
        tampered = copy.deepcopy(persisted)
        tampered["nonfinite_metadata"][0][key] = value
        assert sampler.family_identity_match(expected, tampered) is False
    for field, value in (("magnitude", float("inf")), ("name", float("nan")), ("object_id", float("nan"))):
        values = expected["customdata"].copy()
        values[expected["fields"].index(field)] = value
        corrupt = {**expected, "customdata": values}
        sampler.normalize_family_event(expected, corrupt)
        assert _source_identity_match(expected, corrupt) is False
        json.dumps(corrupt, allow_nan=False)
    finite = {**expected, "customdata": ["NGC1498", 4.0, "ngc:1498"]}
    corrupt = {**expected, "customdata": ["NGC1498", float("nan"), "ngc:1498"]}
    sampler.normalize_family_event(finite, corrupt)
    assert _source_identity_match(finite, corrupt) is False
    assert corrupt["nonfinite_metadata"][0]["source_missing"] is False
    wrong_row = {**expected, "sourceRow": 3, "customdata": ["NGC1498", float("nan"), "ngc:1498"]}
    sampler.normalize_family_event(expected, wrong_row)
    assert _source_identity_match(expected, wrong_row) is False
    assert wrong_row["nonfinite_metadata"][0]["source_missing"] is False


def test_saved_early_identity_requires_source_and_trusted_prewarm_timeline(sampler):
    target = {"layerId": "source", "sourceRow": 2, "x": 50.0, "y": 50.0,
              "fields": ["magnitude", "object_id"], "customdata": [None, "ngc:1498"]}
    geometry = {"offset": [0, 0], "x": [0, 1], "y": [0, 1], "bounds": [100, 100], "viewport": [100, 100]}
    expected = {**target, "client": [50, 50]}
    event = {**target, "customdata": [float("nan"), "ngc:1498"]}
    sampler.normalize_family_event(expected, event)
    receipt = {"source_verification": {"geometry": geometry, "expected": expected}, "event": event,
               "timing": {"dispatch_at_ms": 12, "handler_started_at_ms": 13, "emitted_at_ms": 14,
                          "warmed_at_ms": 15, "input_trusted": True,
                          "index_built_at_arm": False, "index_built_at_handler": False}}
    assert sampler.family_early_receipt_verified([target], receipt)
    forged = copy.deepcopy(receipt)
    forged["event"]["sourceRow"] = 3
    assert not sampler.family_early_receipt_verified([target], forged)
    forged = copy.deepcopy(receipt)
    forged["timing"]["warmed_at_ms"] = 12
    assert not sampler.family_early_receipt_verified([target], forged)


@pytest.mark.parametrize(
    "replacement", ["resolution=12", "autoscale=False", "_.magnitude < 3"]
)
def test_source_contract_rejects_draw_style_and_resolution_drift(sampler, replacement):
    native = (ROOT / "examples/map_orion.py").read_text()
    interactive = (ROOT / "examples/interactive/map_orion_interactive.py").read_text()
    old = {
        "resolution=12": "resolution=3600",
        "autoscale=False": "autoscale=True",
        "_.magnitude < 3": "_.magnitude < 8",
    }[replacement]
    with pytest.raises(ValueError, match="draw/style"):
        sampler.validate_source_pair(
            native, interactive.replace(old, replacement), "MapPlot"
        )


def test_interception_exact_calls_and_restoration(sampler):
    class Plot:
        def export(self, *args, **kwargs):
            raise AssertionError("native export must be suppressed")

        def export_html(self, *args, **kwargs):
            raise AssertionError("original inline export must be suppressed")

    original = (Plot.export, Plot.export_html)
    contract = {
        "native_export": {"args": ["a.png"], "kwargs": {}},
        "html_export": {"args": ["a.html"], "kwargs": {"data_mode": "inline"}},
    }
    p = Plot()
    with sampler.capture_exports(Plot, contract) as captured:
        p.export("a.png")
        p.export_html("a.html", data_mode="inline")
    assert captured["plot"] is p
    assert captured["native_calls"] == captured["html_calls"] == 1
    assert (Plot.export, Plot.export_html) == original
    with (
        pytest.raises(RuntimeError, match="exactly one"),
        sampler.capture_exports(Plot, contract),
    ):
        p.export("a.png")
    assert (Plot.export, Plot.export_html) == original
    with (
        pytest.raises(ValueError, match="unexpected export"),
        sampler.capture_exports(Plot, contract),
    ):
        p.export("other.png")
    assert (Plot.export, Plot.export_html) == original
    with (
        pytest.raises(RuntimeError, match="multiple plot"),
        sampler.capture_exports(Plot, contract),
    ):
        p.export("a.png")
        Plot().export_html("a.html", data_mode="inline")
    assert (Plot.export, Plot.export_html) == original


def control_samples():
    # Real retained files with synthetic content/timings: validator controls,
    # never real Arrow/browser/performance measurements.
    root = Path(tempfile.mkdtemp(prefix="starplot-family-unit-controls-"))
    input_file = root / "catalog.parquet"
    input_file.write_bytes(b"synthetic catalog control")
    font_file = root / "font.ttf"
    font_file.write_bytes(b"synthetic font control")
    resources = [
        {
            "path": str(input_file),
            "bytes": input_file.stat().st_size,
            "sha256": hashlib.sha256(input_file.read_bytes()).hexdigest(),
        }
    ]
    resources.append(
        {
            "path": str(font_file),
            "bytes": font_file.stat().st_size,
            "sha256": hashlib.sha256(font_file.read_bytes()).hexdigest(),
        }
    )
    resource_hash = hashlib.sha256(
        json.dumps(resources, sort_keys=True).encode()
    ).hexdigest()
    samples = [
        {
            "status": "measured",
            "pid": 100 + i,
            "family": "map",
            "seed": 5,
            "source_fingerprint": "x",
            "environment": {
                "host": "unit-host",
                "platform": "unit-linux",
                "machine": "unit-machine",
                "python_executable": "/unit/python",
                "python_version": "unit-python",
                "starplot_origin": str(ROOT / "src/starplot/__init__.py"),
                "pythonhashseed": "5",
                "data_path": str(root),
                "cache_path": "/unit/cache",
                "config_path": "/unit/config",
                "sys_path": ["process-specific"],
                "cache_policy": "fresh Python process; shared OS disk/cache state not cold",
                "dependencies": {
                    name: "unit-version"
                    for name in (
                        "starplot",
                        "numpy",
                        "pyarrow",
                        "ibis-framework",
                        "shapely",
                        "skyfield",
                        "pydantic",
                    )
                },
            },
            "observer": {
                "dt": "2000-01-01T00:00:00+00:00",
                "lat": 0,
                "lon": 0,
                "elevation": 0,
            },
            "viewport": {
                "reference_width": 100,
                "reference_height": 100,
                "data_bounds": {"x_min": 0, "x_max": 100, "y_min": 0, "y_max": 100},
            },
            "input_files": {"files": resources, "fingerprint": resource_hash},
            "resource_fingerprint_before": resource_hash,
            "resource_fingerprint_after": resource_hash,
            "original_delivery": {"data_mode": "inline", "library_mode": "inline"},
            "measured_delivery": {"data_mode": "external", "library_mode": "directory"},
            "export_counters": {
                "native_suppressed": 1,
                "inline_suppressed": 1,
                "native_rasters": 0,
                "scene_exports": 1,
            },
            "semantic": {
                "scene_hash": "sha256:" + "a" * 64,
                "table_rows": 7,
                "layers": 1,
                "native_nodes": 1,
                "identity_rows": 2,
                "star_identity_rows": 1,
                "star_objects": 1,
                "dso_objects": 1,
                "dso_polygon_vertices": 0,
                "layer_counts": [{"id": "a", "kind": "scatter", "rows": 7}],
            },
            "timings": dict.fromkeys(
                [
                    "imports_seconds",
                    "record_seconds",
                    "compile_seconds",
                    "export_seconds",
                ],
                0.1,
            ),
            "rss": {
                stage: {"raw": 1024, "unit": "KiB", "platform": "linux", "mb": 1.0}
                for stage in ["imports", "record", "compile", "export"]
            },
        }
        for i in range(5)
    ]
    for i, sample in enumerate(samples):
        directory = root / str(i) / "delivery"
        directory.mkdir(parents=True)
        files = []
        categories = dict.fromkeys(
            [
                "arrow",
                "manifest",
                "html",
                "loader",
                "adapter",
                "css",
                "fonts",
                "vendor",
                "other",
            ],
            0,
        )
        for name, category in [
            ("scene.html", "html"),
            ("manifest.json", "manifest"),
            ("layer-control.arrow", "arrow"),
            ("font.ttf", "fonts"),
            ("starplot-scene-loader.js", "loader"),
            ("plotly-scene-adapter.js", "adapter"),
            ("plotly-starplot-3.3.1.min.js", "vendor"),
        ]:
            data = b"synthetic delivery control"
            (directory / name).write_bytes(data)
            categories[category] += len(data)
            files.append(
                {
                    "path": name,
                    "bytes": len(data),
                    "category": category,
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        sample["retained_delivery_root"] = str(directory)
        sample["delivery_bytes"] = {
            "total": sum(categories.values()),
            "categories": categories,
            "files": sorted(files, key=lambda record: record["path"]),
        }
    return samples


def test_stage_minimum_and_pending_whole_acceptance(sampler):
    result = sampler.aggregate_samples(control_samples(), "x")
    assert result["stage_status"] == "COMPLETE"
    assert (
        result["overall"]
        == result["browser"]
        == result["interaction"]
        == "NOT_MEASURED"
    )
    assert result["timings"]["record_seconds"] == {"median": 0.1, "p95": 0.1}
    with pytest.raises(ValueError, match="five"):
        sampler.aggregate_samples(control_samples()[:1], "x")


def test_resource_inventory_excludes_generated_delivery_fonts(
    sampler, tmp_path, monkeypatch
):
    monkeypatch.setenv("STARPLOT_DATA_PATH", str(tmp_path))
    (tmp_path / "catalog.parquet").write_bytes(b"catalog")
    before = sampler.resource_files()
    generated = tmp_path / ".artifacts" / "delivery" / "fonts"
    generated.mkdir(parents=True)
    (generated / "font.ttf").write_bytes(b"copied")
    assert sampler.resource_files() == before


def test_real_family_browser_receipt_on_small_source(sampler, tmp_path):
    from types import SimpleNamespace

    import numpy as np

    pytest.importorskip("playwright.sync_api")
    from benchmarks.representative_family_oracle import (
        bind_family_oracle,
        capture_example_source,
    )
    from starplot.interactive.canvas import RecordingCanvas
    from starplot.interactive.web_export import export_scene_html
    from starplot.styles import MarkerStyle
    from tests.test_interactive.test_canvas_bridge import canvas

    target = canvas(RecordingCanvas)
    target.markers(
        np.array([30.0, 55.0]),
        np.array([0.0, 10.0]),
        MarkerStyle(fill="red", stroke=None),
        sizes=[8, 9],
        metadata=[
            {"object_id": "hip:123", "ra": 30.0, "magnitude": None},
            {"object_id": "hip:234", "ra": 55.0, "magnitude": None},
        ],
    )
    scene = target.compile_scene()
    source = capture_example_source(SimpleNamespace(canvas=target))
    bound = bind_family_oracle(scene, source)
    targets = sampler.family_targets(scene, source, bound)
    assert targets and all(t["sourceRow"] in (0, 1) for t in targets)
    delivery = tmp_path / "delivery"
    delivery.mkdir()
    export_scene_html(
        scene, delivery / "scene.html", data_mode="external", library_mode="directory"
    )
    receipt = sampler.measure_family_browser(
        delivery, {"width": 300, "height": 300}, targets, timeout_ms=10_000
    )
    assert receipt["status"] == "measured", receipt
    assert len(receipt["identity_receipts"]) == 4
    assert all(probe["verified"] for probe in receipt["identity_receipts"])
    # Nullable float metadata has source-level None but Arrow/JS represents
    # it as NaN. Preserve that observation rather than losing the receipt.
    assert all(probe["event"]["nonfinite_metadata"][0]["source_missing"]
               for probe in receipt["identity_receipts"])
    sampler.write_json(tmp_path / "browser-receipt.json", receipt)
    assert receipt["offline_rendered"]
    assert receipt["network"]["cold"]["transfer_bytes"] > 0
    assert receipt["network"]["offline"]["external_requests"] == []
    sampler.write_json(tmp_path / "browser-source-targets.json", {"targets": targets})
    receipt["source_sha256"] = sampler.digest(tmp_path / "browser-source-targets.json")
    samples = [{"browser": receipt, "retained_delivery_root": str(delivery)}] * 5
    assert sampler.aggregate_browser_samples(samples)["status"] == "measured"
    invalid = copy.deepcopy(samples)
    invalid[0]["browser"]["identity_receipts"][0]["verified"] = False
    assert sampler.aggregate_browser_samples(invalid)["status"] == "failed"
    invalid = copy.deepcopy(samples)
    invalid[0]["browser"]["identity_receipts"][0]["event"]["nonfinite_metadata"][0]["value"] = "Infinity"
    assert sampler.aggregate_browser_samples(invalid)["status"] == "failed"


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "failed"),
        ("pid", 101),
        ("semantic", {"table_rows": 8}),
        ("source_fingerprint", "different"),
        ("seed", 9),
        ("family", "optic"),
    ],
)
def test_failed_duplicate_or_drift_samples_rejected(sampler, field, value):
    samples = control_samples()
    samples[0][field] = value
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, True])
def test_nonfinite_timings_and_rss_rejected(sampler, bad):
    samples = control_samples()
    samples[0]["timings"]["compile_seconds"] = bad
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")
    samples = control_samples()
    samples[0]["rss"]["compile"]["mb"] = bad
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


def test_cumulative_rss_units(sampler):
    assert sampler.rss_mb(1048576, "darwin") == 1
    assert sampler.rss_mb(1024, "linux") == 1
    assert sampler.rss_mb(1024, "win32") == 1


def test_filesystem_bytes_not_debug_or_dedup_fiction(sampler, tmp_path):
    delivery = tmp_path / "delivery"
    delivery.mkdir()
    for name, data in {
        "scene.html": b"123",
        "layer-a.arrow": b"12345",
        "manifest.json": b"12",
        "vendor.js": b"1234",
        "plotly-starplot-3.3.1.min.js": b"1234",
        "apache-arrow-21.1.0.min.js": b"1234",
        "font.woff2": b"12",
        "palettes.json": b"1",
    }.items():
        (delivery / name).write_bytes(data)
    (tmp_path / "debug.json").write_bytes(b"do not count")
    result = sampler.delivery_bytes(delivery)
    assert result["total"] == 25 == sum(f["bytes"] for f in result["files"])
    assert result["categories"]["arrow"] == 5
    assert result["categories"]["fonts"] == 2
    assert result["categories"]["vendor"] == 12
    (delivery / "link").symlink_to(tmp_path / "debug.json")
    with pytest.raises(ValueError, match="symlink"):
        sampler.delivery_bytes(delivery)


def test_packed_arrow_bytes_are_not_hidden_in_other(sampler, tmp_path):
    (tmp_path / ("layers-" + "a" * 64 + ".bin")).write_bytes(b"packed")
    (tmp_path / "layer-large.arrow").write_bytes(b"loose")
    (tmp_path / "unrelated.bin").write_bytes(b"other")
    evidence = sampler.delivery_bytes(tmp_path)
    assert evidence["total"] == 16
    assert evidence["categories"]["arrow"] == 11
    assert evidence["categories"]["other"] == 5


def test_source_guard_detects_file_change(sampler, tmp_path):
    p = tmp_path / "source.py"
    p.write_text("a")
    before = sampler.fingerprint_files(tmp_path, [p])
    p.write_text("b")
    with pytest.raises(ValueError, match="source drift"):
        sampler.guard_source(before, sampler.fingerprint_files(tmp_path, [p]))


def test_fresh_workers_and_retained_failures(sampler, tmp_path):
    script = tmp_path / "control.py"
    script.write_text(
        "import os,sys,json\nprint(json.dumps({'pid':os.getpid()}))\n"
        "print('retained diagnostic',file=sys.stderr)\nraise SystemExit(3)\n"
    )
    outputs = []
    for i in range(2):
        target = tmp_path / str(i)
        target.mkdir()
        result = sampler.run_process(
            [sampler.sys.executable, str(script)], target, ROOT
        )
        assert result["returncode"] == 3
        assert "retained diagnostic" in (target / "stderr.txt").read_text()
        outputs.append(json.loads((target / "stdout.txt").read_text())["pid"])
    assert len(set(outputs)) == 2


def test_existing_output_root_refused(sampler, tmp_path):
    with pytest.raises(FileExistsError):
        sampler.create_output(tmp_path)


def test_real_public_svg_finalization_legend_and_pending_scalar_picks(
    sampler, tmp_path
):
    result = sampler.svg_finalization_control(tmp_path)
    assert result["pending_before_compile"] > 0
    assert result["legend_handles"] > 0 and result["legend_nodes"] > 0
    assert result["before"] == result["after"]
    assert result["before"]["identity_rows"] > 0
    assert (tmp_path / "control.svg").stat().st_size > 0


def test_missing_stage_rejected(sampler):
    samples = copy.deepcopy(control_samples())
    del samples[0]["rss"]["export"]
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


def test_identity_counts_use_business_type_not_catalog_id_prefix(sampler):
    from types import SimpleNamespace

    from starplot.interactive import ColumnarData, InteractionPolicy, SceneKind

    def layer(kind, types, ids):
        return SimpleNamespace(
            id="control-" + kind.value,
            kind=kind,
            interaction=InteractionPolicy.HOVER,
            data=ColumnarData.from_mapping({"type": types, "object_id": ids}),
        )

    scene = SimpleNamespace(
        native_display={"nodes": []},
        layers=[
            layer(
                SceneKind.SCATTER, ["star", "star", "dso"], ["hip:1", "star:2", "ngc:3"]
            ),
            layer(SceneKind.POLYGON, ["dso", "dso", "dso"], ["m:42"] * 3),
        ],
    )
    result = sampler.semantic_counts(scene, "sha256:" + "a" * 64)
    assert result["star_identity_rows"] == result["star_objects"] == 2
    assert result["dso_objects"] == 2
    assert result["dso_polygon_vertices"] == 3


@pytest.mark.parametrize("key", ["semantic", "pid", "rss", "timings", "seed", "family"])
def test_missing_raw_evidence_rejected(sampler, key):
    samples = control_samples()
    for sample in samples:
        del sample[key]
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


def test_missing_semantic_counts_and_invalid_rss_units_rejected(sampler):
    samples = control_samples()
    for sample in samples:
        del sample["semantic"]["star_identity_rows"]
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")
    samples = control_samples()
    samples[0]["rss"]["record"]["unit"] = "bytes"
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


def test_aggregate_works_source_first_without_repository_on_sys_path(sampler, tmp_path):
    import os
    import subprocess
    import sys

    script = (
        "import importlib.util,json\n"
        f"spec=importlib.util.spec_from_file_location('sampler',{str(TOOL)!r})\n"
        "m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)\n"
        f"samples=json.loads({json.dumps(control_samples())!r})\n"
        "assert m.aggregate_samples(samples,'x')['stage_status']=='COMPLETE'\n"
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_compile_failure_retains_completed_raw_stages(sampler, tmp_path, monkeypatch):
    import starplot.interactive

    class BrokenPlot:
        def export(self, *args, **kwargs):
            raise AssertionError("must be suppressed")

        def export_html(self, *args, **kwargs):
            raise AssertionError("must be suppressed")

        def compile_scene(self):
            raise ValueError("compile control failure")

    def script(*args, **kwargs):
        plot = BrokenPlot()
        plot.export("map_orion.png")
        plot.export_html("map_orion.html", data_mode="inline", library_mode="inline")
        return {"p": plot}

    monkeypatch.setattr(starplot.interactive, "InteractiveMapPlot", BrokenPlot)
    monkeypatch.setattr(sampler.runpy, "run_path", script)
    with pytest.raises(ValueError, match="compile control failure"):
        sampler.worker("map", 5, tmp_path)
    stages = json.loads((tmp_path / "stages.json").read_text())
    assert set(stages["rss"]) == {"imports", "record"}
    assert set(stages["timings"]) == {"imports_seconds", "record_seconds"}


@pytest.mark.parametrize("bad", [-1, True, float("nan"), 99])
def test_malformed_identity_count_evidence_rejected(sampler, bad):
    samples = control_samples()
    for sample in samples:
        sample["semantic"]["star_identity_rows"] = bad
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


@pytest.mark.parametrize("defect", ["missing_platform", "boolean_seed"])
def test_required_raw_platform_and_seed_types(sampler, defect):
    samples = control_samples()
    for sample in samples:
        if defect == "missing_platform":
            del sample["rss"]["imports"]["platform"]
        else:
            sample["seed"] = True
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


@pytest.mark.parametrize(
    "dimension",
    [
        "environment",
        "host",
        "dependencies",
        "numpy",
        "input_files",
        "resource_fingerprint_before",
        "resource_fingerprint_after",
        "observer",
        "dt",
        "viewport",
        "reference_width",
    ],
)
def test_i1_missing_comparable_inputs_fail_closed(sampler, dimension):
    samples = control_samples()
    record = samples[-1]
    container = record
    if dimension in ("host", "dependencies"):
        container = record["environment"]
    elif dimension == "numpy":
        container = record["environment"]["dependencies"]
    elif dimension == "dt":
        container = record["observer"]
    elif dimension == "reference_width":
        container = record["viewport"]
    del container[dimension]
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


@pytest.mark.parametrize(
    "dimension", ["host", "numpy", "resource_hash", "font_hash", "observer", "viewport"]
)
def test_i1_changed_comparable_inputs_fail_closed(sampler, dimension):
    samples = control_samples()
    record = samples[-1]
    if dimension == "host":
        record["environment"]["host"] = "DIFFERENT_HOST"
    elif dimension == "numpy":
        record["environment"]["dependencies"]["numpy"] = "DIFFERENT_VERSION"
    elif dimension in ("resource_hash", "font_hash"):
        record["input_files"] = copy.deepcopy(record["input_files"])
        record["input_files"]["files"][0 if dimension == "resource_hash" else 1][
            "sha256"
        ] = "0" * 64
        resource_hash = hashlib.sha256(
            json.dumps(record["input_files"]["files"], sort_keys=True).encode()
        ).hexdigest()
        record["input_files"]["fingerprint"] = resource_hash
        record["resource_fingerprint_before"] = record["resource_fingerprint_after"] = (
            resource_hash
        )
    elif dimension == "observer":
        record["observer"]["lat"] = 1
    else:
        record["viewport"]["reference_width"] = 101
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


def test_i1_comparison_excludes_process_specific_sys_path(sampler):
    samples = control_samples()
    samples[-1]["environment"]["sys_path"] = ["different process bootstrap"]
    assert sampler.aggregate_samples(samples, "x")["stage_status"] == "COMPLETE"


def test_i1_ignored_resource_hash_drift_is_separate_from_source(
    sampler, tmp_path, monkeypatch
):
    monkeypatch.setattr(sampler, "ROOT", tmp_path)
    monkeypatch.setenv("STARPLOT_DATA_PATH", str(tmp_path / "ignored-data"))
    path = tmp_path / "ignored-data/catalog.parquet"
    path.parent.mkdir()
    path.write_bytes(b"original input")
    before = sampler.resource_files()
    path.write_bytes(b"modified input")
    after = sampler.resource_files()
    with pytest.raises(ValueError, match="resource drift"):
        sampler.guard_resources(before, after)


@pytest.mark.parametrize(
    "field",
    [
        "delivery_bytes",
        "original_delivery",
        "measured_delivery",
        "export_counters",
        "retained_delivery_root",
    ],
)
def test_i2_missing_delivery_evidence_fail_closed(sampler, field):
    samples = control_samples()
    del samples[-1][field]
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


@pytest.mark.parametrize(
    "defect",
    [
        "inline_measurement",
        "missing_counter",
        "native_raster",
        "two_scene_exports",
        "boolean_counter",
        "missing_category",
        "negative_bytes",
        "float_bytes",
        "boolean_bytes",
        "wrong_total",
        "wrong_category_sum",
        "duplicate_path",
        "absolute_path",
        "parent_path",
        "invalid_hash",
        "wrong_file_hash",
        "missing_file",
        "changed_file",
        "extra_file",
    ],
)
def test_i2_malformed_or_disk_mismatched_delivery_fail_closed(sampler, defect):
    samples = control_samples()
    sample = samples[-1]
    delivery = sample["delivery_bytes"]
    file = delivery["files"][0]
    if defect == "inline_measurement":
        sample["measured_delivery"]["data_mode"] = "inline"
    elif defect == "missing_counter":
        del sample["export_counters"]["scene_exports"]
    elif defect == "native_raster":
        sample["export_counters"]["native_rasters"] = 1
    elif defect == "two_scene_exports":
        sample["export_counters"]["scene_exports"] = 2
    elif defect == "boolean_counter":
        sample["export_counters"]["scene_exports"] = True
    elif defect == "missing_category":
        del delivery["categories"]["fonts"]
    elif defect in ("negative_bytes", "float_bytes", "boolean_bytes"):
        file["bytes"] = {
            "negative_bytes": -1,
            "float_bytes": 25.0,
            "boolean_bytes": True,
        }[defect]
    elif defect == "wrong_total":
        delivery["total"] += 1
    elif defect == "wrong_category_sum":
        delivery["categories"]["fonts"] += 1
    elif defect == "duplicate_path":
        delivery["files"].append(dict(file))
    elif defect in ("absolute_path", "parent_path"):
        file["path"] = (
            "/outside.arrow" if defect == "absolute_path" else "../outside.arrow"
        )
    elif defect in ("invalid_hash", "wrong_file_hash"):
        file["sha256"] = "invalid" if defect == "invalid_hash" else "0" * 64
    else:
        path = Path(sample["retained_delivery_root"]) / file["path"]
        if defect == "missing_file":
            path.unlink()
        elif defect == "changed_file":
            path.write_bytes(b"changed delivered bytes")
        else:
            (path.parent / "unexpected.txt").write_bytes(b"unrecorded delivered file")
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


def test_i1_worker_checks_ignored_inputs_before_and_after_export(
    sampler, tmp_path, monkeypatch
):
    import starplot.interactive
    from starplot import Miller

    catalog = tmp_path / "input/catalog.parquet"
    catalog.parent.mkdir()
    catalog.write_bytes(b"before")
    monkeypatch.setenv("STARPLOT_DATA_PATH", str(catalog.parent))

    def script(*args, **kwargs):
        plot = starplot.interactive.InteractiveMapPlot(
            projection=Miller(),
            ra_min=30,
            ra_max=60,
            dec_min=0,
            dec_max=10,
            resolution=100,
        )
        plot.export("map_orion.png")
        plot.export_html("map_orion.html", data_mode="inline", library_mode="inline")
        return {"p": plot}

    public_export = starplot.interactive.export_scene_html

    def export(*args, **kwargs):
        exported = public_export(*args, **kwargs)
        catalog.write_bytes(b"after")
        return exported

    monkeypatch.setattr(starplot.interactive, "export_scene_html", export)
    monkeypatch.setattr(sampler.runpy, "run_path", script)
    with pytest.raises(ValueError, match="resource drift"):
        sampler.worker("map", 5, tmp_path)
    before = json.loads((tmp_path / "resources-before.json").read_text())
    after = json.loads((tmp_path / "resources-after.json").read_text())
    assert before["fingerprint"] != after["fingerprint"]


def test_i1_batch_resource_guard_separate_from_tracked_source_guard(
    sampler, tmp_path, monkeypatch
):
    catalog = tmp_path / "input/catalog.parquet"
    catalog.parent.mkdir()
    catalog.write_bytes(b"before")
    monkeypatch.setenv("STARPLOT_DATA_PATH", str(catalog.parent))
    monkeypatch.setattr(sampler, "source_provenance", lambda: {"fingerprint": "x"})

    def process(command, directory, root):
        catalog.write_bytes(b"after")
        return {"returncode": 1}

    monkeypatch.setattr(sampler, "run_process", process)
    output = tmp_path / "new-output"
    assert (
        sampler.main(
            [
                "--families",
                "map",
                "--repeats",
                "1",
                "--development",
                "--output",
                str(output),
            ]
        )
        == 1
    )
    result = json.loads((output / "summary.json").read_text())
    assert "resource drift" in result["error"]
    assert (output / "resources-before.json").is_file()
    assert (output / "resources-after.json").is_file()


@pytest.mark.parametrize(
    "category", ["arrow", "manifest", "html", "loader", "adapter", "fonts", "vendor"]
)
def test_i2_missing_core_delivery_category_cannot_hide_in_consistent_totals(
    sampler, category
):
    samples = control_samples()
    sample = samples[-1]
    evidence = sample["delivery_bytes"]
    removed = [record for record in evidence["files"] if record["category"] == category]
    for record in removed:
        (Path(sample["retained_delivery_root"]) / record["path"]).unlink()
    evidence["files"] = [
        record for record in evidence["files"] if record not in removed
    ]
    evidence["total"] -= evidence["categories"][category]
    evidence["categories"][category] = 0
    with pytest.raises(ValueError):
        sampler.aggregate_samples(samples, "x")


def test_i2_retained_directory_must_match_known_worker_directory(sampler, tmp_path):
    sample = control_samples()[0]
    with pytest.raises(ValueError, match="worker directory"):
        sampler.validate_delivery(sample, tmp_path / "different/delivery")
