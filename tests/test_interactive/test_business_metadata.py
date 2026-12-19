"""Exact opt-in metadata through the genuine finalized composition path."""

import pytest

from starplot.interactive.arrow_transport import layer_to_table
from starplot.interactive.canvas import DeferredMarkerBatch
from starplot.interactive.native_walker import compile_composition
from starplot.svg import elements as e
from starplot.svg.layout import Composition, RegionPlacement


def schema():
    import importlib.util

    assert importlib.util.find_spec("starplot.interactive.business_metadata"), (
        "missing typed metadata contract"
    )
    from starplot.interactive.business_metadata import BusinessMetadataSchema

    return BusinessMetadataSchema(
        [
            {"name": "id", "kind": "safe-integer", "nullable": False},
            {"name": "hip", "kind": "safe-integer", "nullable": True},
            {"name": "hd", "kind": "safe-integer", "nullable": True},
            {"name": "proper", "kind": "string", "nullable": True},
            {"name": "ra", "kind": "number", "nullable": True},
            {"name": "dec", "kind": "number", "nullable": True},
            {"name": "mag", "kind": "number", "nullable": True},
            {"name": "object_id", "kind": "string", "nullable": False},
            {"name": "source_row", "kind": "safe-integer", "nullable": False},
            {"name": "note", "kind": "string", "nullable": False},
            {
                "name": "missing",
                "kind": "boolean-map",
                "keys": ["id", "hip", "hd", "proper", "ra", "dec", "mag"],
            },
        ]
    )


def rows():
    return [
        dict(
            id=0,
            hip=None,
            hd=None,
            proper=None,
            ra=0.0,
            dec=-12.5,
            mag=-26.7,
            object_id="original:0",
            source_row=0,
            note='<img src=x onerror="window.metadataExecuted=true">&',
            missing=dict(
                id=False, hip=True, hd=True, proper=True, ra=False, dec=False, mag=False
            ),
        ),
        dict(
            id=7,
            hip=0,
            hd=None,
            proper="",
            ra=None,
            dec=0.0,
            mag=None,
            object_id="original:7",
            source_row=1,
            note="",
            missing=dict(
                id=False, hip=False, hd=True, proper=False, ra=True, dec=False, mag=True
            ),
        ),
    ]


def composition(metadata=None, metadata_schema=None, dense=True):
    batch = DeferredMarkerBatch(
        [80, 220],
        [90, 170],
        [16, 20],
        ["red", "blue"],
        [1, 1],
        "circle",
        gid="typed-stars",
        attrs={"stroke": "none"},
        metadata=rows() if metadata is None else metadata,
        metadata_schema=schema() if metadata_schema is None else metadata_schema,
        dense=dense,
    )
    defs = e.Defs(
        children=[
            e.ClipPath(
                id="axes-clip", children=[e.Rectangle(x=0, y=0, width=320, height=240)]
            )
        ]
    )
    group = e.Group(attrs={"clip-path": "url(#axes-clip)"}, children=[batch])
    return Composition(
        e.SVG(width=320, height=240, children=[defs, group]),
        {"axes": RegionPlacement(0, 0, 320, 240)},
    )


def test_original_values_survive_normal_compile_and_arrow():
    scene = compile_composition(composition())
    layer = scene.layers[0]
    actual = layer_to_table(layer).to_pylist()
    for expected, row in zip(rows(), actual):
        assert {key: row[key] for key in expected} == expected
    assert layer.metadata_schema == schema()
    assert "_business_metadata_schema" not in layer.style


@pytest.mark.parametrize("value", ["tail\0", "left\0right", "\0\0", "", "💫𐐷"])
def test_declared_strings_preserve_nuls_and_unicode_through_normal_paths(tmp_path, value):
    from dataclasses import replace

    import pyarrow as pa

    from starplot.interactive.arrow_transport import (
        decode_layer_stream,
        encode_layer_stream,
        layer_content_hash,
    )
    from starplot.interactive.scene import ViewportRequest
    from starplot.interactive.scene_manifest import SceneManifestModel
    from starplot.interactive.scene_provider import SceneProvider
    from starplot.interactive.web_export import export_scene_html

    data = rows()
    data[0]["note"] = value
    data[1]["note"] = "ordinary"
    declared = schema()
    assert declared.snapshot_rows(data)[0]["note"] == value
    columns = declared.columns(data)
    assert columns["note"][0] == value
    assert columns["note"].dtype.kind == ("O" if value.endswith("\0") else "U")
    scene = compile_composition(composition(data, declared))
    layer = scene.layers[0]
    assert layer.data["note"][0] == value
    table = layer_to_table(layer)
    assert table["note"].to_pylist() == [value, "ordinary"]
    assert table.schema.field("note").nullable is False
    result = export_scene_html(scene, tmp_path / "nul.html")
    manifest = SceneManifestModel.model_validate_json(result.manifest_bytes)
    context = manifest.resolve_layer(layer.id)
    restored = decode_layer_stream(result.layer_bytes[layer.id], context)
    assert restored.metadata_schema == declared
    assert restored.data["note"][0] == value
    assert encode_layer_stream(restored) == result.layer_bytes[layer.id]
    provider = SceneProvider(manifest, result.manifest_bytes, result.layer_bytes)
    for x_min, x_max, expected in [(0, 120, value), (180, 320, "ordinary")]:
        request = ViewportRequest(x_min=x_min, x_max=x_max, y_min=0, y_max=240, pixel_width=320, pixel_height=240)
        payload = provider.layer(layer.id, request).body_bytes()
        subset_table = pa.ipc.open_stream(payload).read_all()
        assert subset_table["note"].to_pylist() == [expected]
        # A valid dynamic subset retains the original column's admitted dtype,
        # including an ordinary-only subset of a NUL-backed object column.
        wire = type(context.wire).model_validate({**context.wire.model_dump(mode="python"), "row_count": 1, "byte_length": len(payload), "content_hash": layer_content_hash(payload)})
        subset = decode_layer_stream(payload, replace(context, wire=wire))
        assert subset.metadata_schema == declared
        assert subset.data["note"][0] == expected


def test_opted_batch_requires_metadata_for_every_geometry_row():
    with pytest.raises(ValueError, match="same row count"):
        composition([])


def test_boolean_scalars_and_true_empty_batch_have_typed_arrow():
    import pyarrow as pa

    from starplot.interactive.business_metadata import BusinessMetadataSchema

    fields = schema().descriptors() + [
        {"name": "active", "kind": "boolean", "nullable": False},
        {"name": "optional", "kind": "boolean", "nullable": True},
    ]
    declared = BusinessMetadataSchema(fields)
    data = [{**row, "active": False, "optional": None} for row in rows()]
    source = composition(data, declared)
    table = layer_to_table(compile_composition(source).layers[0])
    assert table.schema.field("active").type == pa.bool_()
    assert table["active"].to_pylist() == [False, False]
    assert table["optional"].to_pylist() == [None, None]
    source.svg.children[1].children[0] = DeferredMarkerBatch(
        [],
        [],
        [],
        [],
        [],
        "circle",
        gid="empty-typed",
        attrs={"stroke": "none"},
        metadata=[],
        metadata_schema=declared,
        dense=True,
    )
    empty = compile_composition(source).layers[0]
    assert empty.metadata_schema == declared
    assert layer_to_table(empty).num_rows == 0
    assert layer_to_table(empty).schema.field("optional").type == pa.bool_()


@pytest.mark.parametrize("value", [True, 2**53, float("inf"), "0"])
def test_invalid_number_rejected(value):
    data = rows()
    data[0]["id"] = value
    with pytest.raises((TypeError, ValueError)):
        composition(data)


def test_normal_export_decode_reencode_preserves_schema_and_values(tmp_path):
    from starplot.interactive.arrow_transport import (
        decode_layer_stream,
        encode_layer_stream,
    )
    from starplot.interactive.scene_manifest import SceneManifestModel
    from starplot.interactive.web_export import export_scene_html

    scene = compile_composition(composition())
    result = export_scene_html(scene, tmp_path / "typed.html")
    manifest = SceneManifestModel.model_validate_json(result.manifest_bytes)
    assert manifest.minimum_loader_version == "1.5"
    original = scene.layers[0]
    encoded = encode_layer_stream(original, max_chunksize=1)
    # The regular exporter uses canonical default batch sizes.
    restored = decode_layer_stream(
        encode_layer_stream(original), manifest.resolve_layer(original.id)
    )
    assert restored.metadata_schema == schema()
    assert layer_to_table(restored).to_pylist() == layer_to_table(original).to_pylist()
    assert encode_layer_stream(restored) == encode_layer_stream(original)
    assert len(encoded) > 0


@pytest.mark.parametrize(
    "change",
    [
        lambda row: row.pop("hip"),
        lambda row: row.update(extra=1),
        lambda row: row["missing"].update(extra=False),
        lambda row: row["missing"].update(hip=1),
        lambda row: row.update(proper="x" * 65537),
    ],
)
def test_exact_row_shape_and_bounded_values(change):
    data = rows()
    change(data[0])
    with pytest.raises(ValueError):
        composition(data)


@pytest.mark.parametrize(
    "fields",
    [
        [{"name": "x", "kind": "number", "nullable": False}],
        [{"name": "constructor", "kind": "string", "nullable": False}],
        [{"name": "ra", "kind": "string", "nullable": False}],
        [{"name": "id", "kind": "safe-integer", "nullable": 1}],
        [{"name": "mask", "kind": "boolean-map", "keys": ["prototype"]}],
        [{"name": "mask", "kind": "boolean-map", "keys": ["a", "a"]}],
        [{"name": f"v{i}", "kind": "boolean", "nullable": False} for i in range(33)],
        [{"name": "list", "kind": "list", "nullable": False}],
    ],
)
def test_schema_is_bounded_and_not_generic_json(fields):
    from starplot.interactive.business_metadata import BusinessMetadataSchema

    with pytest.raises(ValueError):
        BusinessMetadataSchema(fields)


def test_capture_is_deeply_immutable_and_retains_permutation():
    data = rows()[::-1]
    source = composition(data)
    data[0]["missing"]["hip"] = True
    data[0]["id"] = 999
    layer = compile_composition(source).layers[0]
    assert layer_to_table(layer)["id"].to_pylist() == [7, 0]
    assert layer_to_table(layer)["missing"].to_pylist()[0]["hip"] is False
    with pytest.raises(TypeError):
        layer.metadata_schema.fields[0]["kind"] = "string"


def test_declared_schema_snapshot_and_numpy_scalar_values_are_owned():
    import numpy as np

    from starplot.interactive.business_metadata import BusinessMetadataSchema

    fields = schema().descriptors()
    declared = BusinessMetadataSchema(fields)
    fields[-1]["keys"].append("extra")
    fields[0]["name"] = "changed"
    assert declared == schema()
    data = rows()
    data[0]["id"] = np.int64(0)
    data[0]["missing"]["hip"] = np.bool_(True)
    data[0]["mag"] = np.float64(-26.7)
    actual = layer_to_table(
        compile_composition(composition(data, declared)).layers[0]
    ).to_pylist()
    assert actual[0]["id"] == 0 and type(actual[0]["id"]) is int
    assert actual[0]["mag"] == -26.7


def test_opted_metadata_refuses_suppression_instead_of_dropping_identity(monkeypatch):
    from starplot.interactive import scene_compiler

    monkeypatch.setattr(scene_compiler, "_METADATA_HARD_LIMIT_ROWS", 2)
    with pytest.raises(ValueError, match="cannot be suppressed"):
        compile_composition(composition())


@pytest.mark.parametrize(
    "entry",
    ["adapter-native", "adapter-generic", "native-direct", "native-direct-generic"],
)
def test_python_figure_routes_explicitly_refuse_before_construction(monkeypatch, entry):
    from dataclasses import replace

    import plotly.graph_objects as go

    from starplot.interactive.native_plotly import render_native_figure
    from starplot.interactive.plotly_adapter import PlotlySceneAdapter

    scene = compile_composition(composition(dense=False))
    if entry.endswith("generic"):
        scene = replace(
            scene,
            native_display=None,
            layers=tuple(
                replace(layer, style={"palette_id": layer.style["palette_id"]})
                for layer in scene.layers
            ),
        )
    constructed = []

    def unexpected(*args, **kwargs):
        constructed.append(True)
        raise AssertionError("must refuse before Figure/trace construction")

    monkeypatch.setattr(go, "Figure", unexpected)
    monkeypatch.setattr(go, "Scatter", unexpected)
    monkeypatch.setattr(go, "Scattergl", unexpected)
    render = (
        render_native_figure
        if entry.startswith("native-direct")
        else PlotlySceneAdapter().render
    )
    with pytest.raises(NotImplementedError, match="business metadata.*native HTML"):
        render(scene)
    assert constructed == []


def test_provider_subset_keeps_schema_and_actual_row_zero(tmp_path):
    import pyarrow as pa

    from starplot.interactive.scene import ViewportRequest
    from starplot.interactive.scene_manifest import SceneManifestModel
    from starplot.interactive.scene_provider import SceneProvider
    from starplot.interactive.web_export import export_scene_html

    scene = compile_composition(composition())
    result = export_scene_html(scene, tmp_path / "typed-provider.html")
    manifest = SceneManifestModel.model_validate_json(result.manifest_bytes)
    provider = SceneProvider(manifest, result.manifest_bytes, result.layer_bytes)
    request = ViewportRequest(
        x_min=0, x_max=120, y_min=0, y_max=240, pixel_width=320, pixel_height=240
    )
    response = provider.layer(scene.layers[0].id, request)
    actual = pa.ipc.open_stream(response.body_bytes()).read_all().to_pylist()
    assert len(actual) == 1
    assert {name: actual[0][name] for name in rows()[0]} == rows()[0]


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.update(minimum_loader_version="1.4"),
        lambda m: m["extensions"]["business_metadata"]["layers"].update(
            unknown={"fields": []}
        ),
        lambda m: m["extensions"]["business_metadata"].update(version=True),
        lambda m: m["extensions"]["business_metadata"]["layers"][m["layers"][0]["id"]][
            "fields"
        ][0].update(name="x"),
    ],
)
def test_manifest_rejects_forged_business_contract(tmp_path, change):
    import json

    from starplot.interactive.scene_manifest import SceneManifestModel
    from starplot.interactive.web_export import export_scene_html

    result = export_scene_html(
        compile_composition(composition()), tmp_path / "forged.html"
    )
    raw = json.loads(result.manifest_bytes)
    change(raw)
    with pytest.raises(ValueError):
        SceneManifestModel.model_validate(raw)


def test_all_null_zero_row_and_multi_batch_roundtrip(tmp_path):
    from dataclasses import replace

    import pyarrow as pa

    from starplot.interactive.arrow_transport import (
        decode_layer_stream,
        encode_layer_stream,
    )
    from starplot.interactive.scene import ColumnarData
    from starplot.interactive.scene_manifest import (
        CapabilitiesModel,
        build_scene_manifest,
    )

    scene = compile_composition(composition())
    for count in (0, 2):
        layer = scene.layers[0]
        columns = {name: values[:count] for name, values in layer.data.columns.items()}
        layer = replace(layer, data=ColumnarData.from_mapping(columns))
        encoded = encode_layer_stream(layer, max_chunksize=1)
        manifest = build_scene_manifest(
            scene_id="typed-test",
            layers=[layer],
            layer_bytes={layer.id: encoded},
            viewport=scene.viewport,
            coordinate_spaces={},
            clips=[],
            capabilities=CapabilitiesModel(
                viewport_query=False,
                lod=False,
                magnitude_filter=False,
                catalog_detail=True,
                max_batch_rows=250000,
            ),
            native_display=scene.native_display,
        )
        actual = decode_layer_stream(encoded, manifest.resolve_layer(layer.id))
        assert actual.metadata_schema == layer.metadata_schema
        assert layer_to_table(actual).to_pylist() == layer_to_table(layer).to_pylist()
        assert len(list(pa.ipc.open_stream(encoded))) == count


@pytest.mark.parametrize(
    "forgery",
    [
        "id-type",
        "id-null",
        "infinity",
        "unsafe-id",
        "struct-order",
        "struct-child-null",
        "struct-extra",
        "struct-child-metadata",
        "dropped-field",
        "nonnull-string-null",
        "numeric-object-dtype",
        "string-wrong-type",
        "string-short-unicode",
        "string-nul-unicode",
        "string-overwide-unicode",
        "no-extension",
    ],
)
def test_forged_arrow_business_types_validity_and_values_fail(tmp_path, forgery):
    import hashlib
    import json

    import pyarrow as pa

    from starplot.interactive.arrow_transport import (
        decode_layer_stream,
        encode_table_stream,
    )
    from starplot.interactive.scene_manifest import (
        SceneManifestModel,
        _declared_scene_hash,
    )
    from starplot.interactive.web_export import export_scene_html

    scene = compile_composition(composition())
    result = export_scene_html(scene, tmp_path / "forgery.html")
    table = layer_to_table(scene.layers[0])
    name = (
        "id"
        if forgery in {"id-type", "id-null", "unsafe-id", "numeric-object-dtype"}
        else "note"
        if forgery in {"nonnull-string-null", "string-wrong-type", "string-short-unicode", "string-nul-unicode", "string-overwide-unicode"}
        else "mag"
        if forgery == "infinity"
        else "missing"
    )
    index = table.schema.get_field_index(name)
    field = table.schema.field(index)
    if forgery == "id-type":
        array = pa.array(["0", "7"])
        field = field.with_type(pa.string())
    elif forgery == "id-null":
        array = pa.array([None, 7], type=pa.int64())
    elif forgery == "unsafe-id":
        array = pa.array([2**53, 7], type=pa.int64())
    elif forgery == "infinity":
        array = pa.array([float("inf"), None], type=pa.float64())
    elif forgery in {"string-short-unicode", "string-nul-unicode", "string-overwide-unicode"}:
        dtype = {"string-short-unicode": b"<U1", "string-nul-unicode": b"<U64", "string-overwide-unicode": b"<U65537"}[forgery]
        field = field.with_metadata({b"numpy_dtype": dtype})
        array = pa.array(["tail\0", "ordinary"], type=pa.string()) if forgery == "string-nul-unicode" else table[name]
    elif forgery in {"nonnull-string-null", "string-wrong-type", "numeric-object-dtype"}:
        field = field.with_metadata({b"numpy_dtype": b"|O"})
        if forgery == "nonnull-string-null":
            array = pa.array([None, "ordinary"], type=pa.string())
        elif forgery == "string-wrong-type":
            field = field.with_type(pa.int64())
            array = pa.array([0, 7], type=pa.int64())
        else:
            array = table[name]
    elif forgery in {
        "struct-order",
        "struct-extra",
        "struct-child-null",
        "struct-child-metadata",
    }:
        children = list(field.type)
        if forgery == "struct-order":
            children = children[::-1]
        elif forgery == "struct-extra":
            children.append(pa.field("extra", pa.bool_(), nullable=False))
        elif forgery == "struct-child-metadata":
            children[0] = children[0].with_metadata({b"unknown": b"extra"})
        values = table[name].to_pylist()
        if forgery == "struct-child-null":
            values[0]["hip"] = None
        elif forgery == "struct-extra":
            for value in values:
                value["extra"] = False
        field = field.with_type(pa.struct(children))
        array = pa.array(values, type=field.type)
    else:
        array = table[name]
    table = (
        table.drop(["proper"])
        if forgery == "dropped-field"
        else table.set_column(index, field, array)
    )
    payload = encode_table_stream(table)
    raw = json.loads(result.manifest_bytes)
    raw["layers"][0]["byte_length"] = len(payload)
    raw["layers"][0]["content_hash"] = "sha256:" + hashlib.sha256(payload).hexdigest()
    if forgery == "no-extension":
        raw["extensions"].pop("business_metadata")
    raw["content_hash"] = _declared_scene_hash(
        raw, tuple(layer["content_hash"] for layer in raw["layers"])
    )
    manifest = SceneManifestModel.model_validate(raw)
    with pytest.raises(ValueError):
        decode_layer_stream(payload, manifest.resolve_layer(scene.layers[0].id))
