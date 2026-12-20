"""The Scene foundation must not restore the retired rendering dependencies."""

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest


def test_scene_foundation_without_legacy_renderers():
    program = '''
import builtins
import sys
original_import = builtins.__import__
def block_legacy(name, *args, **kwargs):
    if name.split(".")[0] in {"matplotlib", "cartopy", "plotly", "kaleido"}:
        raise ImportError("legacy renderer blocked: " + name)
    return original_import(name, *args, **kwargs)
builtins.__import__ = block_legacy
from starplot.interactive import DrawingRecorder, ScenePackage, encode_layer_stream
from starplot.interactive.scene_compiler import encode_palette
assert DrawingRecorder().commands == []
assert encode_palette(["red"], 1).palette == ("#ff0000",)
assert not any(name.split(".")[0] in {"matplotlib", "cartopy", "plotly", "kaleido"} for name in sys.modules)
'''
    result = subprocess.run(
        [sys.executable, "-c", program], env=os.environ.copy(),
        capture_output=True, text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_public_plot_families_import_without_optional_renderers():
    program = '''
import builtins
import sys
original_import = builtins.__import__
blocked = {"matplotlib", "cartopy", "plotly", "kaleido"}
def block_optional(name, *args, **kwargs):
    if name.split('.')[0] in blocked:
        raise ImportError("optional renderer blocked: " + name)
    return original_import(name, *args, **kwargs)
builtins.__import__ = block_optional
import starplot
families = ("MapPlot", "ZenithPlot", "HorizonPlot", "OpticPlot", "GalaxyPlot")
assert starplot.__version__ == "0.23.1"
assert "starplot.interactive" not in sys.modules
native = [getattr(starplot, name) for name in families]
assert all(callable(getattr(cls, "export", None)) for cls in native)
import starplot.interactive as interactive
for name, cls in zip(families, native):
    candidate = getattr(interactive, "Interactive" + name)
    assert issubclass(candidate, cls)
    assert candidate.export is cls.export
    assert callable(candidate.export_html) and callable(candidate.compile_scene)
assert not any(name.split('.')[0] in blocked for name in sys.modules)
'''
    result = subprocess.run(
        [sys.executable, "-c", program], env=os.environ.copy(),
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("color,hex_color,alpha", [
    ("red", "#ff0000", 1.0),
    ("#123", "#112233", 1.0),
    ("#1234", "#112233", 4 / 15),
    ("#12345680", "#123456", 128 / 255),
    ("rgba(127.5, 2.5, 254.5, 0.25)", "#8002fe", 0.25),
    ("rgb(1, 2, 3)", "#010203", 1.0),
    ("transparent", "#000000", 0.0),
    ("none", "#000000", 0.0),
])
def test_palette_color_semantics(color, hex_color, alpha):
    from starplot.interactive.scene_compiler import encode_palette

    palette = encode_palette([color], 0.5)
    assert palette.palette == (hex_color,)
    np.testing.assert_allclose(palette.opacity, [alpha * 0.5])


def test_interactive_extra_pins_reviewed_plotly_runtime():
    project = Path(__file__).resolve().parents[2] / "pyproject.toml"
    assert '"plotly==6.5.2"' in project.read_text()
