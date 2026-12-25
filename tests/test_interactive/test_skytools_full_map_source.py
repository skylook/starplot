"""Fixed full-map source capture, independent of a local Skytools checkout."""

import csv
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

MODULE = Path(__file__).parents[2] / "benchmarks/skytools_full_map_source.py"


def test_capture_callable_available():
    spec = importlib.util.spec_from_file_location("full_map_source", MODULE)
    module = None
    if MODULE.exists():
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    assert callable(getattr(module, "capture_full_map_calls", None))


@pytest.fixture
def source():
    spec = importlib.util.spec_from_file_location("full_map_source", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_source_hash_and_missing_inputs(source, tmp_path):
    with pytest.raises(FileNotFoundError):
        source.fingerprint_files(tmp_path, {"missing": "0" * 64})
    (tmp_path / "input").write_text("changed")
    with pytest.raises(ValueError, match="hash"):
        source.fingerprint_files(tmp_path, {"input": "0" * 64})


def fixture_functions(source):
    return "\n".join(
        f"def {name}({', '.join(args)}{', **kwargs' if name == 'plot_line_segment_with_meridian' else ''}):\n    pass\n"
        for name, args in source.SIGNATURES.items()
    )


@pytest.mark.parametrize(
    "mutation", ["missing", "duplicate", "async", "decorated", "default", "signature"]
)
def test_extraction_rejects_shape_drift(source, mutation):
    text = fixture_functions(source)
    if mutation == "missing":
        text = text.replace("def plot_star(", "def other(")
    elif mutation == "duplicate":
        text += "\ndef plot_star(ax, star, config):\n    pass\n"
    elif mutation == "async":
        text = text.replace("def plot_star", "async def plot_star")
    elif mutation == "decorated":
        text = text.replace("def plot_star", "@unknown\ndef plot_star")
    elif mutation == "default":
        text = text.replace("ax, star, config", "ax, star, config=None")
    else:
        text = text.replace("ax, star, config", "ax, config")
    with pytest.raises(ValueError):
        source.extract_helpers(
            text, "fixture.py", {}, hashlib.sha256(text.encode()).hexdigest()
        )


def test_extraction_does_not_execute_top_level(source):
    text = "raise RuntimeError('top level')\n" + fixture_functions(source)
    helpers, hashes = source.extract_helpers(
        text, "fixture.py", {}, hashlib.sha256(text.encode()).hexdigest()
    )
    assert set(hashes) == set(source.SIGNATURES)
    assert helpers["plot_star"].__code__.co_filename == "fixture.py"
    with pytest.raises(ValueError, match="hash"):
        source.extract_helpers(text, "fixture.py", {}, "bad")


def test_strict_sink(source):
    sink = source.CallSink()
    sink.category = "stars"
    sink.identity = "hyg:0"
    sink.scatter(0, 0, s=30, color="white", alpha=0.8)
    assert sink.scatter_calls[0]["object_id"] == "hyg:0"
    with pytest.raises(TypeError):
        sink.scatter(0, 0, s=30, color="white", alpha=0.8, transform="oops")
    with pytest.raises(TypeError):
        sink.plot([0, 1], [0, 1], color="white", alpha=0.8)
    with pytest.raises(AttributeError):
        sink.set_xlim(0, 360)
    with pytest.raises(ValueError):
        sink.scatter(float("nan"), 0, s=30, color="white", alpha=0.8)


@pytest.mark.parametrize(
    "ids", [[None], [float("nan")], [float("inf")], [1.5], [2, 2], [True]]
)
def test_invalid_ids(source, ids):
    rows = [dict(id=i, hip=None, hd=None, proper="", ra=1, dec=2, mag=3) for i in ids]
    with pytest.raises(ValueError, match="identity"):
        source.source_records(rows)


def test_identity_order_and_missing_masks(source):
    rows = [
        dict(id=i, hip=float("nan"), hd=float("nan"), proper="", ra=1, dec=2, mag=3)
        for i in [7, 0, 3]
    ]
    result = source.source_records(rows)
    assert [row["object_id"] for row in result] == ["hyg:7", "hyg:0", "hyg:3"]
    assert result[1]["hip"] is None
    assert result[1]["missing"]["hd"]
    json.dumps(result, allow_nan=False)


def test_empty_swallowed_loader_fails(source):
    with pytest.raises(ValueError, match="empty"):
        source.validate_constellations({"lines": {}, "bounds": [1], "info": [1]})


@pytest.mark.parametrize(
    "action", ["write", "network", "mkdir", "remove", "rename", "subprocess", "import"]
)
def test_isolated_guards(source, tmp_path, action):
    protected = tmp_path / "protected"
    protected.mkdir()
    (protected / "keep").write_text("keep")
    actions = {
        "write": "(root/'new').write_text('bad')",
        "network": "socket.socket().connect(('127.0.0.1', 9))",
        "mkdir": "(root/'new').mkdir()",
        "remove": "(root/'keep').unlink()",
        "rename": "(root/'keep').rename(root/'new')",
        "subprocess": "subprocess.run([sys.executable, '-V'])",
        "import": "__import__('matplotlib')",
    }
    script = f"""
import importlib.util, pathlib, sys, socket, subprocess, json
spec=importlib.util.spec_from_file_location('source', {str(MODULE)!r})
m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
root=pathlib.Path({str(protected)!r})
guard=m.ExecutionGuard(pathlib.Path({str(tmp_path / "out")!r}), root)
sys.addaudithook(guard)
try:
    {actions[action]}
except (PermissionError, ImportError):
    print(json.dumps(guard.attempts))
else:
    raise AssertionError('guard did not refuse')
"""
    run = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert json.loads(run.stdout)[0]["event"]
    assert (protected / "keep").read_text() == "keep"
    assert not (protected / "new").exists()


def test_fixed_date_and_capture_is_child_only(source, tmp_path):
    with pytest.raises(ValueError, match="date"):
        source.capture_full_map_calls(tmp_path, "2020-01-01")
    with pytest.raises(RuntimeError, match="child"):
        source.capture_full_map_calls(tmp_path, source.WHEN)


def test_optional_actual_source(source):
    root = os.environ.get("STARPLOT_FULL_MAP_SOURCE_ROOT")
    if root is None:
        pytest.skip("explicit STARPLOT_FULL_MAP_SOURCE_ROOT opt-in only")
    interpreter = os.environ["STARPLOT_FULL_MAP_SOURCE_PYTHON"]
    result = source.run_capture(
        Path(root),
        source.WHEN,
        Path(os.environ["STARPLOT_FULL_MAP_SOURCE_OUTPUT"]),
        interpreter,
    )
    snapshot = json.loads((result / "snapshot.json").read_text())
    assert len(snapshot["stars"]) == 5071
    assert len(snapshot["lines"]) == 2466
    assert len(snapshot["annotations"]) == 114
    assert (
        snapshot["source_fingerprints"]["before"]
        == snapshot["source_fingerprints"]["after"]
    )
    assert snapshot["import_audit"]["forbidden_modules"] == []
    assert snapshot["import_audit"]["urllib3_ipv6_probe_fallback"]
    assert all(
        attempt["expected_refused_probe"]
        and attempt["outcome"] == "REFUSED_BEFORE_EFFECT"
        for attempt in snapshot["guard"]["prohibited_attempts"]
    )
    assert len(snapshot["guard"]["prohibited_attempts"]) <= 1
    assert sum(row["hip"] is None for row in snapshot["stars"]) == 30
    assert len({row["object_id"] for row in snapshot["stars"]}) == 5071
    assert snapshot["stars"][0]["object_id"] == "hyg:0"
    assert any(
        call["object_id"] == "hyg:118360" and call["text"] == "HD nan"
        for call in snapshot["annotations"]
    )
    # Independent stdlib CSV view checks every retained original identity and
    # its ordinal/coordinates, not another call through the actual loader.
    with (Path(root) / source.PREFIX / "data/hyg_v38.csv").open() as stream:
        rows = [row for row in csv.DictReader(stream) if float(row["mag"]) <= 6]
    for index, (raw, record, scatter) in enumerate(
        zip(rows, snapshot["stars"], snapshot["scatter"], strict=True)
    ):
        assert record["id"] == int(raw["id"])
        assert record["source_row"] == index
        assert record["object_id"] == scatter["object_id"] == f"hyg:{raw['id']}"
        assert (
            record["ra"]
            == scatter["x"]
            == pytest.approx(float(raw["ra"]) * 15, abs=1e-11)
        )
        assert (
            record["dec"] == scatter["y"] == pytest.approx(float(raw["dec"]), abs=1e-11)
        )
    assert json.loads((result / "integrity.json").read_text())["status"] == "UNCHANGED"


# Frozen unchanged source segments, not replacement equations. The original
# plotting file is bound by PLOTTING_SHA; runtime always reads the actual file.
PLOTTING_HELPERS = r'''def plot_stars(ax: Axes, stars: pd.DataFrame, config: StarMapConfig):
    """Plot stars on the map.

    Args:
        ax: Matplotlib axes
        stars: DataFrame containing star data with columns:
              - ra: Right ascension in degrees
              - dec: Declination in degrees
              - mag: Visual magnitude
        config: StarMapConfig object containing configuration
    """
    for _, star in stars.iterrows():
        plot_star(ax, star, config)

def plot_star(ax: Axes, star: pd.Series, config: StarMapConfig) -> None:
    """Plot a single star on the map.

    Args:
        ax: Matplotlib axes
        star: Star data series
        config: Star map configuration
    """
    # Calculate star size based on magnitude
    magnitude = float(star['mag'])
    size = np.clip(config.star.max_size * (1 - magnitude/config.star.magnitude_scale),
                  config.star.min_size, config.star.max_size)

    # Plot the star
    ax.scatter(float(star['ra']), float(star['dec']),
              s=size, color=config.colors.star, alpha=config.alpha.star)

    # Add label for bright stars
    if magnitude <= config.star.bright_magnitude:
        label = star.get('proper', '')
        if not label and 'hd' in star:
            label = f"HD {star['hd']}"

        if label:
            ax.annotate(label,
                       (float(star['ra']), float(star['dec'])),
                       xytext=(3, 3), textcoords='offset points',
                       fontsize=config.star.label_size,
                       color=config.colors.bright_star_label,
                       alpha=config.alpha.star)

def plot_line_segment_with_meridian(ax: Axes, ra1: float, dec1: float, ra2: float, dec2: float, **kwargs) -> None:
    """Plot a line segment with proper handling of meridian crossing.

    Args:
        ax: Matplotlib axes
        ra1: Right ascension of first point
        dec1: Declination of first point
        ra2: Right ascension of second point
        dec2: Declination of second point
        **kwargs: Additional arguments to pass to plot
    """
    from .coordinate_utils import calculate_line_intersection_with_meridian, normalize_ra

    # Normalize RAs to 0-360 range
    ra1 = normalize_ra(ra1)
    ra2 = normalize_ra(ra2)

    # Check if we need to draw across the meridian
    if abs(ra1 - ra2) > 180:
        # Find intersection with 0° meridian
        dec_at_zero = calculate_line_intersection_with_meridian(ra1, dec1, ra2, dec2, 0.0)
        if dec_at_zero is not None:
            # Draw from first point to meridian
            if ra1 > ra2:
                ax.plot([ra1, 360], [dec1, dec_at_zero], **kwargs)
                ax.plot([0, ra2], [dec_at_zero, dec2], **kwargs)
            else:
                ax.plot([ra1, 0], [dec1, dec_at_zero], **kwargs)
                ax.plot([360, ra2], [dec_at_zero, dec2], **kwargs)
    else:
        # No meridian crossing, plot normally
        ax.plot([ra1, ra2], [dec1, dec2], **kwargs)

def plot_constellation_lines(ax: Axes, data: Dict[str, Any], config: StarMapConfig) -> None:
    """Plot constellation lines.

    Args:
        ax: Matplotlib axes
        data: Constellation data
        config: Star map configuration
    """
    lines = data['lines']
    for constellation in lines:
        # Get line color based on whether it's an ecliptic constellation
        is_ecliptic = constellation in data['ecliptic']
        line_color = (config.colors.ecliptic_constellation if is_ecliptic
                     else config.colors.constellation_line)

        # Plot each line segment
        for line_group in lines[constellation]:
            for i in range(len(line_group) - 1):
                plot_line_segment_with_meridian(
                    ax, line_group[i][0], line_group[i][1],
                    line_group[i+1][0], line_group[i+1][1],
                    color=line_color,
                    alpha=config.alpha.constellation_line,
                    **config.styles.constellation_line
                )

def plot_constellation_boundaries(ax: Axes, data: Dict[str, Any], config: StarMapConfig) -> None:
    """Plot constellation boundaries.

    Args:
        ax: Matplotlib axes
        data: Constellation data
        config: Star map configuration
    """
    bounds = data['bounds']
    for boundary in bounds:
        # Each boundary is a list of points
        for i in range(len(boundary) - 1):
            plot_line_segment_with_meridian(
                ax, boundary[i][0], boundary[i][1],
                boundary[i+1][0], boundary[i+1][1],
                color=config.colors.constellation_boundary,
                alpha=config.alpha.constellation_boundary,
                **config.styles.constellation_boundary
            )

def plot_constellation_names(ax: Axes, data: Dict[str, Any], config: StarMapConfig) -> None:
    """Plot constellation names.

    Args:
        ax: Matplotlib axes
        data: Constellation data
        config: Star map configuration
    """
    info = data['info']
    for _, row in info.iterrows():
        try:
            if isinstance(row['display'], list) and len(row['display']) >= 2:
                ra = float(row['display'][0])
                dec = float(row['display'][1])
                ra = (ra + 360) % 360

                ax.annotate(row['name'],
                          (ra, dec),
                          xytext=(0, config.constellation.label_offset),
                          textcoords='offset points',
                          ha='center',
                          va='bottom',
                          fontsize=config.constellation.label_size,
                          color=config.colors.constellation_label,
                          alpha=config.alpha.constellation_line)
        except Exception as e:
            logger.warning(f"Error plotting constellation name: {e}")
            continue

def plot_grid(ax: Axes, config: StarMapConfig):
    """Plot RA/Dec grid lines.

    Args:
        ax: Matplotlib axes
        config: Star map configuration
    """
    # Plot RA grid lines
    for ra in range(0, 361, config.grid.ra_spacing):
        ax.axvline(ra, color=config.colors.grid_line,
                  alpha=config.alpha.grid,
                  **config.styles.grid)

    # Plot Dec grid lines
    for dec in range(-90, 91, config.grid.dec_spacing):
        ax.axhline(dec, color=config.colors.grid_line,
                  alpha=config.alpha.grid,
                  **config.styles.grid)
'''
COORDINATE_HELPERS = r'''def normalize_ra(ra: float) -> float:
    """Normalize right ascension to [0, 360) range.

    Args:
        ra: Right ascension in degrees

    Returns:
        Normalized right ascension in degrees
    """
    ra = ra % 360
    return ra
def calculate_line_intersection_with_meridian(
    ra1: float, dec1: float, ra2: float, dec2: float, meridian: float = 0.0
) -> Optional[float]:
    """Calculate intersection of a line segment with a meridian.

    Args:
        ra1: Right ascension of first point in degrees
        dec1: Declination of first point in degrees
        ra2: Right ascension of second point in degrees
        dec2: Declination of second point in degrees
        meridian: Meridian to intersect with (0 or 360)

    Returns:
        Declination at intersection point, or None if no intersection
    """
    ra1 = normalize_ra(ra1)
    ra2 = normalize_ra(ra2)
    meridian = normalize_ra(meridian)

    if abs(ra2 - ra1) > 180:
        if ra1 > ra2:
            start_ra, start_dec = ra1, dec1
            end_ra, end_dec = ra2 + 360, dec2
            target = 360 if meridian == 0 else meridian + 360
        else:
            start_ra, start_dec = ra1, dec1
            end_ra, end_dec = ra2 - 360, dec2
            target = 0 if meridian == 0 else meridian
    else:
        start_ra, start_dec = ra1, dec1
        end_ra, end_dec = ra2, dec2
        target = meridian
        if start_ra > end_ra:
            start_ra, start_dec, end_ra, end_dec = end_ra, end_dec, start_ra, start_dec

    if not min(start_ra, end_ra) <= target <= max(start_ra, end_ra):
        return None

    if abs(end_ra - start_ra) < 1e-10:  # Avoid division by zero
        return None

    t = (target - start_ra) / (end_ra - start_ra)
    return start_dec + t * (end_dec - start_dec)
'''


@pytest.fixture
def actual_helpers(source, monkeypatch):
    import logging
    import types

    import numpy as np

    coordinate = types.ModuleType("fixture.coordinate_utils")
    exec(  # noqa: S102 - unchanged frozen source fixture, no equations rewritten
        "from __future__ import annotations\n" + COORDINATE_HELPERS, coordinate.__dict__
    )
    monkeypatch.setitem(sys.modules, "fixture.coordinate_utils", coordinate)
    namespace = {
        "__package__": "fixture",
        "np": np,
        "logger": logging.getLogger("fixture"),
    }
    helpers, _ = source.extract_helpers(
        PLOTTING_HELPERS,
        "unchanged-plotting-fixture.py",
        namespace,
        hashlib.sha256(PLOTTING_HELPERS.encode()).hexdigest(),
    )
    return helpers, coordinate


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def iterrows(self):
        yield from enumerate(self.rows)


@pytest.fixture
def config():
    from types import SimpleNamespace as NS

    return NS(
        star=NS(
            max_size=30,
            min_size=2,
            magnitude_scale=3.0,
            bright_magnitude=1.5,
            label_size=6,
        ),
        colors=NS(
            star="white",
            bright_star_label="#FFA500",
            grid_line="#666666",
            constellation_line="#4169E1",
            ecliptic_constellation="#F5DEB3",
            constellation_boundary="#666666",
            constellation_label="#A9A9A9",
        ),
        alpha=NS(
            star=0.8, grid=0.5, constellation_line=0.8, constellation_boundary=0.8
        ),
        grid=NS(ra_spacing=30, dec_spacing=30),
        constellation=NS(label_size=8, label_offset=2),
        styles=NS(
            grid=dict(linestyle="-", linewidth=0.4),
            constellation_line=dict(linestyle="-", linewidth=0.8),
            constellation_boundary=dict(linestyle="--", linewidth=0.6),
        ),
    )


def test_unchanged_star_loop_and_raw_nan_labels(source, actual_helpers, config):
    helpers, _ = actual_helpers
    rows = Rows(
        [
            dict(
                id=i,
                ra=20 + i,
                dec=3,
                mag=mag,
                hip=float("nan"),
                hd=float("nan"),
                proper="",
            )
            for i, mag in [(7, 6), (0, -26.7), (3, 1.5), (4, 1.500001)]
        ]
    )
    records = source.source_records(rows.rows)
    bound = source.CallSink()
    source.capture_star_calls(helpers, bound, rows, config, records)
    original = source.CallSink()
    original.category = "stars"
    helpers["plot_stars"](original, rows, config)
    assert [
        dict(call, object_id=None) for call in bound.scatter_calls
    ] == original.scatter_calls
    assert [
        dict(call, object_id=None) for call in bound.annotations
    ] == original.annotations
    assert [c["style"]["s"] for c in bound.scatter_calls] == [
        2,
        30,
        15,
        pytest.approx(14.99999),
    ]
    assert [c["object_id"] for c in bound.scatter_calls] == [
        "hyg:7",
        "hyg:0",
        "hyg:3",
        "hyg:4",
    ]
    assert [c["text"] for c in bound.annotations] == ["HD nan", "HD nan"]
    assert [c["object_id"] for c in bound.annotations] == ["hyg:0", "hyg:3"]
    assert records[1]["hd"] is None


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ((350, 0), (10, 20), [([350, 360], [0, 10]), ([0, 10], [10, 20])]),
        ((10, 20), (350, 0), [([10, 0], [20, 10]), ([360, 350], [10, 0])]),
        ((20, 1), (30, 2), [([20, 30], [1, 2])]),
        ((10, 1), (190, 2), [([10, 190], [1, 2])]),
    ],
)
def test_unchanged_meridian_cases(source, actual_helpers, start, end, expected):
    helpers, _ = actual_helpers
    sink = source.CallSink()
    helpers["plot_line_segment_with_meridian"](
        sink, *start, *end, color="white", alpha=0.8, linestyle="-", linewidth=0.8
    )
    assert [(line["x"], line["y"]) for line in sink.lines] == expected


def test_unchanged_missing_intersection(source, actual_helpers, monkeypatch):
    helpers, coordinate = actual_helpers
    monkeypatch.setattr(
        coordinate, "calculate_line_intersection_with_meridian", lambda *args: None
    )
    sink = source.CallSink()
    helpers["plot_line_segment_with_meridian"](
        sink, 350, 0, 10, 20, color="white", alpha=0.8, linestyle="-", linewidth=0.8
    )
    assert sink.lines == []


def test_unchanged_grid_bounds_constellation_calls(source, actual_helpers, config):
    helpers, _ = actual_helpers
    sink = source.CallSink()
    sink.category = "grid"
    helpers["plot_grid"](sink, config)
    assert len(sink.lines) == 20
    assert sink.lines[0]["operation"] == "axvline"
    assert sink.lines[0]["x"] == 0
    assert sink.lines[-1]["y"] == 90
    data = {
        "bounds": [[[20, 1], [30, 2]]],
        "lines": {"Ari": [[[10, 1], [20, 2]]], "And": [[[30, 1], [40, 2]]]},
        "ecliptic": {"Ari"},
        "info": Rows([dict(name="Aries", display=[-10, 20])]),
    }
    helpers["plot_constellation_boundaries"](sink, data, config)
    helpers["plot_constellation_lines"](sink, data, config)
    helpers["plot_constellation_names"](sink, data, config)
    assert [c["style"]["color"] for c in sink.lines[-3:]] == [
        "#666666",
        "#F5DEB3",
        "#4169E1",
    ]
    assert sink.lines[-3]["style"]["linestyle"] == "--"
    assert sink.annotations[0]["xy"] == [350, 20]
    assert sink.annotations[0]["style"]["xytext"] == [0, 2]


def test_guard_bind_is_refused(source, tmp_path):
    guard = source.ExecutionGuard(tmp_path / "out", tmp_path / "root")
    with pytest.raises(PermissionError):
        guard("socket.bind", (None, ("::1", 0)))
    assert guard.attempts[0]["event"] == "socket.bind"


def test_only_known_refused_probe_is_classified(source, tmp_path):
    guard = source.ExecutionGuard(tmp_path / "out", tmp_path / "root")
    guard.attempts.append(
        {
            "event": "socket.connect",
            "arguments": "unknown",
            "expected_refused_probe": False,
        }
    )
    assert guard.unexplained_attempts() == guard.attempts


def test_selected_fixture_definition_digests_are_original(source, actual_helpers):
    _, hashes = source.extract_helpers(
        PLOTTING_HELPERS,
        "unchanged.py",
        {},
        hashlib.sha256(PLOTTING_HELPERS.encode()).hexdigest(),
    )
    assert hashes == {
        "plot_stars": "86ae651ff619c21e49482e039e4ac26f6f0f61424eaf7e803bfc64a0f86a00e4",
        "plot_star": "8827962ee50eedfbc30a9a21ae84ab3220732d2b8204524d3abe9da9f8f4a118",
        "plot_line_segment_with_meridian": "3a98b378a6d8fdb08f324265e5de9a4ce825f2201cd27e258d849326ddc32054",
        "plot_constellation_lines": "84a05766771d10de04283822c35bc68b88988bce8a4313cb40d45afa4da9486d",
        "plot_constellation_boundaries": "8714137a90799c3191f2138da10f0c44b8940bb2c3b1f25b46359190d0c9d8af",
        "plot_constellation_names": "2d57afe55ca1d7a46def30bfdc40c631f5d298dc9e22e9f5651d2358640286bf",
        "plot_grid": "cad719aaa1b5a7e25354c39bcea6facf9f1fa494293db4fa098f1f1790ef5df7",
    }


def test_existing_directory_mkdir_is_noop(source, tmp_path):
    root = tmp_path / "root"
    data = root / "skytools/data"
    data.mkdir(parents=True)
    guard = source.ExecutionGuard(tmp_path / "output", root)
    with pytest.raises(FileExistsError):
        guard("os.mkdir", (str(data), 511, -1))
    assert guard.existing_directory_calls == [str(data)]
    with pytest.raises(PermissionError):
        guard("os.mkdir", (str(data / "new"), 511, -1))
    assert not (data / "new").exists()


def test_fresh_output_refuses_overwrite(source, tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    with pytest.raises(FileExistsError):
        source.run_capture(tmp_path / "root", source.WHEN, output)
    assert list(output.iterdir()) == []


def test_missing_identity_and_bound_order_fail_closed(source, actual_helpers, config):
    with pytest.raises(ValueError, match="identity"):
        source.source_records([{}])
    rows = Rows(
        [dict(id=i, hip=None, hd=None, proper="A", ra=i, dec=1, mag=2) for i in [0, 7]]
    )
    records = source.source_records(rows.rows)
    with pytest.raises(ValueError, match="identity"):
        source.capture_star_calls(
            actual_helpers[0], source.CallSink(), rows, config, records[::-1]
        )


def test_all_unknown_sink_kwargs_and_shapes_fail(source):
    sink = source.CallSink()
    for method in (sink.axvline, sink.axhline):
        with pytest.raises(TypeError):
            method(
                0,
                color="white",
                alpha=0.5,
                linestyle="-",
                linewidth=0.4,
                transform="bad",
            )
    with pytest.raises(TypeError):
        sink.annotate(
            "a",
            (1, 2),
            xytext=(3, 3),
            textcoords="offset points",
            fontsize=6,
            color="white",
            alpha=0.8,
            clip_on=True,
        )
    with pytest.raises(TypeError):
        sink.plot(
            [1, 2, 3], [0, 1], color="white", alpha=0.5, linestyle="-", linewidth=0.4
        )


def test_worker_retains_integrity_on_failure(source, tmp_path):
    output = tmp_path / "output"
    with pytest.raises(RuntimeError, match="source worker failed"):
        source.run_capture(tmp_path / "missing", source.WHEN, output)
    assert (
        json.loads((output / "integrity.json").read_text())["status"]
        == "PREFLIGHT_FAILED"
    )
    assert (output / "guard.json").is_file()


def _synthetic_worker(tmp_path):
    """Copy only the standalone script: rejection tests never write a checkout."""
    product = tmp_path / "product-parent/product"
    source_root = tmp_path / "source-parent/source"
    script = product / "benchmarks/skytools_full_map_source.py"
    script.parent.mkdir(parents=True)
    source_root.mkdir(parents=True)
    shutil.copyfile(MODULE, script)
    return script, source_root, product


def _worker_command(script, root, output, when):
    return [
        sys.executable,
        str(script.resolve()),
        "--worker",
        "--skytools-root",
        str(root.resolve()),
        "--when",
        when,
        "--output",
        str(output.resolve()),
    ]


def _prepare_worker_output(script, root, output, when):
    output.mkdir()
    (output / "cache").mkdir()
    (output / "stdout.log").touch()
    (output / "stderr.log").touch()
    (output / "command.json").write_text(
        json.dumps(
            {
                "command": _worker_command(script, root, output, when),
                "timeout_seconds": 120,
            }
        )
    )


def _file_state(root):
    return {
        str(path.relative_to(root)): (
            str(path.readlink()) if path.is_symlink() else path.read_bytes(),
            path.lstat().st_mtime_ns,
        )
        for path in root.rglob("*")
        if path.is_file() or path.is_symlink()
    }


def _run_worker(script, root, output, when):
    command = _worker_command(script, root, output, when)
    # Preserve aliases on the actual CLI; the worker, not this harness, must
    # resolve the proposed writable path before granting any authority.
    command[-1] = str(output)
    run = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    return run


@pytest.mark.parametrize("protected", ["source", "product"])
@pytest.mark.parametrize(
    "relationship",
    [
        "equal",
        "inside",
        "ancestor",
        "symlink_equal",
        "symlink_inside",
        "symlink_ancestor",
    ],
)
def test_direct_worker_rejects_overlap_without_writes(
    source, tmp_path, protected, relationship
):
    script, root, product = _synthetic_worker(tmp_path)
    target = root if protected == "source" else product
    relation = relationship.removeprefix("symlink_")
    output = {
        "equal": target,
        "inside": target / "nested-output",
        "ancestor": target.parent,
    }[relation]
    output.mkdir(exist_ok=True)
    if relationship.startswith("symlink_"):
        alias = tmp_path / "output-alias"
        alias.symlink_to(output, target_is_directory=True)
        output = alias
    before = _file_state(tmp_path)
    run = _run_worker(script, root, output, source.WHEN)
    assert run.returncode != 0
    assert _file_state(tmp_path) == before
    assert "overlap" in run.stderr


@pytest.mark.parametrize("protected", ["source", "product"])
@pytest.mark.parametrize(
    "relationship",
    [
        "equal",
        "inside",
        "ancestor",
        "symlink_equal",
        "symlink_inside",
        "symlink_ancestor",
    ],
)
def test_parent_rejects_overlap_before_any_writes(
    source, monkeypatch, tmp_path, protected, relationship
):
    script, root, product = _synthetic_worker(tmp_path)
    monkeypatch.setattr(source, "__file__", str(script))
    target = root if protected == "source" else product
    relation = relationship.removeprefix("symlink_")
    output = {
        "equal": target,
        "inside": target / "nested-output",
        "ancestor": target.parent,
    }[relation]
    if relationship.startswith("symlink_"):
        alias = tmp_path / "output-alias"
        alias.symlink_to(output, target_is_directory=True)
        output = alias
    before = _file_state(tmp_path)
    with pytest.raises(ValueError, match="external|overlap"):
        source.run_capture(root, source.WHEN, output)
    assert _file_state(tmp_path) == before


@pytest.mark.parametrize(
    "artifact",
    [
        "snapshot.json",
        "guard.json",
        "integrity.json",
        "unrecognized.txt",
        "stdout.log",
        "stderr.log",
    ],
)
def test_direct_worker_preserves_stale_artifacts(source, tmp_path, artifact):
    script, root, _ = _synthetic_worker(tmp_path)
    output = tmp_path / "output"
    _prepare_worker_output(script, root, output, source.WHEN)
    (output / artifact).write_text("retain exact existing evidence")
    before = _file_state(tmp_path)
    run = _run_worker(script, root, output, source.WHEN)
    assert run.returncode != 0
    assert _file_state(tmp_path) == before
    assert "fresh" in run.stderr


@pytest.mark.parametrize(
    "defect",
    [
        "missing_cache",
        "nonempty_cache",
        "cache_symlink",
        "wrong_command",
        "no_parent_files",
    ],
)
def test_direct_worker_requires_parent_prepared_output(source, tmp_path, defect):
    script, root, _ = _synthetic_worker(tmp_path)
    output = tmp_path / "output"
    _prepare_worker_output(script, root, output, source.WHEN)
    if defect == "missing_cache":
        (output / "cache").rmdir()
    elif defect == "nonempty_cache":
        (output / "cache/old").write_text("existing cache")
    elif defect == "cache_symlink":
        (output / "cache").rmdir()
        (output / "cache").symlink_to(root, target_is_directory=True)
    elif defect == "wrong_command":
        (output / "command.json").write_text(json.dumps({"command": ["wrong"]}))
    else:
        for name in ("command.json", "stdout.log", "stderr.log"):
            (output / name).unlink()
    before = _file_state(tmp_path)
    run = _run_worker(script, root, output, source.WHEN)
    assert run.returncode != 0
    assert _file_state(tmp_path) == before
    assert "fresh" in run.stderr


def test_repeated_direct_worker_preserves_all_prior_files(source, tmp_path):
    script, root, _ = _synthetic_worker(tmp_path)
    output = tmp_path / "output"
    _prepare_worker_output(script, root, output, source.WHEN)
    first = _run_worker(script, root, output, source.WHEN)
    assert first.returncode != 0
    assert (
        json.loads((output / "integrity.json").read_text())["status"]
        == "PREFLIGHT_FAILED"
    )
    before = _file_state(tmp_path)
    second = _run_worker(script, root, output, source.WHEN)
    assert second.returncode != 0
    assert _file_state(tmp_path) == before
    assert "fresh" in second.stderr
