"""Flat cap minima stay exact without accumulating all candidate pairs."""

import sys

import numpy as np
import pytest

import starplot.interactive.native_html as native


def test_cap_bound_construction_floors_only_bounded_operands(monkeypatch):
    args, centres = cap_case(42)
    count, batch = len(args[4]), 7
    expected = np.full(count, np.inf)
    native._dense_flat_caps(expected, *args)
    floor = np.floor
    observed = []
    all_sizes = []

    def inspect_floor(values, *args, **kwargs):
        all_sizes.append(values.size)
        frame = sys._getframe(1)
        constructor = getattr(native, "_dense_cell_bound", None)
        if frame.f_code is native._dense_flat_caps.__code__ or (
            constructor is not None and (
                frame.f_code is constructor.__code__
                or frame.f_back.f_code is constructor.__code__
            )
        ):
            observed.append(values.size)
        return floor(values, *args, **kwargs)

    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", batch)
    monkeypatch.setattr(native.np, "floor", inspect_floor)
    # Positive control: the observer sees a real full-count operand.
    native.np.floor(args[4] / args[8])
    assert all_sizes == [count]
    assert not observed
    actual = np.full(count, np.inf)
    native._dense_flat_caps(actual, *args, centre_grid=centres)
    np.testing.assert_array_equal(actual, expected)
    assert observed, "optimized cap construction was not observed"
    assert max(observed) <= batch, "catalog-sized bound construction scratch"


@pytest.mark.parametrize("budget", [5, 30_000_000])
def test_cap_tiles_release_scratch_before_next_allocation(budget, monkeypatch):
    args, centres = cap_case(42)
    expected = np.full(64, np.inf)
    native._dense_flat_caps(expected, *args)
    scratch = {"inner", "reps", "cand", "share", "r_idx", "m_idx",
               "lv_m", "key_m", "good"}
    search, floor = np.searchsorted, np.floor
    searches = constructor_floors = fallback_floors = 0

    def inspect_search(*args, **kwargs):
        nonlocal searches
        frame = sys._getframe(1)
        if frame.f_code is native._dense_flat_caps.__code__:
            searches += 1
            assert not scratch.intersection(frame.f_locals), "previous tile retained"
        return search(*args, **kwargs)

    def inspect_floor(*args, **kwargs):
        nonlocal constructor_floors, fallback_floors
        frame = sys._getframe(1)
        if (frame.f_code is native._dense_cell_bound.__code__
                or frame.f_back.f_code is native._dense_cell_bound.__code__):
            constructor_floors += 1
            assert args[0].size <= 2
        elif frame.f_code is native._dense_flat_caps.__code__:
            fallback_floors += 1
            if fallback_floors == 1:
                assert not (scratch | {"ex0", "ex1", "ey0", "ey1", "fcx",
                                      "fcy", "order_k32"}).intersection(frame.f_locals)
        return floor(*args, **kwargs)

    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", 2)
    monkeypatch.setattr(native, "_DENSE_PAIR_BUDGET", budget)
    monkeypatch.setattr(native.np, "searchsorted", inspect_search)
    monkeypatch.setattr(native.np, "floor", inspect_floor)
    actual = np.full(64, np.inf)
    native._dense_flat_caps(actual, *args, centre_grid=centres)
    np.testing.assert_array_equal(actual, expected)
    assert searches > 2
    assert constructor_floors == 4 * 2 * (64 // 2)
    assert fallback_floors == (4 if budget == 5 else 0)


def cap_case(seed):
    rng = np.random.default_rng(seed)
    x, y = rng.uniform(-3, 3, (2, 64))
    rx, ry = rng.uniform(0.05, 0.45, (2, 64))
    levels = rng.integers(0, 12, 64)
    keys = rng.integers(0, 4, 64)
    gradient = rng.random(64) < 0.15
    flat = (rng.random(64) < 0.75) & ~gradient
    cell = 1.0
    cx, cy = np.floor(x / cell).astype(np.int64), np.floor(y / cell).astype(np.int64)
    packed = (cx << 32) | (cy & 0xFFFFFFFF)
    order = np.argsort(packed, kind="stable")
    args = (flat, keys, gradient, levels, x, y, rx, ry, cell, None)
    return args, (cx, cy, packed[order], order)


def test_cap_reduction_does_not_concatenate_retained_pair_lists(monkeypatch):
    args, centres = cap_case(42)
    expected = np.full(64, np.inf)
    native._dense_flat_caps(expected, *args)

    def forbidden_concatenation(*args, **kwargs):
        pytest.fail("cap enumeration retained and concatenated all candidate pairs")

    monkeypatch.setattr(native.np, "concatenate", forbidden_concatenation)
    actual = np.full(64, np.inf)
    native._dense_flat_caps(actual, *args, centre_grid=centres)
    np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize(("offset", "dtype"), [(0, np.int16), (40_000, np.int32)])
def test_retained_cap_cell_bounds_use_exact_small_integer_storage(
    offset, dtype, monkeypatch
):
    args, _ = cap_case(42)
    flat, keys, gradient, levels, x, y, rx, ry, cell, grid = args
    x, y = x + offset, y - offset
    cx, cy = np.floor(x / cell).astype(np.int64), np.floor(y / cell).astype(np.int64)
    packed = (cx << 32) | (cy & 0xFFFFFFFF)
    order = np.argsort(packed, kind="stable")
    centres = cx, cy, packed[order], order
    args = flat, keys, gradient, levels, x, y, rx, ry, cell, grid
    expected = np.full(len(x), np.inf)
    native._dense_flat_caps(expected, *args)
    search = np.searchsorted
    observed = 0

    def inspect_search(*values, **kwargs):
        nonlocal observed
        frame = sys._getframe(1)
        if frame.f_code is native._dense_flat_caps.__code__:
            observed += 1
            for name in ("ex0", "ex1", "ey0", "ey1"):
                bounds = frame.f_locals[name]
                assert bounds.dtype == dtype, "wide retained extent-cell bounds"
                assert bounds.nbytes == len(x) * np.dtype(dtype).itemsize
        return search(*values, **kwargs)

    monkeypatch.setattr(native.np, "searchsorted", inspect_search)
    actual = np.full(len(x), np.inf)
    native._dense_flat_caps(actual, *args, centre_grid=centres)
    np.testing.assert_array_equal(actual, expected)
    assert observed > 0


@pytest.mark.parametrize(("low", "high", "dtype"), [
    (-32768, 32767, np.int16),
    (-32769, 32767, np.int32),
    (-32768, 32768, np.int32),
    (-(2**31), 2**31 - 1, np.int32),
    (-(2**31) - 1, 2**31 - 1, np.int64),
    (-(2**31), 2**31, np.int64),
    (-(2**63), 2**63 - 1, np.int64),
])
def test_compact_cell_bounds_preserve_signed_integer_boundaries(low, high, dtype):
    original = np.array([low, 0, high], dtype=np.int64)
    compact = native._compact_cell_bounds(original)
    assert compact.dtype == dtype
    np.testing.assert_array_equal(compact, original)
    # Wide values must not be subtracted, translated, packed or truncated.
    if dtype == np.int64:
        assert compact is original


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("budget", [5, 30_000_000])
def test_streamed_and_budget_fallback_caps_match_extent_cells(seed, budget, monkeypatch):
    args, centres = cap_case(seed)
    expected = np.full(64, np.inf)
    native._dense_flat_caps(expected, *args)
    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", 2)
    monkeypatch.setattr(native, "_DENSE_PAIR_BUDGET", budget)
    actual = np.full(64, np.inf)
    native._dense_flat_caps(actual, *args, centre_grid=centres)
    np.testing.assert_array_equal(actual, expected)


def test_budget_fallback_preserves_already_reduced_partial_caps(monkeypatch):
    x, y = np.array([0.0, 0.0, 3.0, 3.0]), np.zeros(4)
    radius = np.full(4, 0.25)
    args = (np.ones(4, dtype=bool), np.array([0, 1, 0, 1]),
            np.zeros(4, dtype=bool), np.array([1, 2, 1, 2]),
            x, y, radius, radius, 1.0, None)
    cx, cy = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    packed = (cx << 32) | (cy & 0xFFFFFFFF)
    order = np.argsort(packed, kind="stable")
    expected = np.full(4, np.inf)
    native._dense_flat_caps(expected, *args)
    actual = np.full(4, np.inf)
    floor = np.floor
    partial = []

    def inspect_fallback_floor(values, *args, **kwargs):
        if sys._getframe(1).f_code is native._dense_flat_caps.__code__:
            partial.append(actual.copy())
        return floor(values, *args, **kwargs)

    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", 2)
    monkeypatch.setattr(native, "_DENSE_PAIR_BUDGET", 4)
    monkeypatch.setattr(native.np, "floor", inspect_fallback_floor)
    native._dense_flat_caps(actual, *args, centre_grid=(cx, cy, packed[order], order))
    assert len(partial) == 4, "complete extent fallback was not reached"
    np.testing.assert_array_equal(partial[0], [2, np.inf, np.inf, np.inf])
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(actual, [2, np.inf, 2, np.inf])
