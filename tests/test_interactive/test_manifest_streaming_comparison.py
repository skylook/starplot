"""Complete manifest roundtrip checks must not reconstruct whole catalog arrays."""

from collections import defaultdict
from dataclasses import replace

import numpy as np
import pyarrow as pa
import pytest

import starplot.interactive.scene as scene_module
from starplot.interactive import arrow_transport
from starplot.interactive.commands import CoordinateSpace
from starplot.interactive.scene import (
    ColumnarData,
    CoordinateEncoding,
    CoordinateEncodingKind,
    InteractionPolicy,
    SceneKind,
    SceneLayer,
)
from starplot.interactive.scene_manifest import CapabilitiesModel, build_scene_manifest


def _layer(rows):
    columns = {
        "x": np.arange(rows, dtype=np.float64),
        "y": np.arange(rows, dtype=np.float64) * -0.5,
        "size": np.resize(np.array([2, 4, 6], dtype=np.float32), rows),
        "color_index": np.zeros(rows, dtype=np.uint8),
        "opacity": np.resize(np.array([1, 0.5], dtype=np.float32), rows),
        "object_id": np.resize(np.array(["star:α", "a\0b", None], dtype=object), rows),
        "name": np.resize(np.array(["α", "a\0b", "β"], dtype="U3"), rows),
        "magnitude": np.resize(np.array([np.nan, 1, 2], dtype=np.float64), rows),
    }
    return SceneLayer(
        id="bounded-roundtrip",
        kind=SceneKind.SCATTER,
        zorder=1,
        load_priority=1,
        space=CoordinateSpace.DATA,
        clip_id=None,
        style={"palette_id": "roundtrip-palette", "marker": {"line_width": 0}},
        data=ColumnarData.from_mapping(columns),
        interaction=InteractionPolicy.HOVER_AND_DETAIL,
        hover_fields=("name", "object_id", "magnitude"),
        coordinate_encoding={
            name: CoordinateEncoding(CoordinateEncodingKind.ABSOLUTE_F64)
            for name in ("x", "y")
        },
        palette=("#ffffff",),
    )


def _manifest(layer, payload):
    return build_scene_manifest(
        scene_id="bounded-roundtrip",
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
            max_batch_rows=250_000,
        ),
    )


@pytest.mark.parametrize("rows", [0, 3, 65539])
@pytest.mark.parametrize("style_dictionaries", [False, True])
def test_roundtrip_decodes_every_row_in_bounded_slices(
    monkeypatch, rows, style_dictionaries
):
    layer = _layer(rows)
    payload = arrow_transport.encode_layer_stream(
        layer, max_chunksize=10001, enable_style_dictionaries=style_dictionaries
    )
    decode = arrow_transport._arrow_to_numpy
    checked = defaultdict(int)

    def observed_decode(column, dtype, name):
        assert len(column) <= 65536, "manifest validation decoded a whole large column"
        checked[name] += len(column)
        return decode(column, dtype, name)

    monkeypatch.setattr(arrow_transport, "_arrow_to_numpy", observed_decode)
    manifest = _manifest(layer, payload)
    assert manifest.layers[0].row_count == rows
    assert dict(checked) == {name: rows for name in layer.data.columns}


def test_roundtrip_rejects_validly_encoded_last_row_difference():
    source = _layer(65539)
    columns = dict(source.data.columns)
    names = columns["name"].copy()
    names[-1] = "end"
    columns["name"] = names
    changed = replace(source, data=ColumnarData.from_mapping(columns))
    payload = arrow_transport.encode_layer_stream(changed, max_chunksize=10001)
    with pytest.raises(ValueError, match="payload data does not match"):
        _manifest(source, payload)


def test_mismatch_does_not_skip_later_numeric_null_validation():
    source = _layer(65539)
    table = arrow_transport.layer_to_table(source)
    xs = source.data["x"].copy()
    xs[0] = -10
    table = table.set_column(0, table.schema.field("x"), pa.array(xs))
    magnitudes = source.data["magnitude"].tolist()
    magnitudes[-1] = None
    index = table.schema.get_field_index("magnitude")
    table = table.set_column(
        index, table.schema.field(index), pa.array(magnitudes, type=pa.float64())
    )
    payload = arrow_transport.encode_table_stream(table, max_chunksize=10001)
    with pytest.raises(ValueError, match="numeric field 'magnitude' cannot contain nulls"):
        _manifest(source, payload)


def test_comparison_does_not_snapshot_the_entire_expected_object_column(monkeypatch):
    source = _layer(3)
    payload = arrow_transport.encode_layer_stream(source)
    original = scene_module._ColumnMapping.__getitem__

    def no_object_snapshot(mapping, name):
        assert name != "object_id", "comparison copied the entire expected object column"
        return original(mapping, name)

    monkeypatch.setattr(scene_module._ColumnMapping, "__getitem__", no_object_snapshot)
    _manifest(source, payload)
