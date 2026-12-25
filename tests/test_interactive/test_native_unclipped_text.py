"""Explicit internal text attachment; default SVG and native text stay unchanged."""

import json
from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest

from starplot.interactive.canvas import RecordingCanvas
from starplot.interactive.native_display import validate_native_display
from starplot.interactive.native_html import preflight_native_html
from starplot.interactive.scene import ColumnarData
from starplot.interactive.scene_manifest import SceneManifestModel
from starplot.interactive.web_export import export_scene_html
from starplot.svg.elements import Group, Text
from starplot.svg.layout import Region
from tests.test_interactive.test_canvas_bridge import canvas


def attached_scene(*, anchor=(20, 30), attrs=None, parent_attrs=None):
    target = canvas(RecordingCanvas)
    text = Text(
        x=32.5,
        y=17.5,
        text="attached",
        data_anchor=anchor,
        attrs=attrs or {"font-size": 14, "fill": "blue"},
    )
    element = Group(attrs=parent_attrs, children=[text]) if parent_attrs else text
    target.layout.axes_frame = Region(
        elements=[(10, element)],
        width=target.layout.axes.width,
        height=target.layout.axes.height,
    )
    return target, text, target.compile_scene()


def test_anchor_is_immutable_and_not_svg():
    anchor = [20, 30]
    text = Text(x=32.5, y=17.5, text="attached", data_anchor=anchor)
    anchor[0] = 999
    assert text.data_anchor == (20.0, 30.0)
    assert text.render() == Text(x=32.5, y=17.5, text="attached").render()


@pytest.mark.parametrize("origin", [True, "1", complex(1), float("inf"), float("nan")])
def test_attached_origin_is_finite(origin):
    with pytest.raises(ValueError, match="data_anchor"):
        Text(x=origin, y=2, text="bad", data_anchor=(1, 2))


def test_anchor_does_not_change_text_as_path():
    attrs = {
        "font-family": "Arial, sans-serif",
        "font-weight": "400",
        "font-style": "normal",
        "font-size": "24",
    }
    assert Text(x=12.5, y=17.5, text="A", attrs=attrs, data_anchor=(0, 30)).render(
        text_as_path=True
    ) == Text(x=12.5, y=17.5, text="A", attrs=attrs).render(text_as_path=True)


def test_no_attachment_retains_version_one(tmp_path):
    target = canvas(RecordingCanvas)
    scene = target.compile_scene()
    assert scene.native_display["version"] == 1
    payload = json.loads(
        export_scene_html(scene, tmp_path / "default.html").manifest_bytes
    )
    assert payload["minimum_loader_version"] == "1.1"


@pytest.mark.parametrize(
    "anchor",
    [
        True,
        "12",
        [1],
        [1, 2, 3],
        [True, 2],
        ["1", 2],
        [1j, 2],
        [float("nan"), 2],
        [1, float("inf")],
    ],
)
def test_bad_typed_anchor(anchor):
    with pytest.raises(ValueError, match="data_anchor"):
        Text(x=1, y=2, text="bad", data_anchor=anchor)


def test_attachment_roundtrip_and_hash(tmp_path):
    _, _, scene = attached_scene()
    display = scene.native_display
    assert display["version"] == 2
    leaf = next(n for n in display["nodes"] if n["kind"] == "text")
    assert leaf["geometry"]["attachment"] == {"kind": "data", "anchor": (20.0, 30.0)}
    preflight_native_html(scene)
    payload = json.loads(
        export_scene_html(scene, tmp_path / "text.html").manifest_bytes
    )
    assert payload["minimum_loader_version"] == "1.3"
    SceneManifestModel.model_validate(payload)
    altered = deepcopy(payload)
    next(
        n
        for n in altered["extensions"]["native_display"]["nodes"]
        if n["kind"] == "text"
    )["geometry"]["attachment"]["anchor"][0] += 1
    with pytest.raises(ValueError, match="hash"):
        SceneManifestModel.model_validate(altered)
    payload["minimum_loader_version"] = "1.2"
    with pytest.raises(ValueError, match="1.3"):
        SceneManifestModel.model_validate(payload)


def test_capture_revalidates_mutable_text():
    target, text, _ = attached_scene()
    text.data_anchor = (True, 2)
    with pytest.raises(ValueError, match="data_anchor"):
        target.compile_scene()


@pytest.mark.parametrize(
    "attachment",
    [
        {"kind": "paper", "anchor": [1, 2]},
        {"kind": "data", "anchor": [True, 2]},
        {"kind": "data", "anchor": [1, 2], "extra": 0},
        {"kind": "data", "anchor": [1]},
        {"kind": "data", "anchor": [1, 2], "__proto__": {}},
    ],
)
def test_strict_attachment_wire(attachment):
    _, _, scene = attached_scene()
    from starplot.interactive.scene_manifest import _plain_json_value

    display = deepcopy(_plain_json_value(scene.native_display))
    next(n for n in display["nodes"] if n["kind"] == "text")["geometry"][
        "attachment"
    ] = attachment
    with pytest.raises(ValueError):
        validate_native_display(display, [s.id for s in scene.layers])


def test_v1_refuses_attachment():
    _, _, scene = attached_scene()
    from starplot.interactive.scene_manifest import _plain_json_value

    display = deepcopy(_plain_json_value(scene.native_display))
    display["version"] = 1
    with pytest.raises(ValueError):
        validate_native_display(display, [s.id for s in scene.layers])


@pytest.mark.parametrize(
    "attrs,parent_attrs",
    [
        ({"transform": "rotate(20)"}, None),
        (None, {"transform": "rotate(20)"}),
        (None, {"transform": "scale(2)"}),
    ],
)
def test_attachment_refuses_nontranslation(attrs, parent_attrs):
    _, _, scene = attached_scene(attrs=attrs, parent_attrs=parent_attrs)
    with pytest.raises(NotImplementedError, match="transform"):
        preflight_native_html(scene)


def test_figure_refuses_attachment():
    from starplot.interactive.native_plotly import render_native_figure

    _, _, scene = attached_scene()
    with pytest.raises(NotImplementedError, match="attachment"):
        render_native_figure(scene)


@pytest.mark.parametrize(
    "field,value",
    [
        ("rotation", 1),
        ("x_offset", 1),
        ("y_offset", 1),
        ("text", "forged"),
        ("x", float("nan")),
        ("y", 1e6),
    ],
)
def test_finalized_attachment_columns_refuse_mismatch(field, value):
    _, _, scene = attached_scene()
    layer = next(layer for layer in scene.layers if layer.kind.value == "text")
    columns = dict(layer.data.columns)
    columns[field] = np.asarray([value])
    changed = replace(layer, data=ColumnarData(columns=columns, row_count=1))
    forged = replace(
        scene, layers=tuple(changed if s.id == layer.id else s for s in scene.layers)
    )
    with pytest.raises(NotImplementedError, match="attachment"):
        preflight_native_html(forged)


def test_inherited_clip_is_not_bypassed():
    target = canvas(RecordingCanvas)
    target.layout.axes.elements.append(
        (
            10,
            Group(
                children=[
                    Text(
                        x=20,
                        y=30,
                        text="clipped",
                        data_anchor=(20, 30),
                        attrs={"font-size": 14},
                    )
                ]
            ),
        )
    )
    with pytest.raises(NotImplementedError, match="unclipped"):
        preflight_native_html(target.compile_scene())


def test_mixed_paper_opacity_keeps_group_and_leaf_order():
    target, _, _ = attached_scene(parent_attrs={"opacity": 0.6})
    group = target.layout.axes_frame.elements[0][1]
    group.children.append(Text(x=10, y=10, text="fixed", attrs={"font-size": 14}))
    scene = target.compile_scene()
    preflight_native_html(scene)
    nodes = scene.native_display["nodes"]
    container = next(
        node
        for node in nodes
        if node["kind"] == "group" and node["attrs"].get("opacity") == 0.6
    )
    children = [node for node in nodes if node["parent"] == container["id"]]
    assert [node["geometry"]["text"] for node in children] == ["attached", "fixed"]
    assert "attachment" in children[0]["geometry"]
    assert "attachment" not in children[1]["geometry"]
