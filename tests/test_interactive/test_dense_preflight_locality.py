"""Dense preflight queries retain draw-order results with coherent locality."""

import sys

import numpy as np
import pytest

import starplot.interactive.native_html as native


@pytest.mark.parametrize(("symbol", "expected"), [("circle", 34), ("square", 37)])
def test_local_query_order_is_sorted_once_per_source_batch(symbol, expected, monkeypatch):
    rng = np.random.default_rng(721)
    x, y = rng.uniform(-8, 8, (2, 96))
    size = rng.uniform(0.1, 1.4, 96)
    colors = rng.integers(0, 3, 96)
    opacity = np.resize([1.0, 0.5], 96)
    sort = np.argsort
    observed = 0

    def inspect_sort(values, *args, **kwargs):
        nonlocal observed
        frame = sys._getframe(1)
        if frame.f_code is native._dense_paint_chunk_count.__code__ and (
            values is frame.f_locals.get("nkey")
            or values is frame.f_locals.get("source_key")
        ):
            observed += 1
        return sort(values, *args, **kwargs)

    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", 7)
    monkeypatch.setattr(native.np, "argsort", inspect_sort)
    assert native._dense_paint_chunk_count(
        x, y, size, colors, opacity, ["red", "green", "blue"],
        symbol, {"stroke": "none"}, 1, 1,
    ) == expected
    assert observed == (len(x) + 6) // 7, "local order was sorted again per offset"


@pytest.mark.parametrize(("symbol", "expected"), [("circle", 34), ("square", 37)])
def test_neighbour_searches_are_bounded_without_changing_path_count(
    symbol, expected, monkeypatch
):
    rng = np.random.default_rng(721)
    x, y = rng.uniform(-8, 8, (2, 96))
    size = rng.uniform(0.1, 1.4, 96)
    colors = rng.integers(0, 3, 96)
    opacity = np.resize([1.0, 0.5], 96)
    search = np.searchsorted
    observed = 0

    def bounded_search(keys, queries, *args, **kwargs):
        nonlocal observed
        frame = sys._getframe(1)
        if (
            frame.f_code is native._dense_paint_chunk_count.__code__
            and "key_s" in frame.f_locals
            and keys is frame.f_locals["key_s"]
        ):
            observed += 1
            assert len(queries) <= 7, "catalogue-sized neighbour query"
        return search(keys, queries, *args, **kwargs)

    monkeypatch.setattr(native, "_DENSE_ENUM_BATCH", 7)
    monkeypatch.setattr(native.np, "searchsorted", bounded_search)
    assert native._dense_paint_chunk_count(
        x, y, size, colors, opacity, ["red", "green", "blue"],
        symbol, {"stroke": "none"}, 1, 1,
    ) == expected  # Frozen on b802658 before bounded enumeration.
    assert observed > 18


@pytest.mark.parametrize("symbol", ["circle", "square"])
def test_overlap_geometry_is_released_before_edge_sort(symbol, monkeypatch):
    sort = np.argsort
    observed = 0

    def inspect_sort(values, *args, **kwargs):
        nonlocal observed
        frame = sys._getframe(1)
        if (
            frame.f_code is native._dense_paint_chunk_count.__code__
            and values is frame.f_locals.get("succ")
        ):
            observed += 1
            assert not {"dx", "dy", "sxr", "syr", "edge"}.intersection(
                frame.f_locals
            ), "expired overlap geometry overlaps DAG allocation"
        return sort(values, *args, **kwargs)

    monkeypatch.setattr(native.np, "argsort", inspect_sort)
    assert native._dense_paint_chunk_count(
        np.full(6, 0.2), np.array([-0.1, 0.1] * 3), np.ones(6),
        np.array([0, 1] * 3), np.full(6, 0.5), ["red", "blue"],
        symbol, {"stroke": "none"}, 1, 1,
    ) == 6
    assert observed == 1


def test_dense_neighbour_queries_reuse_sorted_cell_order(monkeypatch):
    rng = np.random.default_rng(44)
    rows = 1024
    x, y = rng.uniform(10, 100, rows), rng.uniform(10, 100, rows)
    size = rng.uniform(0.4, 1.5, rows)
    colors = rng.integers(0, 3, rows)
    opacity = np.resize(np.array([1.0, 0.5]), rows)
    search = np.searchsorted
    query_count = 0

    def coherent_search(keys, queries, *args, **kwargs):
        nonlocal query_count
        if isinstance(queries, np.ndarray) and queries.size >= 64:
            query_count += 1
            assert np.all(queries[1:] >= queries[:-1]), (
                "catalog queries must reuse stable centre-cell order, not random row order"
            )
        return search(keys, queries, *args, **kwargs)

    monkeypatch.setattr(native.np, "searchsorted", coherent_search)
    # Locked on the original algorithm before the locality change. Reordering
    # work must not reorder paint rows or alter flat/disjoint chunk semantics.
    assert native._dense_paint_chunk_count(
        x, y, size, colors, opacity, ["red", "green", "blue"],
        "circle", {"stroke": "none"}, 1, 1,
    ) == 31
    assert query_count >= 18


def test_signed_y_wrap_preserves_paint_order_without_monotonic_queries():
    # Packed cell order wraps signed y. After oy=+1, sorted centre cells
    # [0, 0, 0, -1, -1, -1] produce nonmonotonic neighbour keys [1,...,0].
    # Locality is an optimization, not a searchsorted correctness condition.
    assert native._dense_paint_chunk_count(
        np.full(6, 0.2), np.array([-0.1, 0.1] * 3), np.ones(6),
        np.array([0, 1] * 3), np.array([1.0, 0.5] * 3), ["red", "blue"],
        "circle", {"stroke": "none"}, 1, 1,
    ) == 6


def test_all_finite_preflight_does_not_copy_entire_coordinate_columns():
    coordinates = []

    class NoFullMaskCopy(np.ndarray):
        def __getitem__(self, index):
            if (
                any(self is coordinate for coordinate in coordinates)
                and isinstance(index, np.ndarray)
                and index.dtype.kind == "b"
            ):
                assert not index.all(), "all-finite coordinates were copied"
            return super().__getitem__(index)

    coordinates.extend([
        np.full(6, 0.2).view(NoFullMaskCopy),
        np.array([-0.1, 0.1] * 3).view(NoFullMaskCopy),
    ])
    assert native._dense_paint_chunk_count(
        *coordinates, np.ones(6),
        np.array([0, 1] * 3), np.array([1.0, 0.5] * 3), ["red", "blue"],
        "circle", {"stroke": "none"}, 1, 1,
    ) == 6
