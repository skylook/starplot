"""Exercise retired 0.21 plots separately from the unchanged 0.23 gallery."""

import runpy
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "legacy_v021"


@pytest.mark.parametrize(
    "stem,anchor",
    [("galaxy_custom_marker", "hip:25428"), ("horizon_sgr", "hip:69673")],
)
def test_retired_plots_preserve_star_rows_and_custom_geometry(stem, anchor):
    plot = runpy.run_path(str(FIXTURES / f"{stem}.py"))["p"]
    scene = plot.compile_scene()
    interactive = [layer for layer in scene.layers if "object_id" in layer.hover_fields]
    (stars,) = [layer for layer in interactive if layer.data["type"][0] == "star"]
    ids = stars.data["object_id"]
    assert anchor in ids
    assert all(ids)
    for field in ("ra", "dec", "magnitude"):
        np.testing.assert_array_equal(
            stars.data[field], [getattr(star, field) for star in plot.objects.stars]
        )
    if stem == "horizon_sgr":
        messier = [
            obj_id
            for layer in interactive
            if layer.data["type"][0] == "dso"
            for obj_id in layer.data["object_id"]
        ]
        assert {"m:8", "m:17", "m:20", "m:24"} <= set(messier)
        assert len(set(messier)) == len(messier)
    else:
        # Only catalog stars in this example carry metadata. The hand-drawn
        # galaxy glyphs must survive without acquiring unrelated star IDs.
        assert len(interactive) == 1
        kinds = [node["kind"] for node in scene.native_display["nodes"]]
        assert kinds.count("circle") == 7
        assert kinds.count("ellipse") == 10
        assert kinds.count("polygon") >= 7
        assert any(stars.data["name"] == "")


def test_opt_in_iss_sample_identity_preserves_original_observation_coordinates():
    source = runpy.run_path(str(FIXTURES / "optic_iss_transit.py"))
    scene = source["p"].compile_scene()
    samples = [layer for layer in scene.layers if layer.kind == "scatter"]
    assert len(samples) == 8
    expected = list(
        source["iss"].trajectory(
            source["dt"] - timedelta(seconds=3),
            source["dt"] + timedelta(seconds=5),
            step=timedelta(seconds=1),
        )
    )
    for layer, sample in zip(samples, expected, strict=True):
        assert layer.data["object_id"].tolist() == [
            f"norad:25544:{sample.observer.dt.isoformat()}"
        ]
        assert layer.data["type"].tolist() == ["satellite"]
        assert layer.data["name"].tolist() == ["ISS (ZARYA)"]
        for field in ("ra", "dec"):
            assert layer.data[field].tolist() == pytest.approx(
                [getattr(sample, field)], abs=1e-10
            )
    phases = [
        layer
        for layer in scene.layers
        if layer.kind == "polygon" and layer.hover_fields
    ]
    assert len(phases) == 3
    for layer in phases:
        assert set(layer.data["object_id"]) == {"moon"}
