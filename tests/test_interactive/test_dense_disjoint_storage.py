"""Real disjoint aggregation allocation contract and unchanged count semantics."""

import numpy as np
import pytest

import starplot.interactive.native_html as native
from starplot.interactive.web_export import export_scene_html
from tests.test_interactive.test_native_html import native_html_scene


def observe_unique(monkeypatch):
    original = np.unique
    calls = []

    def observed(values, *args, **kwargs):
        before = values.tobytes()
        result = original(values, *args, **kwargs)
        assert values.tobytes() == before
        if kwargs.get("return_counts"):
            calls.append((values.copy(), kwargs.copy(), result))
        return result

    monkeypatch.setattr(native.np, "unique", observed)
    return original, calls


@pytest.mark.parametrize("outlined,expected_paths", [(False, 3), (True, 6)])
def test_export_disjoint_unique_contract(
    monkeypatch, tmp_path, outlined, expected_paths
):
    original, calls = observe_unique(monkeypatch)
    # The observer delegates to real NumPy; this positive control freezes its
    # inverse tuple and reconstruction independently of the production branch.
    control = np.array([4, 1, 4], dtype=np.int64)
    keys, inverse, members = original(control, return_inverse=True, return_counts=True)
    np.testing.assert_array_equal(keys[inverse], control)
    np.testing.assert_array_equal(members, [1, 2])
    rows = 32769  # Above the unchanged 2 * visible > 65536 shortcut.
    attrs = {
        "stroke": "red" if outlined else "none",
        "stroke-width": 8 if outlined else 0,
        "fill-opacity": 0.5,
    }
    _, scene = native_html_scene(
        np.resize([2.0, 18.0] if outlined else [4.0], rows),
        attrs=attrs,
        xs=np.arange(rows, dtype=float) * 100,
        ys=np.zeros(rows),
    )
    paths = []
    planner = native._dense_paint_chunk_count

    def observed_planner(*args, **kwargs):
        result = planner(*args, **kwargs)
        paths.append(result)
        return result

    monkeypatch.setattr(native, "_dense_paint_chunk_count", observed_planner)
    result = export_scene_html(scene, tmp_path / "disjoint.html")
    assert result.manifest_bytes
    assert paths == [expected_paths]
    assert len(calls) == 1
    packed, kwargs, actual = calls[0]
    reference = original(packed, return_inverse=True, return_counts=True)
    np.testing.assert_array_equal(packed, np.ones(rows, dtype=np.int64))
    np.testing.assert_array_equal(actual[0], reference[0])
    np.testing.assert_array_equal(actual[-1], reference[-1])
    np.testing.assert_array_equal(actual[-1], [rows])
    assert kwargs.get("return_inverse", False) is outlined
    assert not kwargs.get("return_index", False)
    assert len(actual) == (3 if outlined else 2)
    if outlined:
        np.testing.assert_array_equal(actual[0][actual[1]], packed)


@pytest.mark.parametrize("symbol", ["circle", "square"])
@pytest.mark.parametrize("fallback", [False, True])
def test_disjoint_count_reference_and_source_bytes(monkeypatch, symbol, fallback):
    # Mixed keys, overlap levels, transparent/nonfinite rows and a gradient.
    arrays = (
        np.array([0.0, 0.0, 100.0, 100.0, 200.0, 300.0, np.nan, 400.0]),
        np.zeros(8),
        np.array([2.0, 18.0, 2.0, 18.0, 4.0, 4.0, 2.0, 4.0]),
        np.array([0, 1, 0, 1, 2, 0, 0, 3]),
        np.array([1.0, 0.5, 1.0, 0.5, 1.0, 0.0, 1.0, 1.0]),
    )
    before = [array.tobytes() for array in arrays]
    if fallback:
        monkeypatch.setattr(native, "_DENSE_RAW_BUDGET", 0)
    original, calls = observe_unique(monkeypatch)
    args = (
        *arrays,
        ["red", "blue", "transparent", "url(#gradient)"],
        symbol,
        {"stroke": "none", "fill-opacity": 0.5},
        1,
        1,
    )
    actual_paths = native._dense_paint_chunk_count(*args)
    # Two repeated disjoint (key, level) chunks plus one gradient path.
    assert actual_paths == 3
    assert len(calls) == 1
    for packed, kwargs, result in calls:
        np.testing.assert_array_equal(packed, [9, 18, 9, 18])
        reference = original(packed, return_inverse=True, return_counts=True)
        np.testing.assert_array_equal(result[0], reference[0])
        np.testing.assert_array_equal(result[-1], reference[-1])
        np.testing.assert_array_equal(result[-1], [2, 2])
        assert int(result[-1].sum()) == packed.size
        assert not kwargs.get("return_inverse", False)
        assert len(result) == 2
    assert [array.tobytes() for array in arrays] == before

    # Re-execute the actual planner with the original three-return contract;
    # count-only callers still receive two returns, so no fake planner is used.
    def inverse_reference(values, *args, **kwargs):
        if kwargs.get("return_counts") and not kwargs.get("return_inverse", False):
            keys, _, members = original(values, return_inverse=True, return_counts=True)
            return keys, members
        return original(values, *args, **kwargs)

    monkeypatch.setattr(native.np, "unique", inverse_reference)
    assert native._dense_paint_chunk_count(*args) == actual_paths
    assert [array.tobytes() for array in arrays] == before
