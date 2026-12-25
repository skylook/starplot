"""Offline, real Skytools *service* workload adapter, not a frontend migration.

Run with PYTHONPATH=src and --skytools-root pointing to skylook.org. The child
interpreter executes the existing service and HYG loader, but bypasses package
__init__ files that eagerly start Flask. No Flask routes, server, network, or
Skytools writes are exercised. Native Zenith stereographic projection differs
from the current Canvas frontend's linear altitude-radius projection; this
fixture proves Starplot SVG/interactive parity, not Canvas visual equivalence.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import os
import socket
import subprocess
import sys
import time
import types
from pathlib import Path

WHEN = "2024-06-15T12:00:00+00:00"
LATITUDE = 51.4779
LONGITUDE = -0.0015


def frontend_style(magnitude):
    """Exact Canvas formulas, converting its radius into marker diameter.

    Alpha can exceed one for negative magnitudes; CSS/Canvas clamps at paint
    time. Retain the formula result rather than silently altering source style.
    """
    return 2 * max(0.5, 3 - magnitude * 0.4), max(0.3, 1 - magnitude / 8)


def align_source_rows(stars, sources):
    """Supplement missing service IDs only after exact positional validation."""
    if not stars or len(stars) != len(sources):
        raise ValueError("empty service result or source/service row count mismatch")
    result, seen = [], set()
    for index, (star, source) in enumerate(zip(stars, sources)):
        for key in ("ra", "dec", "mag"):
            if not math.isfinite(star[key]) or star[key] != source[key]:
                raise ValueError(f"source/service {key} mismatch at row {index}")
        identity = f"hyg:{int(source['id'])}"
        if identity in seen:
            raise ValueError("duplicate HYG identity")
        seen.add(identity)
        result.append({**star, "object_id": identity, "source_row": index})
    return result


def _file_provenance(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return {
        "path": str(path),
        "sha256": digest.hexdigest(),
        "bytes": path.stat().st_size,
    }


def _git_provenance(root):
    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(root), *args], text=True
        ).strip()

    return {
        "root": str(root),
        "revision": git("rev-parse", "HEAD"),
        "tracked_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
    }


def _service_snapshot(root, magnitude):
    # Namespace shells bypass app.py/create_app and starmap's Matplotlib import.
    # The actual service, loader, and DataManager modules remain unmodified.
    for name in (
        "skytools",
        "skytools.server",
        "skytools.server.services",
        "skytools.server.core",
        "skytools.server.core.starmap",
        "skytools.server.utils",
    ):
        module = types.ModuleType(name)
        module.__path__ = [str(root.joinpath(*name.split(".")))]
        sys.modules[name] = module

    def deny_network(*args, **kwargs):
        raise RuntimeError("network disabled for offline Skytools fixture")

    socket.socket.connect = deny_network
    socket.socket.connect_ex = deny_network
    service = importlib.import_module("skytools.server.services.skymap_data_service")
    loader = importlib.import_module("skytools.server.core.starmap.data_loaders")
    manager = importlib.import_module("skytools.server.utils.data_manager")
    catalog = Path(loader.__file__).parent / "data" / "hyg_v38.csv"
    if not catalog.is_file():
        raise FileNotFoundError("bundled HYG CSV required; download is forbidden")
    # Resolve through the real production fallback chain, without __init__'s mkdir.
    resolver = object.__new__(manager.DataManager)
    resolver.data_dir = manager.DATA_DIR
    ephemeris = Path(resolver._resolve_ephemeris_path())
    if not ephemeris.is_file():
        raise FileNotFoundError(f"local production ephemeris required: {ephemeris}")
    from datetime import datetime

    started = time.perf_counter()
    payload = service.get_stars_geojson(
        magnitude, LATITUDE, LONGITUDE, "UTC", datetime.fromisoformat(WHEN)
    )
    elapsed = (time.perf_counter() - started) * 1000
    source = loader.load_star_data(max_magnitude=magnitude)
    rows = align_source_rows(
        payload["stars"], source[["id", "ra", "dec", "mag"]].to_dict("records")
    )
    return {
        "rows": rows,
        "magnitude_limit": magnitude,
        "service_ms": elapsed,
        "ephemeris": str(ephemeris),
        "skytools": _git_provenance(root),
        "files": [
            _file_provenance(Path(module.__file__))
            for module in (service, loader, manager)
        ]
        + [
            _file_provenance(catalog),
            _file_provenance(ephemeris),
            _file_provenance(root / "skytools/server/static/js/viz/skymap2d.js"),
        ],
        "limitations": [
            "Namespace isolation bypasses eager Flask startup; not Flask-route/application integration.",
            "Service currently has no business object_id; aligned HYG IDs are fixture supplementation.",
            "Starplot Zenith stereographic projection is not the current Canvas linear altitude-radius projection.",
            "Star service only: no planets, constellation lines, deep-sky objects, or production frontend replacement.",
            "API accepts fixed when; current frontend does not pass that parameter.",
        ],
    }


def load_actual_service(root, interpreter, magnitude=6):
    root = Path(root).resolve()
    environment = {
        **os.environ,
        "PYTHONPATH": str(root),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [
            str(interpreter),
            str(Path(__file__).resolve()),
            "--service-worker",
            "--skytools-root",
            str(root),
            "--magnitude",
            str(magnitude),
        ],
        check=True,
        text=True,
        capture_output=True,
        env=environment,
        timeout=120,
    )
    return json.loads(result.stdout)


def build_plot(snapshot):
    from datetime import datetime

    import numpy as np

    from starplot import Observer
    from starplot.coordinates import CoordinateSystem
    from starplot.interactive import InteractiveZenithPlot
    from starplot.styles import LabelStyle, MarkerStyle, PlotStyle

    style = PlotStyle()
    style.axes.background.fill = "#0a0a1a"
    style.figure.background.fill = "#0a0a1a"
    style.axes.border = None
    plot = InteractiveZenithPlot(
        observer=Observer(dt=datetime.fromisoformat(WHEN), lat=LATITUDE, lon=LONGITUDE),
        ephemeris=snapshot["ephemeris"],
        resolution=512,
        scale=1,
        style=style,
    )
    rows = snapshot["rows"]
    sizes, alphas = zip(*(frontend_style(row["mag"]) for row in rows))
    plot.canvas.markers(
        np.asarray([row["ra"] for row in rows]),
        np.asarray([row["dec"] for row in rows]),
        MarkerStyle(symbol="circle", fill="#ffffff", stroke=None),
        gid="skytools-stars",
        sizes=sizes,
        # rgba() clamps alpha to [0, 1] in the production Canvas renderer.
        # Starplot's typed transport requires that effective, valid alpha.
        opacity_values=np.clip(alphas, 0, 1),
        metadata=[
            {
                "object_id": row["object_id"],
                "name": row["name"],
                "ra": row["ra"],
                "dec": row["dec"],
                "magnitude": row["mag"],
                "type": "star",
            }
            for row in rows
        ],
    )
    labels = 0
    for row, size in zip(rows, sizes):
        if row["mag"] < 1.5 and row["name"] and row["alt"] >= 0:
            x, y = plot.canvas._to_display(row["ra"], row["dec"])
            plot.canvas.text(
                x + size / 2 + 2,
                y + 3,
                row["name"],
                LabelStyle(
                    font_name="sans-serif",
                    font_size=10,
                    fill="#c8c8ff",
                    opacity=0.7,
                    stroke_width=0,
                ),
                cs=CoordinateSystem.DISPLAY,
            )
            labels += 1
    return plot, labels


def export_workload(snapshot, output):
    output = Path(output).resolve()
    if output.is_relative_to(Path(snapshot["skytools"]["root"])):
        raise ValueError("output must not be inside Skytools")
    if output.exists():
        raise FileExistsError(
            "use a fresh evidence directory; retained evidence is immutable"
        )
    output.mkdir(parents=True)
    started = time.perf_counter()
    plot, labels = build_plot(snapshot)
    build_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    plot.export(output / "native.svg")
    svg_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    scene = write_source_oracle(plot, output)
    source_oracle_ms = (time.perf_counter() - started) * 1000
    from starplot.interactive.web_export import export_scene_html

    started = time.perf_counter()
    exported = export_scene_html(
        scene, output / "scene.html", data_mode="external", library_mode="directory"
    )
    export_ms = (time.perf_counter() - started) * 1000
    file_bytes = {
        str(path.relative_to(output)): path.stat().st_size
        for path in output.rglob("*")
        if path.is_file()
    }
    report = {
        **snapshot,
        "starplot": _git_provenance(Path(__file__).resolve().parents[1]),
        "observer": {"lat": LATITUDE, "lon": LONGITUDE, "when": WHEN},
        "count": len(snapshot["rows"]),
        "below_horizon": sum(row["alt"] < 0 for row in snapshot["rows"]),
        "labels": labels,
        "alpha_normalization": "Canvas rgba() clamp to [0,1]; source magnitudes and frontend formula retained",
        "scene_hash": exported.scene_hash,
        "source_oracle": {
            "origin": "original RecordingCanvas caller metadata and pre-Arrow scene geometry",
            "files": [
                _file_provenance(output / name)
                for name in ("source-oracle.json", "source-oracle.npz")
            ],
        },
        "timings_ms": {
            "build": build_ms,
            "svg_export": svg_ms,
            "source_compile_and_oracle": source_oracle_ms,
            "html_export": export_ms,
        },
        "bytes": {
            "arrow": sum(map(len, exported.layer_bytes.values())),
            "manifest": len(exported.manifest_bytes),
            "html": exported.html_path.stat().st_size,
            "svg": (output / "native.svg").stat().st_size,
            "all_artifact_files": sum(file_bytes.values()),
            "browser_delivery_files": sum(
                size
                for name, size in file_bytes.items()
                if name == "scene.html" or name.startswith("scene.scene/")
            ),
        },
        "export_file_bytes": file_bytes,
        "browser_acceptance": "NOT_MEASURED",
    }
    (output / "workload.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf-8"
    )
    return report


def write_source_oracle(plot, output):
    """Bind independent caller rows before Arrow encoding or browser/grid use."""
    try:
        from benchmarks.interactive_scene_pipeline import (
            _source_batches,
            _write_source_oracle,
        )
    except ModuleNotFoundError:
        # Direct script execution adds benchmarks/, not the repository root.
        from interactive_scene_pipeline import _source_batches, _write_source_oracle

    scene = plot.compile_scene()
    _write_source_oracle(scene, Path(output), _source_batches(plot.canvas))
    return scene


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skytools-root", required=True, type=Path)
    parser.add_argument("--skytools-python", type=Path)
    parser.add_argument("--magnitude", type=float, choices=(4, 6), default=6)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--service-worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    sys.modules["readline"] = None
    if args.service_worker:
        print(
            json.dumps(
                _service_snapshot(args.skytools_root.resolve(), args.magnitude),
                allow_nan=False,
            )
        )
    else:
        if not args.skytools_python or not args.output:
            parser.error("--skytools-python and --output required")
        snapshot = load_actual_service(
            args.skytools_root, args.skytools_python, args.magnitude
        )
        if args.output.resolve().is_relative_to(args.skytools_root.resolve()):
            parser.error("output must not be inside Skytools")
        report = export_workload(snapshot, args.output)
        print(
            json.dumps(
                {
                    key: report[key]
                    for key in (
                        "count",
                        "below_horizon",
                        "labels",
                        "timings_ms",
                        "bytes",
                        "browser_acceptance",
                    )
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
