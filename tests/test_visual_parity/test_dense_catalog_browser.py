import hashlib
from types import SimpleNamespace

import numpy as np
import pytest

from tools.visual_parity import dense_catalog_browser as driver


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
