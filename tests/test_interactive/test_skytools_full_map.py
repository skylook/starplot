"""Source-driven full map contracts; tiny fixtures are not full-data acceptance."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).parents[2]
CONFIG = {
    "colors": {
        "background": "#000000",
        "figure_background": "#000000",
        "star": "white",
        "bright_star_label": "#FFA500",
        "constellation_line": "#4169E1",
        "ecliptic_constellation": "#F5DEB3",
        "constellation_boundary": "#666666",
        "constellation_label": "#A9A9A9",
        "grid": "#333333",
        "grid_label": "#666666",
        "grid_line": "#666666",
        "axis_label": "#808080",
        "axis_tick": "#808080",
    },
    "styles": {
        "grid": {"linestyle": "-", "linewidth": 0.4},
        "constellation_line": {"linestyle": "-", "linewidth": 0.8},
        "constellation_boundary": {"linestyle": "--", "linewidth": 0.6},
    },
    "alpha": {
        "star": 0.8,
        "constellation_line": 0.8,
        "constellation_boundary": 0.8,
        "grid": 0.5,
    },
    "star": {
        "max_size": 30,
        "min_size": 2,
        "bright_magnitude": 1.5,
        "label_size": 6,
        "magnitude_scale": 3.0,
    },
    "constellation": {"label_size": 8, "label_offset": 2},
    "grid": {"ra_spacing": 30, "dec_spacing": 30},
    "font": {"family": "serif", "size": 10},
}
FRAME = ROOT / "benchmarks/fixtures/skytools-full-map-20261014.frame.json"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"benchmarks/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def adapter():
    return load("skytools_full_map")


@pytest.fixture
def inputs():
    source = load("skytools_full_map_source")
    frame = json.loads(FRAME.read_text())
    # Keep the entire independent metrics fixture byte/value bound. Only this
    # source fixture's astronomy is synthetic: 26 stars,4 lines,114 labels.
    bright = [
        m
        for m in frame["text_metrics"]
        if m["role"] == "annotation" and m["key"]["font"]["size_pt"] == 6
    ]
    fingerprints = {
        k: {
            "sha256": sha
            or next(
                v["sha256"]
                for p, v in frame["provenance"]["fingerprints"].items()
                if p.endswith(k)
            ),
            "bytes": next(
                v["bytes"]
                for p, v in frame["provenance"]["fingerprints"].items()
                if p.endswith(k)
            ),
        }
        for k, sha in {**source.SOURCE_FILES, **source.INPUT_HASHES}.items()
    }
    stars = source.source_records(
        [
            dict(id=0, hip=None, hd=None, proper="Sol", ra=0.0, dec=0.0, mag=-26.7),
            dict(id=17, hip=None, hd=None, proper="", ra=360.0, dec=90.0, mag=6.0),
            dict(
                id=9,
                hip=7.0,
                hd=12.0,
                proper=bright[1]["key"]["text"],
                ra=180.0,
                dec=-90.0,
                mag=1.5,
            ),
            *[
                dict(
                    id=100 + i,
                    hip=None,
                    hd=None,
                    proper=m["key"]["text"],
                    ra=120.0,
                    dec=30.0,
                    mag=1.5,
                )
                for i, m in enumerate(bright[2:])
            ],
        ]
    )
    sink = source.CallSink()
    sink.category = "grid"
    sink.axvline(0, color="#666666", linestyle="-", linewidth=0.4, alpha=0.5)
    sink.axhline(0, color="#666666", linestyle="-", linewidth=0.4, alpha=0.5)
    sink.category = "stars"
    for row, size in zip(stars, [30, 2] + [15] * (len(stars) - 2), strict=True):
        sink.identity = row["object_id"]
        sink.scatter(row["ra"], row["dec"], s=size, color="white", alpha=0.8)
        if row["proper"]:
            sink.annotate(
                row["proper"],
                (row["ra"], row["dec"]),
                xytext=(3, 3),
                textcoords="offset points",
                fontsize=6,
                color="#FFA500",
                alpha=0.8,
            )
    sink.identity = None
    sink.category = "boundaries"
    sink.plot(
        [350, 360], [10, 11], color="#666666", linestyle="--", linewidth=0.6, alpha=0.8
    )
    sink.category = "constellation_lines"
    sink.plot(
        [10, 20], [30, 40], color="#4169E1", linestyle="-", linewidth=0.8, alpha=0.8
    )
    sink.category = "constellation_names"
    for metric in frame["text_metrics"]:
        if metric["role"] == "annotation" and metric["key"]["font"]["size_pt"] == 8:
            sink.annotate(
                metric["key"]["text"],
                (120.0, 30.0),
                xytext=(0, 2),
                textcoords="offset points",
                fontsize=8,
                color=metric["color"],
                alpha=metric["alpha"],
                ha="center",
                va="bottom",
            )
    snapshot = dict(
        schema=1,
        source_fingerprints=dict(
            before=fingerprints, after=copy.deepcopy(fingerprints)
        ),
        inputs=dict(
            when=source.WHEN,
            config=copy.deepcopy(CONFIG),
            magnitude_limit=6.0,
            files={k: fingerprints[k] for k in source.INPUT_HASHES},
        ),
        stars=stars,
        scatter=sink.scatter_calls,
        lines=sink.lines,
        annotations=sink.annotations,
        workflow=dict(
            operations=sink.operations, title="Star Map (2026-10-14 12:00 UTC)"
        ),
        import_audit=dict(forbidden_modules=[]),
    )
    return snapshot, frame


def test_original_template_bytes_retained():
    assert (
        hashlib.sha256(FRAME.read_bytes()).hexdigest()
        == "52357942ad5e5f31d0e6137e469c74bade37fc3ffe2ada8defcbeadf1e80c70a"
    )
    assert (
        hashlib.sha256(FRAME.read_bytes()[:-1]).hexdigest()
        == "e7533113305fca28d4a6cd3cb3b7dbc5ec7e2c64dd5ccbb4ea7ba49cacd5dcc2"
    )
    assert json.loads(FRAME.read_bytes()) == json.loads(FRAME.read_bytes()[:-1])


def test_affine_order_styles_attachments_and_no_mutation(adapter, inputs):
    from starplot.interactive import native_walker
    from starplot.interactive.scene import final_scene_coordinates

    snapshot, frame = inputs
    before = copy.deepcopy(inputs)
    composition = adapter.build_full_map_composition(snapshot, frame)
    assert composition.native_paint_surface == "unified-leaf"
    children = composition.svg.children
    assert [x.id for x in children][1:] == [
        "figure-background",
        "axes-background",
        "stars",
        "fixed-axes",
        "source-lines",
        "spines",
        "annotations",
        "title",
    ]
    batch = children[3].children[0]
    np.testing.assert_allclose(batch.x[:3], [49.125, 718.725, 383.925])
    np.testing.assert_allclose(batch.y[:3], [244.078125, 22.318125, 465.838125])
    np.testing.assert_allclose(batch.sizes[:3], np.sqrt([30, 2, 15]))
    assert batch.dense and not batch.pick_only
    assert batch.opacity_values.tolist() == [1] * len(snapshot["stars"])
    assert batch.attrs["fill-opacity"] == batch.attrs["stroke-opacity"] == 0.8
    assert batch.attrs["stroke-width"] == 1
    assert batch.metadata == tuple(snapshot["stars"])
    line = children[5].children[2]
    assert (line.x1, line.x2) == pytest.approx((700.125, 718.725))
    assert line.attrs["stroke-dasharray"] == "2.22,0.96"
    assert line.attrs["stroke-linecap"] == "butt"
    assert line.attrs["stroke-linejoin"] == "round"
    assert "stroke-dashoffset" not in line.attrs
    assert all("stroke-dashoffset" not in child.attrs for child in children)
    assert children[5].children[0].attrs["stroke-linecap"] == "square"
    text = children[7].children[0]
    assert text.data_anchor == pytest.approx((49.125, 244.078125))
    assert (text.x, text.y) == pytest.approx((52.125, 241.078125))
    assert len(children[4].children) == 36  # 17 ticks +19 fixed axis texts
    scene = native_walker.compile_composition(composition)
    layer = next(x for x in scene.layers if x.group_id == "source-stars")
    _x, y = final_scene_coordinates(layer)
    np.testing.assert_allclose(y, composition.height - batch.y)
    assert layer.data["object_id"].tolist() == [
        r["object_id"] for r in snapshot["stars"]
    ]
    assert inputs == before


@pytest.mark.parametrize(
    "mutation",
    [
        "date",
        "fingerprint",
        "after",
        "id0",
        "row-order",
        "scatter-order",
        "coords",
        "line-order",
        "text",
        "font",
        "frame",
        "nan",
        "missing-text",
        "duplicate-text",
    ],
)
def test_rejects_drift(adapter, inputs, mutation):
    s, f = inputs
    if mutation == "date":
        s["inputs"]["when"] = "2026-10-15T12:00:00+00:00"
    elif mutation == "fingerprint":
        next(iter(s["source_fingerprints"]["before"].values()))["sha256"] = "bad"
    elif mutation == "after":
        s["source_fingerprints"]["after"] = {}
    elif mutation == "id0":
        s["stars"].pop(0)
    elif mutation == "row-order":
        s["stars"].reverse()
    elif mutation == "scatter-order":
        s["scatter"].reverse()
    elif mutation == "coords":
        s["scatter"][0]["x"] = 2
    elif mutation == "line-order":
        s["lines"].reverse()
    elif mutation == "text":
        s["annotations"][0]["text"] = "changed"
    elif mutation == "font":
        f["text_metrics"][0]["font_sha256"] = "bad"
    elif mutation == "frame":
        f["frame"]["source_xlim"].reverse()
    elif mutation == "nan":
        s["lines"][2]["x"][0] = float("nan")
    elif mutation == "missing-text":
        f["text_metrics"].pop()
    else:
        f["text_metrics"].append(copy.deepcopy(f["text_metrics"][0]))
    with pytest.raises((ValueError, TypeError)):
        adapter.build_full_map_composition(s, f)


def test_export_calls_normal_compiler_and_exporter_without_mutation(
    adapter, inputs, monkeypatch, tmp_path
):
    from types import SimpleNamespace

    from starplot.interactive import native_walker, web_export

    expected = copy.deepcopy(inputs)
    compile_real = native_walker.compile_composition
    calls = []

    def compile_spy(composition):
        calls.append("compile")
        return compile_real(composition)

    def export_spy(scene, output, **kwargs):
        assert scene.native_display["version"] == 3
        assert kwargs == dict(
            data_mode="external",
            library_mode="directory",
            data_url=None,
            pack_small_layers=False,
        )
        calls.append("ordinary-export")
        return SimpleNamespace(
            html_path=output,
            scene_hash="test",
            manifest_bytes=b"{}",
            layer_bytes={"stars": b"data"},
        )

    monkeypatch.setattr(native_walker, "compile_composition", compile_spy)
    monkeypatch.setattr(web_export, "export_scene_html", export_spy)
    result = adapter.export_full_map(
        *inputs, tmp_path / "map.html", data_mode="external", library_mode="directory"
    )
    assert calls == ["compile", "ordinary-export"]
    assert result["browser_acceptance"] == "NOT_MEASURED"
    assert result["transport_raw_bytes"] == {"manifest": 2, "arrow": 4}
    assert result["timings"]["rendering_import_seconds"] >= 0
    assert set(result["stage_peak_rss_bytes"]) == {
        "rendering_import",
        "typed_build",
        "compile",
        "normal_export",
    }
    assert result["source_ids"] == [r["object_id"] for r in inputs[0]["stars"]]
    assert inputs == expected


@pytest.mark.parametrize(
    "mode,libraries,url",
    [
        ("inline", "directory", None),
        ("remote", "inline", None),
        ("external", "directory", "https://example.org/a"),
    ],
)
def test_modes_reject_without_output(adapter, inputs, tmp_path, mode, libraries, url):
    output = tmp_path / "map.html"
    with pytest.raises(ValueError):
        adapter.export_full_map(
            *inputs, output, data_mode=mode, library_mode=libraries, data_url=url
        )
    assert not output.exists()


def test_nonzero_dash_offset_rejected(adapter, inputs):
    s, f = inputs
    f["svg_path_style_classes"] = [
        x.replace("stroke-dashoffset: 0;", "stroke-dashoffset: 1;")
        for x in f["svg_path_style_classes"]
    ]
    with pytest.raises(ValueError):
        adapter.build_full_map_composition(s, f)


@pytest.mark.parametrize(
    "field", ["baseline", "background", "scatter", "spine", "tick"]
)
def test_entire_independent_frame_content_is_bound(adapter, inputs, field):
    snapshot, frame = inputs
    if field == "baseline":
        frame["text_metrics"][19]["baseline_correction_from_public_text_anchor_svg_pt"][
            0
        ] += 1
    elif field == "background":
        frame["defaults"]["backgrounds"]["figure"] = [1.0, 1.0, 1.0, 1.0]
    elif field == "scatter":
        frame["defaults"]["scatter_defaults"]["edgecolors"] = [[1.0, 1.0, 1.0, 0.4]]
    elif field == "spine":
        frame["spines_svg_pt"]["left"]["vertices"][0][0] += 1
    else:
        frame["drawn_ticks"]["x"][0]["segment_svg_pt"][0][0] += 1
    with pytest.raises(ValueError, match="frame template"):
        adapter.build_full_map_composition(snapshot, frame)


def test_genuine_tree_passes_ordinary_native_html_preflight(adapter, inputs):
    from starplot.interactive.native_html import preflight_native_html
    from starplot.interactive.native_walker import compile_composition

    scene = compile_composition(adapter.build_full_map_composition(*inputs))
    preflight_native_html(scene)


def test_all_source_business_metadata_survives_arrow_transport(adapter, inputs):
    from starplot.interactive.arrow_transport import layer_to_table
    from starplot.interactive.native_walker import compile_composition

    scene = compile_composition(adapter.build_full_map_composition(*inputs))
    layer = next(layer for layer in scene.layers if layer.group_id == "source-stars")
    rows = layer_to_table(layer).to_pylist()
    for original, transported in zip(inputs[0]["stars"], rows, strict=True):
        for key, value in original.items():
            assert key in transported, (
                f"normal Arrow transport dropped source business field {key}"
            )
            assert transported[key] == value


def test_exact_schema_is_opted_only_into_original_star_batch(adapter, inputs):
    import pyarrow as pa

    from starplot.interactive.arrow_transport import layer_to_table
    from starplot.interactive.native_walker import compile_composition

    composition = adapter.build_full_map_composition(*inputs)
    scene = compile_composition(composition)
    opted = [layer for layer in scene.layers if layer.metadata_schema is not None]
    assert [layer.group_id for layer in opted] == ["source-stars"]
    layer = opted[0]
    expected = [
        {"name": "id", "kind": "safe-integer", "nullable": False},
        {"name": "hip", "kind": "number", "nullable": True},
        {"name": "hd", "kind": "number", "nullable": True},
        {"name": "proper", "kind": "string", "nullable": True},
        {"name": "ra", "kind": "number", "nullable": True},
        {"name": "dec", "kind": "number", "nullable": True},
        {"name": "mag", "kind": "number", "nullable": True},
        {"name": "object_id", "kind": "string", "nullable": False},
        {"name": "source_row", "kind": "safe-integer", "nullable": False},
        {
            "name": "missing",
            "kind": "boolean-map",
            "keys": ["id", "hip", "hd", "proper", "ra", "dec", "mag"],
        },
    ]
    assert layer.metadata_schema.descriptors() == expected
    table = layer_to_table(layer)
    for name in ("hip", "hd", "ra", "dec", "mag"):
        assert table.schema.field(name).type == pa.float64()
        assert table.schema.field(name).nullable is True
    for name in ("id", "source_row"):
        assert table.schema.field(name).type == pa.int64()
        assert table.schema.field(name).nullable is False
    assert table.schema.field("proper").type == pa.string()
    assert table.schema.field("proper").nullable is True
    assert table.schema.field("object_id").type == pa.string()
    assert table.schema.field("object_id").nullable is False
    assert table.schema.field("missing").type == pa.struct(
        [pa.field(key, pa.bool_(), nullable=False) for key in expected[-1]["keys"]]
    )
    rows = table.to_pylist()
    assert rows[0]["id"] == 0 and type(rows[0]["id"]) is int
    assert rows[0]["hip"] is None and rows[0]["hd"] is None
    assert type(rows[2]["hip"]) is type(rows[2]["hd"]) is float
    assert rows[1]["proper"] == ""


def test_file_fingerprints_and_resource_inventory_are_honest(adapter, tmp_path):
    raw = b"a" * 1000
    path = tmp_path / "full-map.html"
    path.write_bytes(raw)
    setup = tmp_path / "frame-template.json"
    setup.write_bytes(b"{}")
    record = adapter._file_records([path])[str(path)]
    assert record == {"bytes": 1000, "sha256": hashlib.sha256(raw).hexdigest()}
    records = adapter._resource_inventory(tmp_path)
    assert records[1]["role"] == "browser-delivered"
    assert records[0]["role"] == "build-only/setup"
    assert records[1]["gzip_estimate_bytes"] < 1000


def test_adapter_callable_available():
    path = Path(__file__).parents[2] / "benchmarks/skytools_full_map.py"
    module = None
    if path.exists():
        spec = importlib.util.spec_from_file_location("full_map", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    assert callable(getattr(module, "build_full_map_composition", None))
    assert callable(getattr(module, "export_full_map", None))


def test_browser_oracle_independently_preserves_nullable_struct_and_coords(
    adapter, inputs
):
    pipeline = adapter._browser_pipeline()
    snapshot, frame = inputs
    (oracle,) = adapter._browser_oracle(snapshot, frame, "source-layer")
    x, y = oracle["x"][0], oracle["y"][0]
    geometry = {"offset": [0, 0], "x": [0, 1], "y": [500, -1]}
    # First source row lies on the clip boundary; move infinitesimally
    # inside the clip to exercise the exact source-cell expectation.
    expected = pipeline._source_oracle_pick([oracle], geometry, [x + 0.01, 500 - y])
    assert expected["layerId"] == "source-layer"
    assert expected["sourceRow"] == 0
    assert expected["customdata"] == [
        snapshot["stars"][0][field] for field in adapter.STAR_FIELDS
    ]
    assert expected["customdata"][1] is None
    assert expected["customdata"][-1] == snapshot["stars"][0]["missing"]


def test_browser_oracle_checks_round_trip_not_a_widened_tolerance(adapter, inputs):
    snapshot, frame = inputs
    snapshot["stars"][0]["ra"] = 123.456789
    snapshot["stars"][0]["dec"] = 12.345678
    pipeline = adapter._browser_pipeline()
    (source,) = adapter._browser_oracle(snapshot, frame, "source-layer")
    encodings = {
        axis: {
            "kind": "relative-f32",
            "origin": float(min(source[axis])),
            "scale": float(np.ptp(source[axis])),
        }
        for axis in ("x", "y")
    }
    (oracle,) = adapter._browser_oracle(snapshot, frame, "source-layer", encodings)
    x, y = source["x"][0], source["y"][0]
    geometry = {"offset": [0, 0], "x": [0, 1], "y": [0, 1]}
    expected = pipeline._source_oracle_pick([oracle], geometry, [x, y])
    assert expected["sourceRow"] == 0
    assert expected["x"] == x and expected["y"] == y
    event = {**expected, **expected["transport_xy"]}
    assert max(abs(event[axis] - expected[axis]) for axis in ("x", "y")) > 1e-7
    assert pipeline._source_identity_match(expected, event) is True
    assert pipeline._source_identity_match(expected, {**event, "sourceRow": 1}) is False
    assert (
        pipeline._source_identity_match(expected, {**event, "x": event["x"] + 1e-6})
        is False
    )
    wrong_metadata = [
        *event["customdata"][:-1],
        {key: int(value) for key, value in event["customdata"][-1].items()},
    ]
    assert (
        pipeline._source_identity_match(
            expected, {**event, "customdata": wrong_metadata}
        )
        is False
    )
    with pytest.raises(ValueError, match="coordinate encoding"):
        adapter._browser_oracle(
            snapshot,
            frame,
            "source-layer",
            {**encodings, "x": {**encodings["x"], "scale": 1e15}},
        )


def test_real_browser_local_delivery_and_source_identity(
    adapter, inputs, tmp_path, monkeypatch
):
    from tests.test_interactive.test_web_export_native_fonts import local_regular_font

    # The independent test-only font fixture is intentionally separate from
    # the fixed CLI's exact original DejaVu bytes. This is a reduced fixture.
    pytest.importorskip("playwright.sync_api")
    font_fixture = local_regular_font.__wrapped__(tmp_path, monkeypatch)
    next(font_fixture)
    try:
        snapshot, frame = inputs
        # Unlike the standalone boundary test, place the probe target well
        # inside the axes and preserve its exact source annotation binding.
        snapshot["stars"][0]["ra"] = 90.0
        snapshot["scatter"][0]["x"] = 90.0
        next(call for call in snapshot["annotations"] if call["object_id"] == "hyg:0")[
            "xy"
        ] = [90.0, 0.0]
        result = adapter.export_full_map(
            snapshot,
            frame,
            tmp_path / "full-map.html",
            data_mode="external",
            library_mode="directory",
        )
        browser = adapter.measure_full_map_browser(
            snapshot, frame, result, 1, timeout_ms=15000
        )
        (tmp_path / "receipt.json").write_text(json.dumps(browser, indent=2))
        assert browser["checks"]["product_render_completion"]
        assert browser["checks"]["offline_delivery"]
        assert browser["checks"]["navigation_and_missing_maps"]
        # With only 26 rows the idle grid can finish before a physical
        # early gesture reaches its handler. Require an honest failed
        # receipt in that case, never relax the full-workload early gate.
        assert (browser["status"] == "measured") == all(browser["checks"].values())
        assert browser["status"] in ("measured", "verification_failed")
        assert len(browser["raw_cold"]) == len(browser["raw_warm"]) == 1
        for sample in browser["raw_cold"] + browser["raw_warm"]:
            assert sample["completion_signal"] == "starplot-product-promise"
            assert sample["network"]["entries"]
            assert not sample["network"]["unexpected_requests"]
        (interaction,) = browser["raw_interactions"]
        for key in (
            "first_hover_identity",
            "first_click_identity",
            "post_pan_pick_identity",
            "post_zoom_pick_identity",
        ):
            assert interaction[key] is True
        assert interaction["pan_relayout_ms"] > 0
        assert interaction["zoom_relayout_ms"] > 0
        assert all(v["verified"] is True for v in interaction["oracle_verifications"])
    finally:
        font_fixture.close()
