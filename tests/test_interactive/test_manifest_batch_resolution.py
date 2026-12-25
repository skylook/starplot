"""Build-local resolution preserves real stream validation and context semantics."""

import sys
from collections import Counter
from dataclasses import FrozenInstanceError, replace

import numpy as np
import pyarrow as pa
import pytest
from pydantic import ValidationError

import starplot.interactive.scene_manifest as manifest_module
from starplot.interactive import arrow_transport
from starplot.interactive.business_metadata import BusinessMetadataSchema
from starplot.interactive.commands import CoordinateSpace
from starplot.interactive.scene import (
    ColumnarData,
    CoordinateEncoding,
    CoordinateEncodingKind,
    InteractionPolicy,
    SceneKind,
    SceneLayer,
)


def _layers(count):
    return tuple(
        SceneLayer(
            id=f"batch-{index:04d}",
            kind=SceneKind.SCATTER,
            zorder=index,
            load_priority=index,
            space=CoordinateSpace.DATA,
            clip_id=None,
            style={"palette_id": "batch-palette", "marker": {"line_width": index}},
            palette=("#ffffff",),
            data=ColumnarData.from_mapping(
                {
                    "x": np.array([index + 0.25, index + 0.75], dtype=np.float64),
                    "y": np.array([-index - 0.5, index + 1.5], dtype=np.float64),
                    "size": np.array([2, 4], dtype=np.float32),
                    "opacity": np.array([1, 0.5], dtype=np.float32),
                    "color_index": np.array([0, 0], dtype=np.uint8),
                    "object_id": np.array([f"{index}:a", f"{index}:b"]),
                }
            ),
            interaction=InteractionPolicy.HOVER,
            hover_fields=("object_id",),
            coordinate_encoding={
                name: CoordinateEncoding(CoordinateEncodingKind.ABSOLUTE_F64)
                for name in ("x", "y")
            },
        )
        for index in range(count)
    )


def _payloads(layers):
    return {layer.id: arrow_transport.encode_layer_stream(layer) for layer in layers}


def _build(layers, payloads):
    return manifest_module.build_scene_manifest(
        scene_id="batch-resolution",
        layers=layers,
        layer_bytes=payloads,
        viewport={},
        coordinate_spaces={"data": {}},
        clips=(),
        capabilities=manifest_module.CapabilitiesModel(
            viewport_query=False,
            lod=False,
            magnitude_filter=False,
            catalog_detail=False,
            max_batch_rows=250_000,
        ),
    )


def _observe_resolution_id_reads(monkeypatch):
    counts = Counter()
    names = {"resolve_layer", "_iter_resolved_layers"}
    filename = manifest_module.__file__

    def install(cls, kind):
        original = cls.__getattribute__

        def observed(self, name):
            if name == "id":
                frame = sys._getframe(1)
                try:
                    while frame is not None:
                        if (
                            frame.f_code.co_filename == filename
                            and frame.f_code.co_name in names
                        ):
                            counts[kind] += 1
                            break
                        frame = frame.f_back
                finally:
                    del frame
            return original(self, name)

        monkeypatch.setattr(cls, "__getattribute__", observed)

    install(manifest_module.LayerManifestModel, "layers")
    install(manifest_module.StyleAssetModel, "styles")
    install(manifest_module.PaletteAssetModel, "palettes")
    return counts


def _observe_comparisons(monkeypatch):
    calls = []
    compare = arrow_transport._layer_stream_matches

    def observed(payload, resolved, expected):
        calls.append((payload, resolved, expected))
        return compare(payload, resolved, expected)

    monkeypatch.setattr(arrow_transport, "_layer_stream_matches", observed)
    return calls


def _assert_restored(payload, context, source):
    restored = arrow_transport.decode_layer_stream(payload, context)
    assert restored.id == source.id
    assert restored.kind == source.kind
    assert restored.group_id == source.group_id
    assert restored.zorder == source.zorder
    assert restored.load_priority == source.load_priority
    assert restored.space == source.space
    assert restored.clip_id == source.clip_id
    assert restored.interaction == source.interaction
    assert restored.required == source.required
    assert restored.style == source.style
    assert restored.palette == source.palette
    assert restored.coordinate_encoding == source.coordinate_encoding
    assert restored.metadata_schema == source.metadata_schema
    assert restored.hover_fields == source.hover_fields
    assert set(restored.data.columns) == set(source.data.columns)
    for name, values in source.data.columns.items():
        assert restored.data[name].dtype == values.dtype
        np.testing.assert_array_equal(restored.data[name], values)
    return restored


def _assert_original_comparisons(calls, layers, payloads):
    assert len(calls) == len(layers)
    for (payload, context, expected), source in zip(calls, layers, strict=True):
        assert expected is source
        assert context.wire.id == source.id
        assert payload == payloads[source.id]
        assert context.metadata_schema is None
        assert context.minimum_loader_version == "1.0"
        _assert_restored(payload, context, source)


@pytest.mark.parametrize("count", [32, 64])
def test_real_build_resolves_all_assets_with_linear_id_reads(monkeypatch, count):
    layers = _layers(count)
    payloads = _payloads(layers)
    counts = _observe_resolution_id_reads(monkeypatch)
    calls = _observe_comparisons(monkeypatch)
    _build(layers, payloads)
    measured = dict(counts)
    _assert_original_comparisons(calls, layers, payloads)
    assert measured == {"layers": count, "styles": count, "palettes": 1}


def test_real_build_compares_original_streams_once_in_original_order(monkeypatch):
    layers = _layers(5)
    payloads = _payloads(layers)
    calls = _observe_comparisons(monkeypatch)
    _build(layers, payloads)
    _assert_original_comparisons(calls, layers, payloads)


def _fields():
    return [
        {"name": "id", "kind": "safe-integer", "nullable": False},
        {"name": "source_row", "kind": "safe-integer", "nullable": False},
        {"name": "hip", "kind": "number", "nullable": True},
        {"name": "proper", "kind": "string", "nullable": True},
        {"name": "object_id", "kind": "string", "nullable": False},
        {"name": "active", "kind": "boolean", "nullable": True},
        {"name": "missing", "kind": "boolean-map", "keys": ["hip", "proper"]},
    ]


def _typed_layer(base, *, fields=None, offset=0):
    schema = BusinessMetadataSchema(_fields() if fields is None else fields)
    rows = [
        {
            "id": offset,
            "source_row": offset + 2,
            "hip": None,
            "proper": None,
            "object_id": f"typed:{offset}",
            "active": None,
            "missing": {"hip": True, "proper": True},
        },
        {
            "id": offset + 1,
            "source_row": offset + 3,
            "hip": 0,
            "proper": "",
            "object_id": f"typed:{offset + 1}",
            "active": False,
            "missing": {"hip": False, "proper": False},
        },
    ]
    return replace(
        base,
        data=ColumnarData.from_mapping({**base.data.columns, **schema.columns(rows)}),
        metadata_schema=schema,
        hover_fields=tuple(field["name"] for field in schema.fields),
    )


def _assert_context_parity(context, public):
    assert context.wire is public.wire
    assert context.style == public.style
    assert context.palette == public.palette
    assert context.palette is None or type(context.palette) is tuple
    assert context.minimum_loader_version == public.minimum_loader_version
    assert context.metadata_schema == public.metadata_schema


def test_build_calls_batch_generator_once_and_compares_every_context(monkeypatch):
    layers = _layers(8)
    payloads = _payloads(layers)
    iterate = manifest_module._iter_resolved_layers
    invocations = []
    contexts = []

    def observed(manifest):
        invocations.append(manifest)
        for context in iterate(manifest):
            contexts.append(context)
            yield context

    monkeypatch.setattr(manifest_module, "_iter_resolved_layers", observed)
    calls = _observe_comparisons(monkeypatch)
    manifest = _build(layers, payloads)
    assert invocations == [manifest]
    assert len(contexts) == len(layers)
    assert all(
        context is call[1] for context, call in zip(contexts, calls, strict=True)
    )
    _assert_original_comparisons(calls, layers, payloads)


def test_batch_contexts_equal_public_resolver_for_all_asset_forms():
    sources = _layers(5)
    layers = (
        replace(sources[0], style={}, palette=None),
        replace(sources[1], style={"marker": {"line_width": 7}}, palette=None),
        sources[2],
        sources[3],
        _typed_layer(sources[4]),
    )
    payloads = _payloads(layers)
    manifest = _build(layers, payloads)
    contexts = tuple(manifest_module._iter_resolved_layers(manifest))
    assert len(contexts) == len(layers)
    for context, wire, source in zip(contexts, manifest.layers, layers, strict=True):
        assert context.wire is wire
        assert wire.id == source.id
        _assert_context_parity(context, manifest.resolve_layer(source.id))
        _assert_restored(payloads[source.id], context, source)
    for context in reversed(contexts):
        _assert_context_parity(context, manifest.resolve_layer(context.wire.id))
    assert contexts[0].style == {}
    assert contexts[0].palette is None
    assert contexts[1].palette is None
    assert all(context.metadata_schema is None for context in contexts[:-1])


def test_public_unknown_id_exception_is_unchanged():
    layers = _layers(1)
    manifest = _build(layers, _payloads(layers))
    with pytest.raises(KeyError) as error:
        manifest.resolve_layer("not-present")
    assert error.value.args == ("unknown Scene layer id: not-present",)
    assert isinstance(error.value.__cause__, StopIteration)


def test_typed_business_context_roundtrips_exact_values_and_schema():
    layers = (_typed_layer(_layers(1)[0]),)
    source = layers[0]
    payloads = _payloads(layers)
    manifest = _build(layers, payloads)
    batch = next(manifest_module._iter_resolved_layers(manifest))
    for context in (batch, manifest.resolve_layer(source.id)):
        assert context.minimum_loader_version == "1.5"
        assert context.metadata_schema.descriptors() == _fields()
        assert tuple(field["name"] for field in context.metadata_schema.fields) == source.hover_fields
        restored = _assert_restored(payloads[source.id], context, source)
        assert arrow_transport.encode_layer_stream(restored) == payloads[source.id]
        table = arrow_transport.layer_to_table(restored)
        assert table.schema.field("hip").type == pa.float64()
        assert table.schema.field("hip").nullable is True
        assert restored.data["hip"].dtype == np.dtype(object)
        assert restored.data["hip"].tolist() == [None, 0.0]
        assert type(restored.data["hip"][1]) is float
        assert restored.data["proper"].tolist() == [None, ""]
        assert restored.data["active"].tolist() == [None, False]
        assert type(restored.data["active"][1]) is bool
        for values in restored.data["missing"]:
            assert tuple(values) == ("hip", "proper")
            assert all(type(value) is bool for value in values.values())
        assert restored.data["id"].dtype == np.dtype(np.int64)
        assert restored.data["source_row"].tolist() == [2, 3]


def test_batch_contexts_remain_deeply_immutable_and_detached():
    style_input = {"palette_id": "batch-palette", "marker": {"line_width": 9}}
    fields_input = _fields()
    source = _typed_layer(replace(_layers(1)[0], style=style_input), fields=fields_input)
    manifest = _build((source,), _payloads((source,)))
    original = manifest_module.canonical_manifest_bytes(manifest)
    batch = next(manifest_module._iter_resolved_layers(manifest))
    for context in (batch, manifest.resolve_layer(source.id)):
        with pytest.raises(FrozenInstanceError):
            context.minimum_loader_version = "1.0"
        with pytest.raises(TypeError):
            context.style["marker"]["line_width"] = 100
        with pytest.raises(TypeError):
            context.palette[0] = "#000000"
        with pytest.raises(ValidationError):
            context.wire.id = "changed"
        with pytest.raises(TypeError):
            context.metadata_schema.fields[0]["name"] = "changed"
    style_input["marker"]["line_width"] = 100
    fields_input[0]["kind"] = "string"
    fields_input[-1]["keys"].append("extra")
    assert manifest_module.canonical_manifest_bytes(manifest) == original
    assert batch.style["marker"]["line_width"] == 9
    assert batch.metadata_schema.descriptors() == _fields()
    _assert_context_parity(batch, manifest.resolve_layer(source.id))


def test_interleaved_scenes_with_reused_ids_do_not_share_resolution_state():
    bases = _layers(2)
    layers_a = tuple(_typed_layer(base) for base in bases)
    fields_b = _fields()
    fields_b[2]["kind"] = "safe-integer"
    layers_b = tuple(
        _typed_layer(
            replace(
                base,
                style={"palette_id": "batch-palette", "marker": {"line_width": 99}},
                palette=("#000000",),
            ),
            fields=fields_b,
            offset=10,
        )
        for base in bases
    )
    payloads_a, payloads_b = _payloads(layers_a), _payloads(layers_b)
    manifest_a, manifest_b = _build(layers_a, payloads_a), _build(layers_b, payloads_b)
    snapshots = [
        (manifest.model_dump(mode="python"), manifest_module.canonical_manifest_bytes(manifest))
        for manifest in (manifest_a, manifest_b)
    ]
    iterator_a = manifest_module._iter_resolved_layers(manifest_a)
    iterator_b = manifest_module._iter_resolved_layers(manifest_b)
    a0, b0, a1, b1 = next(iterator_a), next(iterator_b), next(iterator_a), next(iterator_b)
    assert a0.wire.id == b0.wire.id and a1.wire.id == b1.wire.id
    assert a0.wire.style_id == b0.wire.style_id
    assert a0.style["palette_id"] == b0.style["palette_id"]
    assert a0.style != b0.style
    assert a0.palette != b0.palette
    assert a0.metadata_schema != b0.metadata_schema
    for contexts, manifest, payloads, layers in (
        ((a0, a1), manifest_a, payloads_a, layers_a),
        ((b0, b1), manifest_b, payloads_b, layers_b),
        (tuple(manifest_module._iter_resolved_layers(manifest_a)), manifest_a, payloads_a, layers_a),
    ):
        for context, source in zip(contexts, layers, strict=True):
            _assert_context_parity(context, manifest.resolve_layer(source.id))
            _assert_restored(payloads[source.id], context, source)
    assert list(iterator_a) == []
    assert list(iterator_b) == []
    for manifest, (dump, encoded) in zip((manifest_a, manifest_b), snapshots, strict=True):
        assert manifest.model_dump(mode="python") == dump
        assert manifest_module.canonical_manifest_bytes(manifest) == encoded
        assert set(dump) == {
            "schema_version", "scene_id", "content_hash", "minimum_loader_version",
            "viewport", "coordinate_spaces", "clips", "styles", "palettes",
            "layers", "capabilities", "extensions",
        }
        assert set(dump["extensions"]) == {"business_metadata"}


def test_batch_build_rejects_later_validly_encoded_source_mismatch(monkeypatch):
    layers = _layers(3)
    payloads = _payloads(layers)
    columns = dict(layers[-1].data.columns)
    columns["x"] = np.array([2.25, 100.0], dtype=np.float64)
    columns["object_id"] = np.array(["2:a", "end"])
    changed = replace(layers[-1], data=ColumnarData.from_mapping(columns))
    payloads[layers[-1].id] = arrow_transport.encode_layer_stream(changed)
    calls = _observe_comparisons(monkeypatch)
    with pytest.raises(
        ValueError,
        match="Arrow payload data does not match supplied SceneLayer 'batch-0002'",
    ):
        _build(layers, payloads)
    assert len(calls) == len(layers)
    for (payload, context, expected), source in zip(calls, layers, strict=True):
        assert expected is source
        assert context.wire.id == source.id
        assert payload == payloads[source.id]


def test_batch_build_rejects_truncated_stream(monkeypatch):
    layers = _layers(3)
    payloads = _payloads(layers)
    payloads[layers[-1].id] = payloads[layers[-1].id][:-20]
    calls = _observe_comparisons(monkeypatch)
    with pytest.raises(ValueError):
        _build(layers, payloads)
    assert [call[2] for call in calls] == list(layers)
