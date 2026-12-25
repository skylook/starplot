"""Arrow decoding seals each column before retaining the next mutable buffer."""

import weakref

import numpy as np
import pytest

from starplot.interactive import arrow_transport
from starplot.interactive.commands import CoordinateSpace
from starplot.interactive.scene import (
    ColumnarData,
    CoordinateEncoding,
    CoordinateEncodingKind,
    SceneKind,
    SceneLayer,
)
from starplot.interactive.scene_manifest import CapabilitiesModel, build_scene_manifest


@pytest.mark.parametrize("identity_dtype", ["U8", "S8", object])
@pytest.mark.parametrize("max_chunksize", [1, 3])
def test_decode_releases_mutable_column_before_decoding_next(
    monkeypatch, identity_dtype, max_chunksize
):
    layer = SceneLayer(
        id="snapshot-lifetime",
        kind=SceneKind.SCATTER,
        zorder=1,
        load_priority=1,
        space=CoordinateSpace.DATA,
        clip_id=None,
        style={"palette_id": "snapshot-palette"},
        data=ColumnarData.from_mapping(
            {
                "x": np.array([0.0, 1.0, 2.0], dtype=np.float64),
                "y": np.array([3.0, 4.0, 5.0], dtype=np.float64),
                "size": np.array([2.0, 4.0, 6.0], dtype=np.float32),
                "color_index": np.array([0, 0, 0], dtype=np.uint8),
                "opacity": np.array([1.0, 0.5, 1.0], dtype=np.float32),
                "object_id": np.array(
                    ["star:1", None if identity_dtype is object else "star:2", "star:3"],
                    dtype=identity_dtype,
                ),
                "name": np.array(["α", "a\0b", "β"], dtype="U3"),
            }
        ),
        coordinate_encoding={
            name: CoordinateEncoding(CoordinateEncodingKind.ABSOLUTE_F64)
            for name in ("x", "y")
        },
        palette=("#ffffff",),
    )
    # Multiple IPC batches force numeric reconstruction to allocate; the single
    # batch case also covers borrowing Arrow buffers alongside mutable strings.
    payload = arrow_transport.encode_table_stream(
        arrow_transport.layer_to_table(layer), max_chunksize=max_chunksize
    )
    manifest = build_scene_manifest(
        scene_id="snapshot-lifetime",
        layers=(layer,),
        layer_bytes={layer.id: payload},
        viewport={},
        coordinate_spaces={"data": {}},
        clips=(),
        capabilities=CapabilitiesModel(
            viewport_query=False,
            lod=False,
            magnitude_filter=False,
            catalog_detail=False,
            max_batch_rows=100,
        ),
    )
    decode = arrow_transport._arrow_to_numpy
    mutable_buffers = []
    decoded_names = []

    def observed_decode(column, dtype, name):
        assert all(ref() is None for ref in mutable_buffers), (
            "previous mutable decoded buffers survived into the next column"
        )
        result = decode(column, dtype, name)
        if result.flags.writeable:
            mutable_buffers.append(weakref.ref(result))
        decoded_names.append(name)
        return result

    monkeypatch.setattr(arrow_transport, "_arrow_to_numpy", observed_decode)
    restored = arrow_transport.decode_layer_stream(
        payload, manifest.resolve_layer(layer.id)
    )
    assert set(decoded_names) == set(layer.data.columns)
    assert mutable_buffers
    assert all(ref() is None for ref in mutable_buffers)
    for name, expected in layer.data.columns.items():
        actual = restored.data[name]
        assert actual.dtype == expected.dtype
        np.testing.assert_array_equal(actual, expected)
        assert not actual.flags.writeable
        if not actual.dtype.hasobject:
            assert actual.tobytes() == expected.tobytes()
            with pytest.raises(ValueError):
                np.ndarray.setflags(actual, write=True)
