"""Reuse genuinely immutable buffers without trusting read-only flags."""

import numpy as np
import pytest

from starplot.interactive.scene import ColumnarData, readonly_array


@pytest.mark.parametrize("dtype", [np.float32, np.int64, "U8", "S8"])
def test_existing_bytes_snapshot_can_be_reused(dtype):
    frozen = readonly_array(np.array([1, 2, 3], dtype=dtype))
    result = readonly_array(frozen)
    columns = ColumnarData.from_mapping({"value": frozen})

    assert np.shares_memory(result, frozen)
    assert np.shares_memory(columns["value"], frozen)
    np.testing.assert_array_equal(result, frozen)
    for escaped in [result, np.asarray(result), result.view(np.ndarray)]:
        with pytest.raises(ValueError):
            np.ndarray.setflags(escaped, write=True)


@pytest.mark.parametrize("kind", ["owned", "view", "memoryview"])
def test_read_only_mutable_owner_is_still_snapshotted(kind):
    owner = np.arange(4, dtype=np.int64)
    owner.setflags(write=False)
    source = owner if kind == "owned" else owner.view()
    if kind == "memoryview":
        source = np.frombuffer(memoryview(owner), dtype=np.int64)
    result = readonly_array(source)
    assert not np.shares_memory(result, source)
    owner.setflags(write=True)
    owner[:] = 99
    np.testing.assert_array_equal(result, np.arange(4))


def test_subclass_cannot_claim_a_fake_immutable_base():
    class SpoofedBase(np.ndarray):
        @property
        def base(self):
            return b"not the real owner"

    owner = np.arange(4)
    source = owner.view(SpoofedBase)
    source.setflags(write=False)
    result = readonly_array(source)
    assert not np.shares_memory(result, owner)
    owner[:] = 99
    np.testing.assert_array_equal(result, np.arange(4))


def test_dtype_conversion_and_noncontiguous_slice_remain_detached():
    frozen = readonly_array(np.arange(6, dtype=np.int64))
    converted = readonly_array(frozen, dtype=np.float32)
    strided = readonly_array(np.asarray(frozen)[::2])
    assert not np.shares_memory(converted, frozen)
    assert not np.shares_memory(strided, frozen)
    assert converted.dtype == np.float32
    assert strided.flags.c_contiguous
    np.testing.assert_array_equal(strided, [0, 2, 4])


def test_contiguous_immutable_slice_reuses_storage_not_array_header():
    frozen = readonly_array(np.arange(8, dtype=np.int64))
    source = np.asarray(frozen)[2:6]
    result = readonly_array(source)
    assert np.shares_memory(result, frozen)
    source.shape = (2, 2)
    source.dtype = np.int32
    assert result.shape == (4,)
    assert result.dtype == np.int64
    np.testing.assert_array_equal(result, [2, 3, 4, 5])


def test_bytearray_even_through_readonly_memoryview_is_not_reused():
    owner = bytearray(np.arange(4, dtype=np.int64).tobytes())
    source = np.frombuffer(memoryview(owner).toreadonly(), dtype=np.int64)
    result = readonly_array(source)
    assert not np.shares_memory(result, source)
    owner[:] = np.full(4, 99, dtype=np.int64).tobytes()
    np.testing.assert_array_equal(result, np.arange(4))
