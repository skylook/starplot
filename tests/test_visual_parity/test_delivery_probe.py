import json
from copy import deepcopy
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


def _physical(kind, point, time):
    return {
        "type": kind,
        "is_trusted": True,
        "timestamp": time,
        "clientX": point[0],
        "clientY": point[1],
    }


def _ground_fixture():
    path = "examples/horizon_gradient.py"
    capture = SimpleNamespace(
        ordinal=0, height=250, source=SimpleNamespace(original=path)
    )
    initial = {
        "key": [path, 0, "inline", 1, "initial"],
        "frame": {"axes_box_source_css": [60, 50, 200, 100]},
        "observation": {"x_range": [10, 110], "y_range": [70, 170]},
        "identity": [
            {
                "source_route": "(1, 2)",
                "observed_event": {"type": "hover"},
                "expected_css": [160, 100],
            }
        ],
    }
    targets = [{"source_route": "(1, 2)"}]
    for field, (target_id, route), point in (
        ("ground_occlusion", ("m:83", (1, 1, 5, 0)), [180, 110]),
        ("ground_star_occlusion", ("hip:93015", (1, 1, 10, 658)), [200, 120]),
    ):
        initial[field] = {
            "target_id": target_id,
            "source_route": list(route),
            "hit_stack": [[1, 1, 16], list(route)],
            "point": point,
            "hover": {"emitted": [], "physical": [_physical("pointermove", point, 1)]},
            "click": {
                "emitted": [],
                "physical": [
                    _physical("pointerdown", point, 2),
                    _physical("pointerup", point, 3),
                ],
            },
        }
        targets.append(
            {
                "source_route": str(route),
                "route_tuple": route,
                "expected_metadata": {"object_id": target_id},
            }
        )
    return capture, initial, targets


def test_delivery_binds_both_ground_controls_alongside_positive_reference():
    from tools.visual_parity import harness

    capture, initial, targets = _ground_fixture()
    snapshot = deepcopy((initial, targets))
    bound = harness.bind_delivery_reference_points(capture, [initial], targets)
    assert len(bound) == 3
    assert bound[0]["reference_source_point"] == pytest.approx([60, 130])
    assert "ground_negative_reference" not in bound[0]
    for target, field, source_point in zip(
        bound[1:],
        ("ground_occlusion", "ground_star_occlusion"),
        ([70, 140], [80, 150]),
        strict=True,
    ):
        assert target["reference_source_point"] == pytest.approx(source_point)
        assert target["ground_negative_reference"] == {
            "field": field,
            "proof": initial[field],
        }
        delivered = [250, 160]
        recorded = delivery_probe._delivery_ground_record(capture, target, delivered)
        assert recorded["inline_reference_proof"] == initial[field]
        assert recorded["point"] == delivered
        assert recorded["reference_source_point"] == pytest.approx(source_point)
    assert (initial, targets) == snapshot


@pytest.mark.parametrize(
    "change",
    [
        lambda cell, targets: cell.pop("ground_occlusion"),
        lambda cell, targets: cell["ground_occlusion"].update(
            hit_stack=[[1, 1, 15], [1, 1, 5, 0]]
        ),
        lambda cell, targets: cell["ground_star_occlusion"]["hover"]["emitted"].append(
            {"type": "hover"}
        ),
        lambda cell, targets: cell["ground_occlusion"]["click"]["physical"][1].update(
            is_trusted=False
        ),
        lambda cell, targets: targets[1]["expected_metadata"].update(
            object_id="unrelated"
        ),
        lambda cell, targets: cell["key"].__setitem__(0, "examples/map.py"),
        lambda cell, targets: targets.pop(),
        lambda cell, targets: cell["identity"].append(
            {
                "source_route": "(1, 1, 5, 0)",
                "observed_event": {"type": "hover"},
                "expected_css": [180, 110],
            }
        ),
    ],
)
def test_delivery_refuses_missing_tampered_or_unselected_ground_proof(change):
    from tools.visual_parity import harness

    capture, initial, targets = _ground_fixture()
    change(initial, targets)
    with pytest.raises(ValueError, match="ground|negative"):
        harness.bind_delivery_reference_points(capture, [initial], targets)


def test_delivery_negative_requires_actual_silent_trusted_hover_and_ordered_click():
    from tools.visual_parity import harness

    capture, initial, targets = _ground_fixture()
    target = harness.bind_delivery_reference_points(capture, [initial], targets)[1]
    point = [230, 190]
    record = delivery_probe._delivery_ground_record(capture, target, point)
    record["hover"] = delivery_probe._delivery_negative_probe(
        point, [], [_physical("pointermove", point, 1)]
    )
    record["click"] = delivery_probe._delivery_negative_probe(
        point,
        [],
        [_physical("pointerdown", point, 2), _physical("pointerup", point, 3)],
    )
    assert delivery_probe._delivery_negative_passes(record, navigation_unchanged=True)
    assert not delivery_probe._delivery_negative_passes(
        record, navigation_unchanged=False
    )
    for change in (
        lambda r: r["hover"]["emitted"].append(
            {"type": "hover", "metadata": {"object_id": "unrelated"}}
        ),
        lambda r: r["click"]["physical"].reverse(),
        lambda r: r["click"]["physical"][1].update(is_trusted=False),
        lambda r: r["click"]["physical"][1].update(clientX=233),
    ):
        bad = deepcopy(record)
        change(bad)
        assert not delivery_probe._delivery_negative_passes(
            bad, navigation_unchanged=True
        )


def test_delivery_reset_requests_integer_midpoint_for_trusted_mouse_event():
    observed = {"axes_box_css": [186.7312, 186.7312, 4096, 2692.2712]}
    requested = delivery_probe._delivery_drag_origin(observed)
    assert requested == (2235, 1533)
    assert all(type(v) is int for v in requested)
    event = _physical("dblclick", requested, 42)
    assert delivery_probe.judge._physical_valid([event], xy=requested)
    # The original fractional request failed this exact gate after the
    # browser truncated both MouseEvent axes; the threshold stays unchanged.
    assert not delivery_probe.judge._physical_valid(
        [_physical("dblclick", [2234, 1532], 42)], xy=[2234.7312, 1532.8668]
    )
