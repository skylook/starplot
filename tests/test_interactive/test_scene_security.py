"""Security/resource-limit contracts at the Python transport boundary."""

from __future__ import annotations

import json

import pytest

from starplot.interactive.scene_validation import (
    LoaderLimits,
    validate_data_url,
    validate_manifest_bytes,
)


def test_loader_limits_reject_oversized_and_deep_untrusted_manifest_values():
    with pytest.raises(ValueError, match="byte limit"):
        validate_manifest_bytes(b"{}", LoaderLimits(max_manifest_bytes=1))
    with pytest.raises(ValueError, match="geometry depth"):
        validate_manifest_bytes(
            json.dumps([[[[[]]]]]).encode(),
            LoaderLimits(max_geometry_depth=2),
        )
    with pytest.raises(ValueError, match="string exceeding"):
        validate_manifest_bytes(
            json.dumps({"value": "unsafe"}).encode(),
            LoaderLimits(max_string_bytes=3),
        )


def test_data_urls_are_http_same_origin_by_default_and_never_script_urls():
    assert (
        validate_data_url(
            "layers/stars.arrow", manifest_url="https://chart.test/scene/manifest.json"
        )
        == "https://chart.test/scene/layers/stars.arrow"
    )
    with pytest.raises(ValueError, match="not allowed"):
        validate_data_url(
            "https://cdn.test/stars.arrow",
            manifest_url="https://chart.test/manifest.json",
        )
    assert (
        validate_data_url(
            "https://cdn.test/stars.arrow",
            manifest_url="https://chart.test/manifest.json",
            allowed_origins=("https://cdn.test",),
        )
        == "https://cdn.test/stars.arrow"
    )
    with pytest.raises(ValueError, match="HTTP"):
        validate_data_url(
            "javascript:alert(1)", manifest_url="https://chart.test/manifest.json"
        )


def test_arrow_string_columns_enforce_utf8_byte_limit_vectorized():
    """Layer decode applies the byte bound through the vectorized path:
    multi-byte characters count UTF-8 bytes, dictionary-encoded columns are
    measured on decoded values, nulls are ignored, and non-string dictionary
    values fall back to the per-cell check."""
    import pyarrow as pa

    from starplot.interactive.arrow_transport import _validate_string_columns

    # "é" is two UTF-8 bytes: a 4-char value must fail a 5-byte bound only
    # via byte length, not character count.
    utf8_col = pa.array(["éé", None, "ok"], type=pa.utf8())
    table = pa.table({"name": utf8_col})
    _validate_string_columns(table, LoaderLimits(max_string_bytes=4))
    with pytest.raises(ValueError, match="string exceeding"):
        _validate_string_columns(table, LoaderLimits(max_string_bytes=3))

    # Dictionary encoding must not hide an oversized cell: the bound is on
    # the decoded value every row receives.
    dict_col = pa.array(["short", "w" * 16, "short"]).dictionary_encode()
    table = pa.table({"name": dict_col})
    _validate_string_columns(table, LoaderLimits(max_string_bytes=16))
    with pytest.raises(ValueError, match="string exceeding"):
        _validate_string_columns(table, LoaderLimits(max_string_bytes=15))

    # A dictionary over non-string values keeps the original per-cell
    # semantics (str(value) UTF-8 length).
    numbers = pa.array([123456789]).dictionary_encode()
    table = pa.table({"name": numbers})
    _validate_string_columns(table, LoaderLimits(max_string_bytes=9))
    with pytest.raises(ValueError, match="string exceeding"):
        _validate_string_columns(table, LoaderLimits(max_string_bytes=8))

    # Numeric columns are out of scope for this check entirely.
    table = pa.table({"x": pa.array([1.5, 2.5])})
    _validate_string_columns(table, LoaderLimits(max_string_bytes=1))
