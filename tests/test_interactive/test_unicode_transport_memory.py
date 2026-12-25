"""Dense Unicode transport avoids full-column Python string/list boxing."""

import numpy as np
import pyarrow as pa
import pytest

from starplot.interactive import arrow_transport
from starplot.interactive.arrow_transport import _string_array


@pytest.mark.parametrize("repetitions", [0, 1, 14000])
def test_unicode_builder_preserves_wire_values_without_full_list(repetitions):
    class NoBoxedList(np.ndarray):
        def tolist(self):
            raise AssertionError("full-column Unicode boxing is forbidden")

    values = np.array(
        ["", "α", "star🌟", "a\x00b", "é"] * repetitions, dtype=np.str_
    )
    reference = pa.array(values.tolist(), type=pa.string())
    actual = _string_array(values.view(NoBoxedList), "object_id")
    assert actual.equals(reference)
    assert [buffer.to_pybytes() if buffer else None for buffer in actual.buffers()] == [
        buffer.to_pybytes() if buffer else None for buffer in reference.buffers()
    ]


def test_byte_and_object_columns_retain_strict_normalization():
    values = np.array([b"\xce\xb1", None, "star"], dtype=object)
    assert _string_array(values, "name").to_pylist() == ["α", None, "star"]
    with pytest.raises(UnicodeDecodeError):
        _string_array(np.array([b"\xff"], dtype="S1"), "name")
    with pytest.raises(ValueError, match="only strings"):
        _string_array(np.array(["name", 12], dtype=object), "name")


def test_unicode_decode_boxes_only_bounded_slices(monkeypatch):
    values = np.array(["α", "a\x00b", "star🌟"] * 24000, dtype="U8")
    column = pa.chunked_array([pa.array(values.tolist())])
    decode = arrow_transport._chunked_to_pylist

    def bounded(part):
        assert len(part) <= 65536, "decoder boxed a full catalog column"
        return decode(part)

    monkeypatch.setattr(arrow_transport, "_chunked_to_pylist", bounded)
    actual = arrow_transport._arrow_to_numpy(column, values.dtype, "object_id")
    assert actual.dtype == values.dtype
    assert actual.tobytes() == values.tobytes()


@pytest.mark.parametrize("dictionary", [False, True])
def test_fixed_width_decode_checks_all_nulls_before_ascii_conversion(dictionary):
    column = pa.chunked_array([pa.array(["α"] * 65536 + [None])])
    if dictionary:
        column = column.dictionary_encode()
    with pytest.raises(ValueError, match="cannot restore nulls"):
        arrow_transport._arrow_to_numpy(column, np.dtype("S8"), "name")


def test_unused_null_dictionary_entry_does_not_reject_fixed_width_values():
    values = pa.DictionaryArray.from_arrays(pa.array([0, 0]), pa.array(["α", None]))
    restored = arrow_transport._arrow_to_numpy(pa.chunked_array([values]), np.dtype("U8"), "name")
    assert restored.tolist() == ["α", "α"]
