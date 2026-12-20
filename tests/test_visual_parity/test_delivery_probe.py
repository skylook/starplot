import json
from types import SimpleNamespace

import pytest

from tools.visual_parity import delivery_probe


def _node(route, kind, *, attrs=None, props=None, anchor=None):
    return SimpleNamespace(
        route=route,
        kind=kind,
        attrs=attrs or {},
        properties=props or {},
        source_call={"anchor": anchor} if anchor else None,
    )


def test_delivery_uses_absolute_source_marker_anchor_for_nested_viewport():
    root = _node(
        (),
        "svg",
        attrs={"viewBox": "0 0 4370.0084 4370.0085"},
        props={"width": 4370.0084, "height": 4370.0085},
    )
    axes = _node(
        (1,),
        "svg",
        attrs={"viewBox": "0 0 4096 4096"},
        props={"width": 4096, "height": 4096, "x": 137.0042, "y": 137.0042},
    )
    group = _node((1, 1), "g")
    member = _node((1, 1, 3), "g")
    marker = _node((1, 1, 3, 5), "circle", anchor=(3099.8481, 2787.3946))
    nodes = {n.route: n for n in [root, axes, group, member, marker]}
    target = {"route_tuple": list(marker.route), "source_route": str(marker.route)}
    actual = delivery_probe._target_source_anchor(target, nodes)
    assert actual == pytest.approx([3236.8523, 2924.3988])
    layout = {
        "x_range": [137.0042, 4233.0042],
        "y_range": [137.0043, 4233.0043],
        "axes_box_css": [137.0041961669922, 137.0041961669922, 4096, 4096],
    }
    screen = delivery_probe._probe_screen_point(
        SimpleNamespace(height=4370.0085), layout, actual
    )
    assert screen == pytest.approx([3236.852294921875, 2924.398681640625])


def test_delivery_applies_ancestor_transform_and_prefers_actual_reference_point():
    group = _node((), "g", attrs={"transform": "translate(10 20) scale(2)"})
    marker = _node((0,), "circle", anchor=(3, 4))
    nodes = {n.route: n for n in (group, marker)}
    target = {"route_tuple": marker.route, "source_route": str(marker.route)}
    assert delivery_probe._target_source_anchor(target, nodes) == (16, 28)
    target["reference_source_point"] = [16.5, 28.5]
    assert delivery_probe._target_source_anchor(target, nodes) == [16.5, 28.5]


def test_seeded_delivery_must_match_original_bound_scene(tmp_path, monkeypatch):
    def fake_run(command, **kwargs):
        assert command[-1] == "17" and kwargs["env"]["PYTHONHASHSEED"] == "17"
        (tmp_path / "_delivery_hashes.json").write_text(
            json.dumps(
                {
                    "chart": {
                        "script_export_scene_hash": "same-pair",
                        "delivery_export_scene_hash": "same-pair",
                    }
                }
            )
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(delivery_probe.subprocess, "run", fake_run)
    script = tmp_path / "chart.py"
    options = {"seed": 17, "expected_scene_hashes": {"chart": "different-original"}}
    mismatch = delivery_probe.run_delivery_export(script, tmp_path, **options)
    assert mismatch["paired_same_scene"] and not mismatch["same_scene"]
    options["expected_scene_hashes"]["chart"] = "same-pair"
    matched = delivery_probe.run_delivery_export(script, tmp_path, **options)
    assert matched["original_same_scene"] and matched["same_scene"]
    assert (
        "random.seed(seed)" in delivery_probe._RUNNER
        and "np.random.seed(seed)" in delivery_probe._RUNNER
    )
