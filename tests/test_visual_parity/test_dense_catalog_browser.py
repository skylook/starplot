import hashlib
import json
from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from tools.visual_parity import dense_catalog_browser as driver
from tools.visual_parity import transformed_browser as tb


class _CapturePage:
    """Small fake of the capture API; each pixel carries its absolute position."""

    def __init__(self, dpr, *, wrong_size=False, moves=False):
        self.dpr = dpr
        self.calls = []
        self.wrong_size = wrong_size
        self.moves = moves

    def evaluate(self, expression):
        if expression == "() => window.devicePixelRatio":
            return self.dpr
        return {"now": len(self.calls), "x_range": [len(self.calls) if self.moves else 0, 10]}

    def screenshot(self, *, path, clip, omit_background, timeout):
        assert omit_background and timeout > 0
        self.calls.append(clip)
        x, y = clip["x"] * self.dpr, clip["y"] * self.dpr
        w, h = clip["width"] * self.dpr, clip["height"] * self.dpr
        if self.wrong_size and len(self.calls) > 1:
            w -= 1
        im = Image.new("RGBA", (w, h))
        im.putdata([(x+i, y+j, 100, (x+i+y+j) % 256) for j in range(h) for i in range(w)])
        im.save(path)


def test_tiled_candidate_capture_exact_coverage_and_dpr(tmp_path, monkeypatch):
    monkeypatch.setattr(tb, "SCREENSHOT_DEVICE_EDGE", 8)
    monkeypatch.setattr(tb, "SCREENSHOT_TILE_DEVICE_EDGE", 4)
    page = _CapturePage(2)
    receipt = tb._capture_candidate(page, tmp_path, tmp_path, (5, 3), 2)
    assert receipt["mode"] == "tiled"
    assert receipt["whole_diagnostic"]["pixel_size"] == [10, 6]
    assert receipt["stitched"]["pixel_size"] == [10, 6]
    assert len(receipt["tiles"]) == 6
    assert receipt["observation_before"] == receipt["observation_after"]
    covered = []
    for entry in receipt["tiles"]:
        c = entry["css_clip"]
        assert entry["png"]["sha256"] == driver._hash(tmp_path / entry["png"]["relative_path"])
        covered.extend((x, y) for y in range(c["y"], c["y"] + c["height"])
                       for x in range(c["x"], c["x"] + c["width"]))
    assert sorted(covered) == sorted((x, y) for y in range(3) for x in range(5))
    with Image.open(tmp_path / "candidate.png") as im:
        assert list(im.getdata()) == [(x, y, 100, (x+y) % 256) for y in range(6) for x in range(10)]


@pytest.mark.parametrize("kwargs,match", [
    ({"wrong_size": True}, "pixel_size"),
    ({"moves": True}, "observation changed"),
])
def test_tiled_candidate_capture_rejects_invalid_tiles(tmp_path, monkeypatch, kwargs, match):
    monkeypatch.setattr(tb, "SCREENSHOT_DEVICE_EDGE", 8)
    monkeypatch.setattr(tb, "SCREENSHOT_TILE_DEVICE_EDGE", 4)
    with pytest.raises(ValueError, match=match):
        tb._capture_candidate(_CapturePage(2, **kwargs), tmp_path, tmp_path, (5, 3), 2)
    assert not (tmp_path / "candidate.png").exists()


def test_source_rows_and_independent_state_mapping():
    source = SimpleNamespace(
        width=4801.9013,
        height=2401.6706,
        axes_box=(0.9507, 0.72, 4800, 2400.2306),
        svg_sha256="a" * 64,
        snapshot_sha256="b" * 64,
    )
    obs = {
        "x_range": [0.9507, 4800.9507],
        "y_range": [source.height - 0.72 - 2400.2306, source.height - 0.72],
        "layout_css": {"width": 4802, "height": 2402},
    }
    state = driver.reference_state(source, "initial", obs, 1)
    rows = driver.SourceRows(2)
    for i, anchor in enumerate([(1000, 1000), (2000, 1000)]):
        rows.observe(
            {
                "metadata": {"type": "star", "object_id": str(i)},
                "source_call": {"anchor": anchor, "ordinal": 0, "size": 1},
            },
            i,
        )
    np.testing.assert_allclose(
        rows.source_screen(source, state),
        [[1000.9507, 1000.72], [2000.9507, 1000.72]],
        atol=1e-8,
    )
    chosen = rows.choose(source, state)
    assert chosen["row"] == 0
    assert chosen["next_distance"] > 999
    with pytest.raises(ValueError, match="source identity"):
        rows.observe({"metadata": {"type": "star"}, "source_call": {"ordinal": 0}}, 2)


def test_refresh_runtime_replaces_only_authenticated_inline_scripts(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(driver, "ROOT", tmp_path)
    asset_dir = tmp_path / "src/starplot/interactive/assets"
    asset_dir.mkdir(parents=True)
    payload = b'<script id="manifest">ARROW_PAYLOAD</script>'
    old = b""
    expected = b""
    for name, marker in driver.RUNTIME.items():
        prefix = b'<script nonce="x">(function (global) {\n' + marker + b"\n"
        old += prefix + b"old})();</script>"
        replacement = b"(function (global) {\n" + marker + b"\nnew})();"
        (asset_dir / name).write_bytes(replacement)
        expected += b'<script nonce="x">' + replacement + b"</script>"
    old += payload
    expected += payload
    original = tmp_path / "old.html"
    original.write_bytes(old)
    candidate = tmp_path / "new.html"
    with pytest.raises(ValueError, match="hash mismatch"):
        driver.refresh_runtime(original, candidate, "0" * 64)
    receipt = driver.refresh_runtime(
        original, candidate, hashlib.sha256(old).hexdigest()
    )
    assert candidate.read_bytes() == expected
    assert receipt["current_sha256"] == hashlib.sha256(expected).hexdigest()
    assert set(receipt["runtime"]) == set(driver.RUNTIME)


def test_event_validation_checks_identity_and_trusted_underlying_pointer():
    target = {
        "row": 42,
        "source_metadata": {"type": "star", "object_id": "hip:42"},
        "pointer": [20, 30],
    }
    evt = {
        "kind": "click",
        "count": 1,
        "trusted": False,
        "points": [
            {
                "row": 42,
                "xy": [1, 2],
                "meta": {"type": "star", "object_id": "hip:42", "name": ""},
            }
        ],
        "physical": [
            {"type": "pointerdown", "is_trusted": True, "clientX": 20, "clientY": 30},
            {"type": "pointerup", "is_trusted": True, "clientX": 20, "clientY": 30},
        ],
    }
    driver.verify_event(evt, target, [1, 2])
    evt["physical"][1]["clientY"] = 33
    with pytest.raises(ValueError, match="trusted physical"):
        driver.verify_event(evt, target, [1, 2])
    evt["points"][0]["row"] = 43
    with pytest.raises(ValueError, match="identity mismatch"):
        driver.verify_event(evt, target, [1, 2])


@pytest.fixture
def reference_evidence(tmp_path):
    source = SimpleNamespace(
        width=100.0,
        height=80.0,
        axes_box=(10.0, 20.0, 80.0, 50.0),
        rows=2,
        svg_sha256="a" * 64,
        snapshot_sha256="b" * 64,
        source_input_sha256="c" * 64,
        candidate_input_sha256="d" * 64,
        generation_sha256="e" * 64,
    )
    observation = {
        "x_range": [10, 90],
        "y_range": [10, 60],
        "layout_css": {"width": 100, "height": 80},
    }
    state = driver.reference_state(source, "initial", observation, 1)
    root = tmp_path / "prior"
    cell_dir = root / "dpr1/initial"
    cell_dir.mkdir(parents=True)
    Image.new("RGB", (100, 80), "white").save(cell_dir / "reference.png")
    state_value = driver._json_value(asdict(state))
    sidecar = {
        "source_svg_sha256": source.svg_sha256,
        "source_snapshot_sha256": source.snapshot_sha256,
        "source_input_sha256": source.source_input_sha256,
        "candidate_input_sha256": source.candidate_input_sha256,
        "generation_sha256": source.generation_sha256,
        "rows": source.rows,
        "state": state_value,
        "policy": "dense-source-circle-stream-v1",
        "data_matrix": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
        "paper_matrix": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
        "glyph_center_matrix": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
        "fonts": [],
        "transparent_padding_css": [0.0, 0.0],
        "svg_sha256": "f" * 64,
        "html_sha256": "1" * 64,
    }
    (cell_dir / "reference.json").write_text(json.dumps(sidecar))
    target = {
        "row": 0,
        "pointer": [40, 30],
        "center": [40.0, 30.0],
        "nearest_distance": 0.0,
        "next_distance": 20.0,
        "source_metadata": {"type": "star", "object_id": "hip:42"},
    }
    receipt = {
        "source": driver.source_binding(source),
        "browser_version": "browser.1",
        "cells": [
            {
                "dpr": 1,
                "state": "initial",
                "errors": [],
                "reference_state": state_value,
                "screenshots": {
                    "reference": driver.tb.build_png_receipt(
                        root, cell_dir / "reference.png", (100, 80), 1
                    )
                },
                "target": {**target, "reference_center": [40.01, 30.01]},
                "reference_sidecar_sha256": driver._hash(cell_dir / "reference.json"),
            }
        ],
    }
    path = root / "dense-browser-evidence.json"
    path.write_text(json.dumps(receipt))
    dest = tmp_path / "new"
    dest.mkdir()
    return source, state, target, path, cell_dir, dest


def test_dense_reference_reuse_authenticates_and_copies_only_source(reference_evidence):
    source, state, target, path, old, dest = reference_evidence
    reuse = driver.ReferenceReuse(path, source, "browser.1")
    original = target.copy()
    result = reuse.reuse(state, target, dest)
    assert {p.name for p in dest.iterdir()} == {"reference.png", "reference.json"}
    assert target == {**original, "reference_center": [40.01, 30.01]}
    assert result["receipt_sha256"] == driver._hash(path)
    assert (
        result["prior_reference_png_sha256"]
        == driver._hash(old / "reference.png")
        == driver._hash(dest / "reference.png")
    )


@pytest.mark.parametrize(
    "tamper", ["source", "browser", "png", "sidecar", "state", "target", "center"]
)
def test_dense_reference_reuse_rejects_stale_or_tampered_evidence(
    reference_evidence, tamper
):
    source, state, target, path, old, dest = reference_evidence
    data = json.loads(path.read_text())
    if tamper == "source":
        data["source"]["source_input_sha256"] = "0" * 64
    elif tamper == "browser":
        data["browser_version"] = "different"
    elif tamper == "png":
        Image.new("RGB", (100, 80), "black").save(old / "reference.png")
    elif tamper == "sidecar":
        changed = json.loads((old / "reference.json").read_text())
        changed["data_matrix"][4] = 5
        (old / "reference.json").write_text(json.dumps(changed))
        data["cells"][0]["reference_sidecar_sha256"] = driver._hash(
            old / "reference.json"
        )
    elif tamper == "state":
        data["cells"][0]["reference_state"]["x_range"][0] = 11
    elif tamper == "target":
        data["cells"][0]["target"]["row"] = 1
    elif tamper == "center":
        data["cells"][0]["target"]["reference_center"] = [70, 60]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        driver.ReferenceReuse(path, source, "browser.1").reuse(state, target, dest)
    assert not list(dest.iterdir())
