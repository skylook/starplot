"""Exact tiled construction preserves the original extent-cell arithmetic."""

import weakref

import numpy as np
import pytest

import starplot.interactive.native_html as native


def bound_case(case, dtype):
    cell = 1.0
    if case == "fractional":
        values = [-9.75, -2.1, -0.01, 0, 0.9, 1.1, 4.3, 7.25, 12.01]
        radius = [0.01, 0.27, 1.25, 0.5, 0.1, 0.9, 0.02, 1.5, 0.33]
        cell = 0.75
    elif case == "boundaries":
        boundaries = np.array([-3, -1, 0, 1, 3], dtype=dtype)
        values = np.concatenate((
            np.nextafter(boundaries, dtype(-np.inf)), boundaries,
            np.nextafter(boundaries, dtype(np.inf)),
        ))
        radius = np.zeros(len(values), dtype=dtype)
    elif case == "anisotropic":
        values = [-8.5, -4.25, -0.75, 0, 0.25, 1.5, 3.25, 6.5, 9.75]
        radius = [0.125, 2.25, 0.5, 0.03125, 1.75, 0.875, 3.5, 0.25, 1.25]
        cell = 3.5
    else:
        # Place every range-changing value in the last (partial) tile.
        extrema = {
            "int16": (-32768, 32767),
            "below_int16": (-32769, 32767),
            "above_int16": (-32768, 32768),
            "int32": (-(2**31), 2**31 - 1),
            "below_int32": (-(2**31) - 1, 2**31 - 1),
            "above_int32": (-(2**31), 2**31),
            "wide": (-(2**40), 2**40),
        }
        values = [0, 1, -1, 2, -2, 3, -3, 4, *extrema[case]]
        radius = np.zeros(len(values), dtype=dtype)
    return np.asarray(values, dtype=dtype), np.asarray(radius, dtype=dtype), cell


@pytest.mark.parametrize("upper", [False, True])
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize("case", [
    "fractional", "boundaries", "anisotropic", "int16", "below_int16",
    "above_int16", "int32", "below_int32", "above_int32", "wide",
])
def test_dense_cell_bound_matches_original_expression(case, dtype, upper, monkeypatch):
    values, radius, cell = bound_case(case, dtype)
    snapshots = values.tobytes(), radius.tobytes()
    expected = native._compact_cell_bounds(np.floor(
        (values + radius if upper else values - radius) / cell
    ).astype(np.int64))
    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", 4)
    actual = native._dense_cell_bound(values, radius, cell, upper=upper)
    assert actual.dtype == expected.dtype
    np.testing.assert_array_equal(actual, expected)
    assert (values.tobytes(), radius.tobytes()) == snapshots


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize("upper", [False, True])
def test_dense_cell_bound_empty_selects_int16(dtype, upper):
    values, radius = np.array([], dtype=dtype), np.array([], dtype=dtype)
    actual = native._dense_cell_bound(values, radius, 0.75, upper=upper)
    assert actual.dtype == np.int16
    assert actual.size == 0


@pytest.mark.parametrize("upper", [False, True])
def test_dense_cell_bound_keeps_nonfinite_int64_cast_behavior(upper, monkeypatch):
    values = np.array([np.nan, np.inf, -np.inf, 2.0**64, -(2.0**64)])
    radius = np.zeros(len(values))
    snapshots = values.tobytes(), radius.tobytes()
    with pytest.warns(RuntimeWarning, match="invalid value encountered in cast"):
        expected = native._compact_cell_bounds(np.floor(
            (values + radius if upper else values - radius) / 1.0
        ).astype(np.int64))
    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", 2)
    with pytest.warns(RuntimeWarning, match="invalid value encountered in cast"):
        actual = native._dense_cell_bound(values, radius, 1.0, upper=upper)
    assert actual.dtype == expected.dtype == np.int64
    np.testing.assert_array_equal(actual, expected)
    assert (values.tobytes(), radius.tobytes()) == snapshots


@pytest.mark.parametrize("upper", [False, True])
def test_dense_cell_bound_releases_int64_tile_before_next_expression(upper, monkeypatch):
    tile_refs, operand_sizes = [], []
    floor = np.floor

    class WatchedValues(np.ndarray):
        def __add__(self, other):
            assert all(ref() is None for ref in tile_refs), "previous int64 tile retained"
            return np.asarray(self) + other

        def __sub__(self, other):
            assert all(ref() is None for ref in tile_refs), "previous int64 tile retained"
            return np.asarray(self) - other

    class WatchedFloor(np.ndarray):
        def astype(self, *args, **kwargs):
            result = super().astype(*args, **kwargs, subok=False)
            assert result.dtype == np.int64
            tile_refs.append(weakref.ref(result))
            return result

    def inspect_floor(values):
        operand_sizes.append(values.size)
        return floor(values).view(WatchedFloor)

    values = np.array([0, 1, -1, 2, -2, 3, -3, 4, 2**40, -(2**40)], dtype=float)
    radius = np.linspace(0.0, 0.5, len(values))
    expected = native._compact_cell_bounds(np.floor(
        (values + radius if upper else values - radius) / 0.75
    ).astype(np.int64))
    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", 4)
    monkeypatch.setattr(native.np, "floor", inspect_floor)
    actual = native._dense_cell_bound(values.view(WatchedValues), radius, 0.75,
                                      upper=upper)
    assert operand_sizes == [4, 4, 2, 4, 4, 2]
    assert all(ref() is None for ref in tile_refs)
    assert actual.dtype == expected.dtype == np.int64
    np.testing.assert_array_equal(actual, expected)
