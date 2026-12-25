"""Production-path overlap DAG levels and row-table allocation contract."""

import sys

import numpy as np
import pytest

import starplot.interactive.native_html as native


def _old_levels(count, succ, pred):
    order = np.argsort(succ, kind="stable")
    esucc, epred = succ[order], pred[order]
    starts = np.searchsorted(esucc, np.arange(count))
    ends = np.searchsorted(esucc, np.arange(count), side="right")
    levels = np.ones(count, dtype=np.int64)
    for row in range(count):
        if starts[row] < ends[row]:
            levels[row] = levels[epred[starts[row] : ends[row]]].max() + 1
    return levels


def _painted_edges(x, y, size, symbol, stroke_width=0):
    # Independent O(N^2) oracle for the unchanged painted-extent predicate.
    pad = (stroke_width / 2 if stroke_width else 0) + 0.5
    radius = size / 2 + pad
    succ, pred = [], []
    for row in range(len(x)):
        for earlier in range(row):
            dx, dy = x[row] - x[earlier], y[row] - y[earlier]
            reach = radius[row] + radius[earlier]
            if symbol == "square":
                overlap = abs(dx) <= reach and abs(dy) <= reach
            else:
                overlap = (dx / reach) ** 2 + (dy / reach) ** 2 <= 1
            if overlap:
                succ.append(row)
                pred.append(earlier)
    return np.asarray(succ), np.asarray(pred)


def _actual_plan(args):
    observed = {}
    code = native._dense_paint_chunk_count.__code__

    def trace(frame, event, arg):
        if frame.f_code is not code:
            return trace
        local = frame.f_locals
        if event == "line" and "order" in local and "epred" not in local:
            observed["edges"] = (local["succ"].copy(), local["pred"].copy())
        if event == "line" and "tree" in local:
            observed["spatial"] = True
        if event == "return":
            observed["levels"] = local["levels"].copy()
            observed["paths"] = arg
            observed["grid"] = local["grid"] is not None
        return trace

    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        native._dense_paint_chunk_count(*args)
    finally:
        sys.settrace(previous)
    return observed


@pytest.mark.parametrize("symbol", ["circle", "square"])
@pytest.mark.parametrize("engine", ["normal", "grid", "spatial"])
@pytest.mark.parametrize("seed", [2, 11, 37])
def test_randomized_actual_levels_match_old_dag_and_engine_paths(
    monkeypatch, symbol, engine, seed
):
    rng = np.random.default_rng(seed)
    x = rng.integers(0, 18, 16).astype(float)
    y = rng.integers(-9, 9, 16).astype(float)
    size = rng.choice([2.0, 4.0, 8.0], 16)
    color = rng.integers(0, 2, 16)
    opacity = np.full(16, 0.5)
    if engine == "grid":
        monkeypatch.setattr(native, "_DENSE_PAIR_BUDGET", 1)
    elif engine == "spatial":
        monkeypatch.setattr(native, "_DENSE_RAW_BUDGET", 1)
    args = (
        x,
        y,
        size,
        color,
        opacity,
        ["red", "blue"],
        symbol,
        {"stroke": "none"},
        1,
        1,
    )
    before = [array.tobytes() for array in (x, y, size, color, opacity)]
    actual = _actual_plan(args)
    succ, pred = _painted_edges(x, y, size, symbol)
    expected = _old_levels(len(x), succ, pred)
    np.testing.assert_array_equal(actual["levels"], expected)
    if engine == "normal":
        got_succ, got_pred = actual["edges"]
        assert sorted(zip(got_succ.tolist(), got_pred.tolist())) == sorted(
            zip(succ.tolist(), pred.tolist())
        )
    else:
        assert actual["grid"] is (engine == "grid")
        if engine == "spatial":
            assert actual["spatial"] is True
    packed = color * (int(expected.max()) + 2) + expected
    assert actual["paths"] == len(np.unique(packed))
    assert [array.tobytes() for array in (x, y, size, color, opacity)] == before


@pytest.mark.parametrize("symbol", ["circle", "square"])
@pytest.mark.parametrize(
    "positions",
    [
        [],
        [0, 50, 100, 150],  # no edges / isolated rows
        [0, 2, 4, 6],  # chain plus transitive edges
        [0, 50, 52, 54, 100, 102],  # gaps and repeated successors
        [0, 0, 0, 50, 50],  # fan-in at first and last clusters
    ],
)
def test_actual_dag_levels_match_painted_edges_and_old_reference(symbol, positions):
    if not positions:
        positions = [0, 100, 200]  # explicit empty-edge DAG, not empty input
    x = np.asarray(positions, dtype=float)
    y = np.zeros(len(x))
    size = np.full(len(x), 4.0)
    color = np.arange(len(x)) % 2
    opacity = np.full(len(x), 0.5)
    args = (
        x,
        y,
        size,
        color,
        opacity,
        ["red", "blue"],
        symbol,
        {"stroke": "none"},
        1,
        1,
    )
    before = [array.tobytes() for array in (x, y, size, color, opacity)]
    actual = _actual_plan(args)
    succ, pred = _painted_edges(x, y, size, symbol)
    assert "edges" in actual
    got_succ, got_pred = actual["edges"]
    assert sorted(zip(got_succ.tolist(), got_pred.tolist())) == sorted(
        zip(succ.tolist(), pred.tolist())
    )
    expected = _old_levels(len(x), succ, pred)
    np.testing.assert_array_equal(actual["levels"], expected)
    assert actual["paths"] == len(
        np.unique(color * (int(expected.max()) + 2) + expected)
    )
    assert [array.tobytes() for array in (x, y, size, color, opacity)] == before


def test_catalog_sized_dag_avoids_row_index_search_tables(monkeypatch):
    rows = 65_537
    x = np.arange(rows, dtype=float) * 100
    original_search = np.searchsorted
    original_arange = np.arange
    calls = {"row_tables": 0, "centre_queries": 0, "dag_arange_queries": 0}
    arange_results = []

    def observed_arange(*args, **kwargs):
        result = original_arange(*args, **kwargs)
        if len(args) == 1 and args[0] == rows:
            arange_results.append(result)
        return result

    def observed_search(sorted_values, query, *args, **kwargs):
        query_array = np.asarray(query)
        if query_array.shape == (rows,):
            if np.array_equal(query_array, original_arange(rows)):
                calls["row_tables"] += 1
                calls["dag_arange_queries"] += any(
                    query is result for result in arange_results
                )
            else:
                calls["centre_queries"] += 1
        return original_search(sorted_values, query, *args, **kwargs)

    monkeypatch.setattr(native.np, "arange", observed_arange)
    monkeypatch.setattr(native.np, "searchsorted", observed_search)
    args = (
        x,
        np.zeros(rows),
        np.full(rows, 4.0),
        np.zeros(rows, dtype=int),
        np.full(rows, 0.5),
        ["red"],
        "circle",
        {"stroke": "none"},
        1,
        1,
    )
    actual = _actual_plan(args)
    assert actual["paths"] == 5
    assert actual["levels"].shape == (rows,)
    np.testing.assert_array_equal(actual["levels"], np.ones(rows, dtype=np.int64))
    assert calls["centre_queries"] > 0  # hook sees real production searches
    assert calls["row_tables"] == 0
    assert calls["dag_arange_queries"] == 0
