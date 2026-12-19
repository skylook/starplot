"""Fixed actual Skytools call records -> typed Composition -> ordinary HTML.

The independently prepared frame is a setup dependency, never source artwork.
The optional browser diagnostic measures the exported product with real
input events and a source-call oracle; it is not complete Goal C acceptance.
Rendering imports are deliberately lazy so the CLI can stage its exact font first.
Fixture normalization is ONLY one terminal LF appended by apply_patch. Removing
that LF reverses 52357942ad5e5f31d0e6137e469c74bade37fc3ffe2ada8defcbeadf1e80c70a
to original e7533113305fca28d4a6cd3cb3b7dbc5ec7e2c64dd5ccbb4ea7ba49cacd5dcc2.
No JSON value, independent measurement, path or provenance was normalized.
"""

import argparse
import gzip
import hashlib
import json
import math
import os
import resource
import shutil
import sys
import time
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

WHEN = "2026-10-14T12:00:00+00:00"
FONT_SHA = "107244956e9962b9e96faccdc551825e0ae0898ae13737133e1b921a2fd35ffa"
TEMPLATE_SHA = "e7533113305fca28d4a6cd3cb3b7dbc5ec7e2c64dd5ccbb4ea7ba49cacd5dcc2"
PORTABLE_TEMPLATE_SHA = (
    "52357942ad5e5f31d0e6137e469c74bade37fc3ffe2ada8defcbeadf1e80c70a"
)
CONFIG_SHA = "bdac9363f1728163e512aabf9e600e95fbed3eaf51c9a8da5cc897b67800a430"
FRAME_CONTENT_SHA = "6566075757d7954e29404d4ed0ff281511ac59d88ee853ff00ca57621042541a"
STAR_FIELDS = (
    "id",
    "hip",
    "hd",
    "proper",
    "ra",
    "dec",
    "mag",
    "object_id",
    "source_row",
    "missing",
)


def _digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _plain(value):
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _source():
    # Sibling benchmark, not a public Starplot API or eager source import.
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "skytools_full_map_source",
        Path(__file__).with_name("skytools_full_map_source.py"),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _finite(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError("finite numeric source geometry required")
    return value


def _pair(value):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError("source pair required")
    return tuple(_finite(v) for v in value)


def _validate(snapshot, frame):
    if not isinstance(snapshot, dict) or not isinstance(frame, dict):
        raise TypeError("source snapshot and frame dictionaries required")
    if "native_display" in snapshot or "nodes" in snapshot:
        raise ValueError("compiled renderer descriptions are not source input")
    # Bind every measured default/metric as well as the CLI raw-byte guard.
    # Synthetic astronomy uses this intact frame, never regenerated metrics.
    if _digest(frame) != FRAME_CONTENT_SHA:
        raise ValueError("independent frame template content mismatch")
    source = _source()
    if snapshot.get("schema") != 1 or frame.get("schema") != 1:
        raise ValueError("unsupported source/frame schema")
    if snapshot["inputs"]["when"] != WHEN or frame["when"] != WHEN:
        raise ValueError("fixed date mismatch")
    if frame["scope"] != "FIXED_OLD_NATIVE_REFERENCE_METRICS_NOT_PRODUCT_PAINT":
        raise ValueError("frame provenance scope mismatch")
    before, after = (snapshot["source_fingerprints"][k] for k in ("before", "after"))
    expected = {**source.SOURCE_FILES, **source.INPUT_HASHES}
    reference = frame["provenance"]["fingerprints"]
    if (
        before != after
        or set(before) != set(expected)
        or not frame["provenance"]["source_inputs_unchanged"]
    ):
        raise ValueError("source/input fingerprint drift")
    for path, sha in expected.items():
        matches = [v for k, v in reference.items() if k.endswith("/" + path)]
        if (
            len(matches) != 1
            or before[path] != {k: matches[0][k] for k in ("bytes", "sha256")}
            or (sha is not None and before[path]["sha256"] != sha)
        ):
            raise ValueError(f"source/reference fingerprint mismatch: {path}")
    if snapshot["inputs"]["files"] != {k: before[k] for k in source.INPUT_HASHES}:
        raise ValueError("input file identity mismatch")
    if (
        snapshot["inputs"]["magnitude_limit"] != 6.0
        or _digest(snapshot["inputs"]["config"]) != CONFIG_SHA
    ):
        raise ValueError("source configuration mismatch")
    f = frame["frame"]
    if (
        f["source_xlim"] != [0.0, 360.0]
        or f["source_ylim"] != [-90.0, 90.0]
        or f["svg_viewbox"] != [0, 0, 734.543225, 503.536562]
        or f["axes_svg_pt"] != [49.125, 22.318124999999895, 669.6, 443.52]
    ):
        raise ValueError("fixed source frame mismatch")
    if snapshot["import_audit"]["forbidden_modules"]:
        raise ValueError("forbidden source imports")
    stars, scatter = snapshot["stars"], snapshot["scatter"]
    if not stars or len(stars) != len(scatter) or stars[0]["object_id"] != "hyg:0":
        raise ValueError("missing source rows/id0")
    seen = set()
    for i, (row, call) in enumerate(zip(stars, scatter, strict=True)):
        identity = row["object_id"]
        if (
            row["source_row"] != i
            or isinstance(row["id"], bool)
            or not isinstance(row["id"], int)
            or identity != f"hyg:{row['id']}"
            or identity in seen
        ):
            raise ValueError("source identity/order mismatch")
        seen.add(identity)
        if (
            call["object_id"] != identity
            or (call["x"], call["y"]) != (row["ra"], row["dec"])
            or call["operation"] != "scatter"
            or call["category"] != "stars"
        ):
            raise ValueError("scatter source alignment mismatch")
        _pair((row["ra"], row["dec"]))
        _finite(row["mag"])
        if (
            _finite(call["style"]["s"]) <= 0
            or call["style"]["color"] != "white"
            or call["style"]["alpha"] != 0.8
            or set(call["style"]) != {"s", "color", "alpha"}
        ):
            raise ValueError("source scatter style mismatch")
        if row["missing"] != {
            k: row[k] is None for k in ("id", "hip", "hd", "proper", "ra", "dec", "mag")
        }:
            raise ValueError("source missing metadata mismatch")
    arrays = {
        "scatter": scatter,
        "annotate": snapshot["annotations"],
        "plot": snapshot["lines"],
        "axvline": snapshot["lines"],
        "axhline": snapshot["lines"],
    }
    counters = {"scatter": 0, "annotate": 0, "lines": 0}
    categories = {
        "grid": 0,
        "stars": 1,
        "boundaries": 2,
        "constellation_lines": 3,
        "constellation_names": 4,
    }
    last = -1
    for op in snapshot["workflow"]["operations"]:
        kind = op["operation"]
        if kind not in arrays or op["category"] not in categories:
            raise ValueError("unknown source operation")
        key = kind if kind in ("scatter", "annotate") else "lines"
        index = counters[key]
        if op["index"] != index or index >= len(arrays[kind]):
            raise ValueError("source operation order mismatch")
        call = arrays[kind][index]
        if (
            call["operation"] != kind
            or call["category"] != op["category"]
            or categories[op["category"]] < last
            or call["source_helper"]
            != {
                "grid": "plot_grid",
                "stars": "plot_star",
                "boundaries": "plot_constellation_boundaries",
                "constellation_lines": "plot_constellation_lines",
                "constellation_names": "plot_constellation_names",
            }[op["category"]]
        ):
            raise ValueError("source record/order mismatch")
        counters[key] += 1
        last = categories[op["category"]]
    if counters != {
        "scatter": len(scatter),
        "annotate": len(snapshot["annotations"]),
        "lines": len(snapshot["lines"]),
    }:
        raise ValueError("unmatched source operations")
    metrics = frame["text_metrics"]
    keys = [_digest(m["key"]) for m in metrics]
    if len(set(keys)) != len(keys) or len(metrics) != 20 + len(snapshot["annotations"]):
        raise ValueError("missing/duplicate/unmatched text metrics")
    for metric in metrics:
        font = metric["key"]["font"]
        if (
            metric["font_sha256"] != FONT_SHA
            or font["name"] != "DejaVu Serif"
            or font["weight"] != "normal"
            or font["style"] != "normal"
        ):
            raise ValueError("text font mismatch")
        _pair(metric["baseline_correction_from_public_text_anchor_svg_pt"])
    return metrics


def build_full_map_composition(snapshot: dict, frame: dict):
    """Lower unchanged source calls, retaining native zorder and source IDs."""
    metrics = _validate(snapshot, frame)
    from starplot.interactive.business_metadata import BusinessMetadataSchema
    from starplot.interactive.canvas import DeferredMarkerBatch
    from starplot.svg import elements as e
    from starplot.svg.layout import Composition, RegionPlacement

    ax, ay, aw, ah = frame["frame"]["axes_svg_pt"]
    _, _, width, height = frame["frame"]["svg_viewbox"]

    def xy(ra, dec):
        return ax + aw * _finite(ra) / 360, ay + ah * (90 - _finite(dec)) / 180

    clip = {"clip-path": "url(#source-clip)"}
    stars = snapshot["stars"]
    points = [xy(r["ra"], r["dec"]) for r in stars]
    batch = DeferredMarkerBatch(
        [p[0] for p in points],
        [p[1] for p in points],
        [math.sqrt(c["style"]["s"]) for c in snapshot["scatter"]],
        ["white"] * len(stars),
        [1.0] * len(stars),
        "circle",
        gid="source-stars",
        # A circle has no joins. Omit irrelevant round join so the admitted
        # dense circle path uses its default join; line joins remain round.
        attrs={
            "fill": "white",
            "fill-opacity": 0.8,
            "stroke": "white",
            "stroke-opacity": 0.8,
            "stroke-width": 1.0,
        },
        metadata=deepcopy(stars),
        metadata_schema=BusinessMetadataSchema(
            [
                {"name": "id", "kind": "safe-integer", "nullable": False},
                {"name": "hip", "kind": "number", "nullable": True},
                {"name": "hd", "kind": "number", "nullable": True},
                {"name": "proper", "kind": "string", "nullable": True},
                {"name": "ra", "kind": "number", "nullable": True},
                {"name": "dec", "kind": "number", "nullable": True},
                {"name": "mag", "kind": "number", "nullable": True},
                {"name": "object_id", "kind": "string", "nullable": False},
                {"name": "source_row", "kind": "safe-integer", "nullable": False},
                {
                    "name": "missing",
                    "kind": "boolean-map",
                    "keys": ["id", "hip", "hd", "proper", "ra", "dec", "mag"],
                },
            ]
        ),
        dense=True,
    )

    def segment(points, attrs, identity):
        (x1, y1), (x2, y2) = [_pair(p) for p in points]
        return e.Line(id=identity, x1=x1, y1=y1, x2=x2, y2=y2, attrs=attrs)

    def text(metric, identity, anchor=None, offset=None):
        key = metric["key"]
        if anchor is None:
            x, y = _pair(metric["fixed_baseline_svg_pt"])
        else:
            dx, dy = _pair(metric["baseline_correction_from_public_text_anchor_svg_pt"])
            ox, oy = _pair(offset)
            x, y = anchor[0] + ox + dx, anchor[1] - oy + dy
        attrs = {
            "font-family": "DejaVu Serif",
            "font-size": key["font"]["size_pt"],
            "font-weight": 400,
            "font-style": "normal",
            "fill": metric["color"],
            "fill-opacity": metric["alpha"] if metric["alpha"] is not None else 1.0,
            "stroke": "none",
        }
        if key["rotation"]:
            attrs["transform"] = f"rotate({-key['rotation']} {x} {y})"
        return e.Text(
            id=identity, x=x, y=y, text=key["text"], attrs=attrs, data_anchor=anchor
        )

    fixed = []
    fixed_metrics = [m for m in metrics if m["role"] not in ("annotation", "title")]
    if len(fixed_metrics) != 19:
        raise ValueError("fixed axis text mismatch")
    # Native Axis draws each tick followed by its label, then the axis label.
    for axis in ("x", "y"):
        ticks = frame["drawn_ticks"][axis]
        if [t["value"] for t in ticks] != (
            list(range(0, 351, 50)) if axis == "x" else list(range(-80, 81, 20))
        ):
            raise ValueError("drawn tick mismatch")
        for i, tick in enumerate(ticks):
            metric = fixed_metrics.pop(0)
            if metric["role"] != "tick_label" or metric["key"]["text"] != tick["text"]:
                raise ValueError("fixed tick text mismatch")
            fixed.append(
                segment(
                    tick["segment_svg_pt"],
                    {"stroke": "#808080", "stroke-width": 0.8},
                    f"{axis}-tick-{i}",
                )
            )
            fixed.append(text(metric, f"{axis}-tick-label-{i}"))
        fixed.append(text(fixed_metrics.pop(0), f"{axis}-label"))
    lines = []
    for i, call in enumerate(snapshot["lines"]):
        style = call["style"]
        matches = [
            s
            for s in frame["line_style_classes"]
            if all(
                s[k] == style[k] for k in ("color", "alpha", "linestyle", "linewidth")
            )
        ]
        if len(matches) != 1:
            raise ValueError("unknown source line style")
        klass = matches[0]
        dashed = style["linestyle"] == "--"
        attrs = {
            "fill": "none",
            "stroke": style["color"],
            "stroke-opacity": style["alpha"],
            "stroke-width": style["linewidth"],
            "stroke-linecap": "butt" if dashed else "square",
            "stroke-linejoin": klass["dash_joinstyle" if dashed else "solid_joinstyle"],
        }
        if dashed:
            # Only source default zero is representable. New root/groups never
            # inherit an offset; SVG's default is zero. Do not waive renderer
            # guards or silently approximate future nonzero source offsets.
            boundary = [
                s for s in frame["svg_path_style_classes"] if "stroke-dasharray" in s
            ]
            if (
                len(boundary) != 1
                or "stroke-dasharray: 2.22,0.96; stroke-dashoffset: 0;"
                not in boundary[0]
            ):
                raise ValueError("unsupported source dash pattern/offset")
            attrs["stroke-dasharray"] = "2.22,0.96"
        if call["operation"] == "axvline":
            points = [xy(call["x"], -90), xy(call["x"], 90)]
        elif call["operation"] == "axhline":
            points = [xy(0, call["y"]), xy(360, call["y"])]
        else:
            xs, ys = _pair(call["x"]), _pair(call["y"])
            points = [xy(x, y) for x, y in zip(xs, ys, strict=True)]
        lines.append(segment(points, attrs, f"source-line-{i}"))
    spines = [
        segment(
            s["vertices"],
            {
                "fill": "none",
                "stroke": "#808080",
                "stroke-width": s["linewidth"],
                "stroke-linecap": "square",
                "stroke-linejoin": "miter",
            },
            f"spine-{name}",
        )
        for name, s in frame["spines_svg_pt"].items()
    ]
    annotation_metrics = [m for m in metrics if m["role"] == "annotation"]
    annotations = []
    for i, (call, metric) in enumerate(
        zip(snapshot["annotations"], annotation_metrics, strict=True)
    ):
        style, key = call["style"], metric["key"]
        if (
            call["text"],
            style["fontsize"],
            style["color"],
            style["alpha"],
            style["ha"] or "left",
            style["va"] or "baseline",
            style["xytext"],
        ) != (
            key["text"],
            key["font"]["size_pt"],
            metric["color"],
            metric["alpha"],
            key["ha"],
            key["va"],
            metric["offset_points"],
        ):
            raise ValueError("annotation text/style/order mismatch")
        if call["object_id"] is not None:
            rows = [r for r in stars if r["object_id"] == call["object_id"]]
            if len(rows) != 1 or call["xy"] != [rows[0]["ra"], rows[0]["dec"]]:
                raise ValueError("annotation source anchor mismatch")
        annotations.append(
            text(metric, f"annotation-{i}", xy(*_pair(call["xy"])), style["xytext"])
        )
    titles = [m for m in metrics if m["role"] == "title"]
    if len(titles) != 1 or titles[0]["key"]["text"] != snapshot["workflow"]["title"]:
        raise ValueError("title mismatch")
    children = [
        e.Defs(
            children=[
                e.ClipPath(
                    id="source-clip",
                    children=[e.Rectangle(x=ax, y=ay, width=aw, height=ah)],
                )
            ]
        ),
        e.Rectangle(
            id="figure-background",
            x=0,
            y=0,
            width=width,
            height=height,
            attrs={"fill": "#000000", "stroke": "none"},
        ),
        e.Rectangle(
            id="axes-background",
            x=ax,
            y=ay,
            width=aw,
            height=ah,
            attrs={"fill": "#000000", "stroke": "none"},
        ),
        e.Group(id="stars", attrs=clip.copy(), children=[batch]),
        e.Group(id="fixed-axes", children=fixed),
        e.Group(id="source-lines", attrs=clip.copy(), children=lines),
        e.Group(id="spines", children=spines),
        e.Group(id="annotations", children=annotations),
        text(titles[0], "title"),
    ]
    return Composition(
        e.SVG(width=width, height=height, children=children),
        {"axes": RegionPlacement(ax, ay, aw, ah)},
        native_paint_surface="unified-leaf",
    )


def export_full_map(
    snapshot: dict,
    frame: dict,
    output: Path,
    *,
    data_mode: str,
    library_mode: str,
    data_url: str | None = None,
    pack_small_layers: bool = False,
) -> dict:
    """Normal compiler/exporter only; no SVG serialization or private Walker."""
    import_started = time.perf_counter()
    from starplot.interactive.native_walker import compile_composition
    from starplot.interactive.web_export import export_scene_html

    imported = time.perf_counter()
    peaks = {"rendering_import": _peak_rss()}
    _validate_modes(data_mode, library_mode, data_url)
    output = Path(output).resolve()
    if output.exists() or output.with_suffix(".scene").exists():
        raise FileExistsError("refusing stale full-map export output")
    start = time.perf_counter()
    composition = build_full_map_composition(snapshot, frame)
    built = time.perf_counter()
    peaks["typed_build"] = _peak_rss()
    scene = compile_composition(composition)
    compiled = time.perf_counter()
    peaks["compile"] = _peak_rss()
    result = export_scene_html(
        scene,
        output,
        data_mode=data_mode,
        library_mode=library_mode,
        data_url=data_url,
        pack_small_layers=pack_small_layers,
    )
    finished = time.perf_counter()
    peaks["normal_export"] = _peak_rss()
    (star_layer,) = [
        layer for layer in scene.layers if layer.group_id == "source-stars"
    ]
    if tuple(star_layer.hover_fields) != STAR_FIELDS:
        raise ValueError("source star metadata field order changed")
    return {
        "html": str(result.html_path),
        "scene_hash": result.scene_hash,
        "delivery": {
            "data_mode": data_mode,
            "library_mode": library_mode,
            "data_url": data_url,
            "pack_small_layers": pack_small_layers,
            "remote_layer_publication": "NOT_PERFORMED_CALLER_SERVICE_REQUIRED"
            if data_mode == "remote"
            else "NOT_APPLICABLE",
        },
        "transport_raw_bytes": {
            "manifest": len(result.manifest_bytes),
            "arrow": sum(map(len, result.layer_bytes.values())),
        },
        "counts": {
            "stars": len(snapshot["stars"]),
            "lines": len(snapshot["lines"]),
            "annotations": len(snapshot["annotations"]),
        },
        "timings": {
            "rendering_import_seconds": imported - import_started,
            "typed_build_seconds": built - start,
            "compile_seconds": compiled - built,
            "normal_export_seconds": finished - compiled,
        },
        "stage_peak_rss_bytes": peaks,
        "browser_acceptance": "NOT_MEASURED",
        "source_star_layer_id": star_layer.id,
        "source_star_coordinate_encoding": {
            axis: asdict(encoding)
            for axis, encoding in star_layer.coordinate_encoding.items()
        },
        "native_display": _plain(scene.native_display),
        "source_ids": [r["object_id"] for r in snapshot["stars"]],
    }


class _SourceMetadataColumn:
    """Expose the shared oracle's scalar .item() interface without coercing nulls."""

    def __init__(self, rows, field):
        self.rows = rows
        self.field = field

    def __getitem__(self, index):
        import numpy as np

        return np.asarray(self.rows[index][self.field], dtype=object)


def _browser_oracle(snapshot, frame, layer_id, encoding=None):
    """Derive expected coordinates, diameters and metadata from source calls."""
    import numpy as np

    ax, ay, aw, ah = frame["frame"]["axes_svg_pt"]
    height = frame["frame"]["svg_viewbox"][3]
    stars = snapshot["stars"]
    points = {
        "x": np.array([ax + aw * row["ra"] / 360 for row in stars]),
        "y": np.array([height - (ay + ah * (90 - row["dec"]) / 180) for row in stars]),
    }
    transport = {}
    if encoding is not None:
        for axis, values in points.items():
            item = encoding[axis]
            if item["kind"] == "absolute-f64":
                transport[axis] = values
                continue
            origin, scale = item["origin"], item["scale"]
            # The wire descriptor can identify the quantization, not supply
            # expected positions. Bind its normalization to all source rows.
            if (
                item["kind"] != "relative-f32"
                or not math.isclose(origin, values.min(), abs_tol=1e-9, rel_tol=0)
                or not math.isclose(scale, np.ptp(values) or 1, abs_tol=1e-9, rel_tol=0)
            ):
                raise ValueError(
                    f"{axis} coordinate encoding disagrees with source extent"
                )
            relative = ((values - origin) / scale).astype(np.float32)
            transport[axis] = relative.astype(np.float64) * scale + origin
    return [
        {
            "layer_id": layer_id,
            "fields": list(STAR_FIELDS),
            **points,
            "transport_xy": transport,
            "size": np.array(
                [math.sqrt(call["style"]["s"]) for call in snapshot["scatter"]]
            ),
            "stroke_width": 1.0,
            "symbol": "circle",
            "clip_bounds": {
                "x_min": ax,
                "x_max": ax + aw,
                "y_min": height - ay - ah,
                "y_max": height - ay,
            },
            "metadata": {
                field: _SourceMetadataColumn(stars, field) for field in STAR_FIELDS
            },
        }
    ]


def _browser_pipeline():
    try:
        from benchmarks import interactive_scene_pipeline
    except ModuleNotFoundError:
        import interactive_scene_pipeline
    return interactive_scene_pipeline


def _browser_network(page, requests, errors, origin):
    entries = page.evaluate("""() => [...performance.getEntriesByType('navigation'),
        ...performance.getEntriesByType('resource')].map(e => ({
          url: e.name, transfer_bytes: e.transferSize, encoded_body_bytes: e.encodedBodySize,
          decoded_body_bytes: e.decodedBodySize, response_status: e.responseStatus
        }))""")
    unexpected = [
        url
        for url in requests
        if not url.startswith(origin + "/") and not url.startswith(("data:", "blob:"))
    ]
    return {
        "requests": requests[:],
        "errors": errors[:],
        "unexpected_requests": unexpected,
        "timing_scope": "current navigation; requests/errors accumulated for the page",
        "entries": entries,
        "transfer_bytes": sum(e["transfer_bytes"] for e in entries),
        "zero_transfer_resource_body_bytes": sum(
            e["encoded_body_bytes"]
            for e in entries
            if e["transfer_bytes"] == 0 and e["url"].startswith(origin + "/")
        ),
    }


def _verified_navigation(sample):
    probes = sample["oracle_verifications"][-4:]
    if len(probes) != 4 or any(p.get("verified") is not True for p in probes):
        return False
    # The common oracle already checks the missing-map struct for all gestures.
    first, click, pan, zoom = [p["geometry"] for p in probes]
    return (
        first == click
        and all(
            math.isclose(pan[axis][0] - first[axis][0], delta, abs_tol=0.1)
            and math.isclose(pan[axis][1], first[axis][1], abs_tol=1e-6)
            for axis, delta in (("x", 40), ("y", 15))
        )
        and all(abs(zoom[axis][1]) > abs(pan[axis][1]) for axis in ("x", "y"))
    )


def measure_full_map_browser(snapshot, frame, result, repeats, *, timeout_ms=120_000):
    """Measure separate cold/warm reloads and real gestures on a loopback bundle.

    External-directory and inline-inline delivery are measured. Remote/CDN
    require their own caller-supplied service and cannot prove offline use here.
    """
    import threading

    from playwright.sync_api import sync_playwright

    from starplot.cli import create_server

    if type(repeats) is not int or repeats < 1:
        raise ValueError("positive browser repetitions required")
    modes = result["delivery"]["data_mode"], result["delivery"]["library_mode"]
    if modes not in (("external", "directory"), ("inline", "inline")):
        raise ValueError("offline browser benchmark requires local delivery")
    path = Path(result["html"])
    bundle = path.with_suffix(".scene")
    server_kwargs = (
        {"allowed_page": path, "allowed_bundle": bundle}
        if modes[0] == "external"
        else {}
    )
    pipeline = _browser_pipeline()
    oracle = _browser_oracle(
        snapshot,
        frame,
        result["source_star_layer_id"],
        result["source_star_coordinate_encoding"],
    )
    server = create_server(path.parent, host="127.0.0.1", port=0, **server_kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    uri = f"{origin}/{path.name}"
    viewport = {"width": 1000, "height": 600}
    cold, warm, interactions = [], [], []
    prime = engine = measurement_error = None

    def page_with_receipts(context):
        page = context.new_page()
        requests, errors = [], []
        page.on("request", lambda request: requests.append(request.url))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "requestfailed",
            lambda request: errors.append(f"{request.failure}: {request.url}"),
        )
        page.on(
            "response",
            lambda response: (
                errors.append(f"{response.status}: {response.url}")
                if response.status >= 400
                else None
            ),
        )
        page.add_init_script("performance.setResourceTimingBufferSize(100000)")
        return page, requests, errors

    def render_sample(context):
        page, requests, errors = page_with_receipts(context)
        try:
            sample = pipeline._measure_browser_page(page, uri, timeout_ms)
            sample["network"] = _browser_network(page, requests, errors, origin)
            return sample
        finally:
            page.close()

    try:
        with sync_playwright() as playwright:
            browser = pipeline._launch_browser(playwright)
            try:
                engine = browser.version
                for _ in range(repeats):
                    context = browser.new_context(viewport=viewport)
                    try:
                        cold.append(render_sample(context))
                    finally:
                        context.close()
                context = browser.new_context(viewport=viewport)
                try:
                    # Explicit priming is retained, not counted as warm.
                    prime = render_sample(context)
                    for _ in range(repeats):
                        warm.append(render_sample(context))
                finally:
                    context.close()
                # Playwright routing disables HTTP caching. Run the blocked
                # external network check separately from cold/warm measurements.
                for _ in range(repeats):
                    context = browser.new_context(viewport=viewport)
                    try:
                        context.route(
                            "**/*",
                            lambda route: (
                                route.continue_()
                                if route.request.url.startswith(origin + "/")
                                else route.abort()
                            ),
                        )
                        page, requests, errors = page_with_receipts(context)
                        sample = pipeline._measure_interaction(
                            page, uri, timeout_ms, oracle
                        )
                        sample["network"] = _browser_network(
                            page, requests, errors, origin
                        )
                        sample["navigation_verified"] = _verified_navigation(sample)
                        interactions.append(sample)
                    finally:
                        context.close()
            finally:
                browser.close()
    except Exception as error:  # noqa: BLE001 - preserve partial failed measurement
        measurement_error = f"{type(error).__name__}: {error}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    identities = (
        "early_hover_identity",
        "early_click_identity",
        "first_hover_identity",
        "first_click_identity",
        "post_pan_pick_identity",
        "post_zoom_pick_identity",
    )
    timings = (
        "render_ms",
        "identity_ready_ms",
        "early_hover_ms",
        "early_click_ms",
        "first_hover_ms",
        "first_click_ms",
        "pan_relayout_ms",
        "post_pan_pick_ms",
        "zoom_relayout_ms",
        "post_zoom_pick_ms",
    )
    # The helper returns measured failure/None when an event cannot be proved.
    render_samples = [*cold, *warm] + ([prime] if prime else [])
    checks = {
        "complete_repetitions": (
            measurement_error is None
            and prime is not None
            and len(cold) == len(warm) == len(interactions) == repeats
        ),
        "product_render_completion": all(
            s["completion_signal"] == "starplot-product-promise" for s in render_samples
        ),
        "offline_delivery": all(
            not s["network"]["errors"] and not s["network"]["unexpected_requests"]
            for s in [*render_samples, *interactions]
        ),
        "navigation_and_missing_maps": all(
            s["navigation_verified"] for s in interactions
        ),
        "all_interaction_identities": all(
            all(s.get(key) is True for key in identities) for s in interactions
        ),
        "all_interaction_timings": all(
            all(
                isinstance(s.get(key), (int, float))
                and math.isfinite(s[key])
                and s[key] >= 0
                for key in timings
            )
            for s in interactions
        ),
    }
    return {
        "status": "measured" if all(checks.values()) else "verification_failed",
        "measurement_error": measurement_error,
        "checks": checks,
        "engine_version": engine,
        "viewport": viewport,
        "repeats": repeats,
        "measurement_scope": "product browser diagnostic; local HTTP, same process cold contexts; warm cache primed; interaction with external requests blocked; no historical baseline comparison",
        "source_oracle_sha256": _digest(
            {
                "stars": snapshot["stars"],
                "scatter": snapshot["scatter"],
                "frame": frame["frame"],
                "fields": STAR_FIELDS,
                "coordinate_encoding": result["source_star_coordinate_encoding"],
            }
        ),
        "raw_cold": cold,
        "prime": prime,
        "raw_warm": warm,
        "cold_ms": {
            f"{label}_ms": pipeline.percentile([s["elapsed_ms"] for s in cold], q)
            if cold
            else None
            for label, q in (("median", 50), ("p95", 95))
        },
        "warm_ms": {
            f"{label}_ms": pipeline.percentile([s["elapsed_ms"] for s in warm], q)
            if warm
            else None
            for label, q in (("median", 50), ("p95", 95))
        },
        "raw_interactions": interactions,
        "interaction": pipeline._summarize_interaction(interactions),
    }


def _peak_rss(who=resource.RUSAGE_SELF):
    """High-water RSS, not retained/live stage allocation or additive costs."""
    return resource.getrusage(who).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def _file_records(paths):
    records = {}
    for path in paths:
        path = Path(path).resolve()
        raw = path.read_bytes()
        records[str(path)] = {
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    return records


def _resource_inventory(output):
    result = []
    for path in sorted(output.rglob("*")):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        result.append(
            {
                "path": str(path.relative_to(output)),
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "gzip_estimate_bytes": len(gzip.compress(raw, mtime=0)),
                "role": "browser-delivered"
                if path.name == "full-map.html" or "full-map.scene" in path.parts
                else "build-only/setup",
            }
        )
    return result


def _validate_modes(data_mode, library_mode, data_url):
    from urllib.parse import urlparse

    if data_mode not in ("inline", "external", "remote") or library_mode not in (
        "inline",
        "directory",
        "cdn",
    ):
        raise ValueError("invalid delivery mode")
    if library_mode == "directory" and data_mode != "external":
        raise ValueError("directory libraries require external data")
    if data_mode == "remote":
        url = urlparse(data_url or "")
        if url.scheme not in ("http", "https") or not url.netloc:
            raise ValueError("remote data requires absolute HTTP(S) data_url")
    elif data_url is not None:
        raise ValueError("data_url is only valid for remote export")


def main():
    started = time.perf_counter()
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in (
        "skytools-root",
        "skytools-python",
        "when",
        "frame",
        "font-dir",
        "data-mode",
        "library-mode",
        "output",
    ):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--data-url")
    parser.add_argument("--pack-small-layers", action="store_true")
    parser.add_argument(
        "--browser-repeats",
        type=int,
        default=0,
        help="also measure local browser delivery (0 skips)",
    )
    args = parser.parse_args()
    _validate_modes(args.data_mode, args.library_mode, args.data_url)
    if args.pack_small_layers and args.data_mode != "external":
        raise ValueError("--pack-small-layers requires external data")
    if args.browser_repeats < 0:
        raise ValueError("browser repetitions cannot be negative")
    if args.browser_repeats and (args.data_mode, args.library_mode) not in (
        ("external", "directory"),
        ("inline", "inline"),
    ):
        raise ValueError("offline browser benchmark requires local delivery")
    if args.when != WHEN:
        raise ValueError("fixed date mismatch")
    output = Path(args.output).resolve()
    source_root = Path(args.skytools_root).resolve()
    product_root = Path(__file__).resolve().parents[1]
    font_dir = Path(args.font_dir).resolve()
    if any(
        output == p or output.is_relative_to(p) or p.is_relative_to(output)
        for p in (source_root, product_root, font_dir)
    ):
        raise ValueError(
            "output must be external and disjoint from source/product/font inputs"
        )
    if output.exists():
        raise FileExistsError("refusing stale output directory")
    template_path = Path(args.frame).resolve()
    template_bytes = template_path.read_bytes()
    if hashlib.sha256(template_bytes).hexdigest() not in (
        TEMPLATE_SHA,
        PORTABLE_TEMPLATE_SHA,
    ):
        raise ValueError("independent frame template bytes mismatch")
    frame = json.loads(template_bytes)
    input_paths = [
        Path(__file__),
        Path(__file__).with_name("skytools_full_map_source.py"),
        template_path,
        font_dir / "DejaVuSerif.ttf",
        font_dir / "LICENSE_DEJAVU",
    ]
    if args.browser_repeats:
        input_paths.extend(
            Path(__file__).with_name(name)
            for name in ("interactive_scene_pipeline.py", "interactive_early_input.py")
        )
    input_files_before = _file_records(input_paths)
    font_inputs = {}
    for name in ("DejaVuSerif.ttf", "LICENSE_DEJAVU"):
        raw = (font_dir / name).read_bytes()
        expected = next(
            v
            for k, v in frame["provenance"]["fingerprints"].items()
            if k.endswith("/" + name)
        )
        if (
            hashlib.sha256(raw).hexdigest() != expected["sha256"]
            or len(raw) != expected["bytes"]
        ):
            raise ValueError("original font/license bytes mismatch")
        font_inputs[name] = expected
    if any(n.startswith(("starplot.svg", "starplot.interactive")) for n in sys.modules):
        raise RuntimeError(
            "CLI requires fresh process before font-registry/render imports"
        )
    output.mkdir(parents=False)
    fonts = output / "data/fonts"
    fonts.mkdir(parents=True)
    for name in font_inputs:
        shutil.copyfile(font_dir / name, fonts / name)
    shutil.copyfile(template_path, output / "frame-template.json")
    os.environ["STARPLOT_DATA_PATH"] = str(output / "data")
    prepared = time.perf_counter()
    source = _source()
    source.run_capture(source_root, args.when, output / "source", args.skytools_python)
    captured = time.perf_counter()
    snapshot = json.loads((output / "source/snapshot.json").read_text())
    result = export_full_map(
        snapshot,
        frame,
        output / "full-map.html",
        data_mode=args.data_mode,
        library_mode=args.library_mode,
        data_url=args.data_url,
        pack_small_layers=args.pack_small_layers,
    )
    descriptor = result.pop("native_display")
    (output / "native-display.json").write_text(json.dumps(descriptor, indent=2))
    result["source_operation_summary"] = {
        "helper_sequence": snapshot["workflow"]["helper_sequence"],
        "source_ids": result.pop("source_ids"),
        "operations": snapshot["workflow"]["operations"],
    }
    result["source_fingerprints"] = snapshot["source_fingerprints"]
    result["adapter_input_fingerprints"] = {
        "before": input_files_before,
        "after": _file_records(input_paths),
    }
    if (
        result["adapter_input_fingerprints"]["before"]
        != result["adapter_input_fingerprints"]["after"]
    ):
        raise RuntimeError(
            "adapter/source bridge/template/font changed during functional run"
        )
    result["rendering_module_fingerprints"] = _file_records(
        {
            Path(module.__file__)
            for name, module in list(sys.modules.items())
            if name.startswith("starplot.")
            and getattr(module, "__file__", "").endswith(".py")
        }
    )
    result["font_inputs_before"] = font_inputs
    result["font_inputs_after"] = {
        name: {
            "bytes": (font_dir / name).stat().st_size,
            "sha256": hashlib.sha256((font_dir / name).read_bytes()).hexdigest(),
        }
        for name in font_inputs
    }
    result["template_sha256"] = hashlib.sha256(template_bytes).hexdigest()
    result["source_timings"] = snapshot["timings"]
    result["import_audit"] = {
        "source": snapshot["import_audit"],
        "adapter_forbidden_modules": sorted(
            n for n in sys.modules if n.split(".")[0] in ("matplotlib", "cartopy")
        ),
    }
    if result["import_audit"]["adapter_forbidden_modules"]:
        raise RuntimeError("forbidden interactive-path imports")
    result["timings"].update(
        preflight_font_template_stage_seconds=prepared - started,
        fresh_source_subprocess_seconds=captured - prepared,
        total_functional_seconds=time.perf_counter() - started,
    )
    result["peak_rss_bytes"] = _peak_rss()
    result["source_child_peak_rss_bytes"] = _peak_rss(resource.RUSAGE_CHILDREN)
    result["measurement_scope"] = (
        "one functional diagnostic, preprepared independent reference/font dependencies; not cold-first-ever or browser/performance acceptance"
    )
    result["setup_dependency"] = {
        "template": str(template_path),
        "font_dir": str(font_dir),
        "reference_preparation_seconds": "NOT_MEASURED_HERE",
        "reference_preparation_cost": "NONZERO_EXTERNAL_PREREQUISITE",
        "source_cache": "fresh child; source loader cache semantics retained",
    }
    inventory_started = time.perf_counter()
    result["resources"] = _resource_inventory(output)
    result["resource_totals"] = {
        role: {
            "files": sum(r["role"] == role for r in result["resources"]),
            "raw_bytes": sum(
                r["bytes"] for r in result["resources"] if r["role"] == role
            ),
            "gzip_estimate_bytes": sum(
                r["gzip_estimate_bytes"]
                for r in result["resources"]
                if r["role"] == role
            ),
        }
        for role in ("browser-delivered", "build-only/setup")
    }
    result["resource_accounting"] = {
        "gzip": "per-file deterministic gzip estimate, not observed server compression",
        "shared_cache_hit_bytes": "NOT_MEASURED",
        "report_self_inventory": "excluded",
        "browser_network": "NOT_MEASURED",
    }
    result["timings"]["resource_hash_gzip_inventory_seconds"] = (
        time.perf_counter() - inventory_started
    )
    result["timings"]["total_through_resource_inventory_seconds"] = (
        time.perf_counter() - started
    )
    result["stage_peak_rss_bytes"]["resource_inventory"] = _peak_rss()
    if args.browser_repeats:
        try:
            result["browser"] = measure_full_map_browser(
                snapshot, frame, result, args.browser_repeats
            )
        except Exception as error:  # noqa: BLE001 - retain functional evidence on browser failure
            result["browser"] = {
                "status": "measurement_failed",
                "error": f"{type(error).__name__}: {error}",
            }
        result["browser_acceptance"] = result["browser"]["status"]
        result["resource_accounting"]["browser_network"] = (
            "observed PerformanceResourceTiming in browser receipt"
        )
        result["resource_accounting"]["shared_cache_hit_bytes"] = (
            "zero_transfer_resource_body_bytes in browser receipt; excludes nonzero-transfer revalidation"
        )
        result["timings"]["total_through_browser_seconds"] = (
            time.perf_counter() - started
        )
        result["adapter_input_fingerprints"]["after"] = _file_records(input_paths)
        if result["adapter_input_fingerprints"]["after"] != input_files_before:
            raise RuntimeError("benchmark inputs changed during browser measurement")
        result["measurement_scope"] = (
            "one functional diagnostic plus local browser repetitions, with "
            "preprepared independent reference/font dependencies; no cold-first-ever or "
            "historical performance comparison"
        )
    result["command"] = list(sys.argv)
    result["runtime"] = {
        "interpreter": sys.executable,
        "python": sys.version,
        "rss_semantics": "process high-water bytes at each stage, not additive retained allocations",
        "startup_stdlib_import_seconds": "NOT_MEASURED",
    }
    (output / "report.json").write_text(json.dumps(result, indent=2))
    print(
        json.dumps(
            {
                "output": str(output),
                "counts": result["counts"],
                "browser_acceptance": result["browser_acceptance"],
            }
        )
    )
    if args.browser_repeats and result["browser_acceptance"] != "measured":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
