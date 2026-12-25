"""Supplemental unchanged-example stages; never a whole-migration PASS.

Workers are serial fresh processes. One-repeat development probes are explicitly
below-five evidence, not performance acceptance. The optional browser phase
measures the same retained external delivery. No original native raster or
inline HTML is generated.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import math
import os
import platform
import random
import re
import resource
import runpy
import statistics
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
FAMILIES = {
    "map": ("map_orion", "MapPlot"),
    "zenith": ("star_chart_detail", "ZenithPlot"),
    "horizon": ("horizon_double_cluster", "HorizonPlot"),
    "optic": ("optic_orion_nebula", "OpticPlot"),
    "galaxy": ("galaxy", "GalaxyPlot"),
}
STAGES = ("imports", "record", "compile", "export")
BROWSER_METRICS = (
    "cold_render_ms",
    "warm_render_ms",
    "identity_ready_ms",
    "first_hover_ms",
    "first_click_ms",
    "pan_relayout_ms",
    "post_pan_pick_ms",
    "zoom_relayout_ms",
    "post_zoom_pick_ms",
)
BYTE_CATEGORIES = (
    "arrow",
    "manifest",
    "html",
    "loader",
    "adapter",
    "css",
    "fonts",
    "vendor",
    "other",
)
DEPENDENCIES = (
    "starplot",
    "numpy",
    "pyarrow",
    "ibis-framework",
    "shapely",
    "skyfield",
    "pydantic",
)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def plain(value):
    if isinstance(value, Mapping):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if hasattr(value, "tolist"):
        return value.tolist()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def write_json(path, value):
    Path(path).write_text(json.dumps(plain(value), indent=2, allow_nan=False) + "\n")


def export_call(node):
    return {
        "args": [ast.literal_eval(v) for v in node.args],
        "kwargs": {v.arg: ast.literal_eval(v.value) for v in node.keywords},
    }


def validate_source_pair(native, interactive, plot_class):
    """Permit only the known plot import/class substitution and added export."""
    originals = ast.parse(native)
    candidate = ast.parse(interactive)
    calls = {}
    for tree, is_interactive in ((originals, False), (candidate, True)):
        body = []
        for node in tree.body:
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                continue  # Module documentation, never executable draw code.
            if isinstance(node, ast.ImportFrom):
                if is_interactive and node.module == "starplot.interactive":
                    if (
                        len(node.names) != 1
                        or node.names[0].name != "Interactive" + plot_class
                    ):
                        raise ValueError("unexpected interactive import")
                    if node.names[0].asname is not None:
                        raise ValueError("unexpected plot alias")
                    continue
                if node.module == "starplot":
                    node.names = [n for n in node.names if n.name != plot_class]
                    if not node.names:
                        continue
            call = node.value if isinstance(node, ast.Expr) else None
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr in ("export", "export_html")
            ):
                if (
                    not isinstance(call.func.value, ast.Name)
                    or call.func.value.id != "p"
                ):
                    raise ValueError("unexpected export receiver")
                key = ("interactive_" if is_interactive else "native_") + call.func.attr
                if key in calls:
                    raise ValueError("multiple export calls")
                calls[key] = export_call(call)
                if call.func.attr == "export_html":
                    if not is_interactive:
                        raise ValueError("unexpected native HTML export")
                    continue
            if is_interactive:
                for item in ast.walk(node):
                    if (
                        isinstance(item, ast.Name)
                        and item.id == "Interactive" + plot_class
                    ):
                        item.id = plot_class
            body.append(node)
        tree.body = body
    if ast.dump(originals) != ast.dump(candidate):
        raise ValueError(
            "draw/style source drift outside allowed import/class/export changes"
        )
    if set(calls) != {"native_export", "interactive_export", "interactive_export_html"}:
        raise ValueError("missing expected export calls")
    if calls["native_export"] != calls["interactive_export"]:
        raise ValueError("native export changed")
    html = calls["interactive_export_html"]
    if html["kwargs"] != {"data_mode": "inline", "library_mode": "inline"}:
        raise ValueError("original inline delivery contract changed")
    return {
        "native_export": calls["native_export"],
        "html_export": html,
        "original_delivery": html["kwargs"],
    }


def source_contract(root, family):
    name, plot_class = FAMILIES[family]
    native = root / f"examples/{name}.py"
    interactive = root / f"examples/interactive/{name}_interactive.py"
    contract = validate_source_pair(
        native.read_text(), interactive.read_text(), plot_class
    )
    contract.update(
        {
            "native_source": str(native),
            "interactive_source": str(interactive),
            "native_sha256": digest(native),
            "interactive_sha256": digest(interactive),
            "plot_class": "Interactive" + plot_class,
        }
    )
    return contract


@contextmanager
def capture_exports(plot_class, contract):
    """Patch only this class's export slots, restoring inherited slots too."""
    missing = object()
    saved = {
        name: plot_class.__dict__.get(name, missing)
        for name in ("export", "export_html")
    }
    state = {"plot": None, "native_calls": 0, "html_calls": 0}

    def intercept(kind, obj, args, kwargs):
        if {"args": list(args), "kwargs": kwargs} != contract[kind + "_export"]:
            raise ValueError("unexpected export call")
        if state["plot"] is not None and state["plot"] is not obj:
            raise RuntimeError("multiple plot instances exported")
        state["plot"] = obj
        state[kind + "_calls"] += 1
        if state[kind + "_calls"] != 1:
            raise RuntimeError("expected exactly one export per kind")

    plot_class.export = lambda obj, *args, **kwargs: intercept(
        "native", obj, args, kwargs
    )
    plot_class.export_html = lambda obj, *args, **kwargs: intercept(
        "html", obj, args, kwargs
    )
    try:
        yield state
        if state["native_calls"] != 1 or state["html_calls"] != 1:
            raise RuntimeError("expected exactly one native and one HTML export")
    finally:
        for name, original in saved.items():
            if original is missing:
                delattr(plot_class, name)
            else:
                setattr(plot_class, name, original)


def rss_mb(raw, system):
    return float(raw) / (1024 * 1024 if system == "darwin" else 1024)


def rss_snapshot():
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "raw": raw,
        "unit": "bytes" if sys.platform == "darwin" else "KiB",
        "platform": sys.platform,
        "mb": rss_mb(raw, sys.platform),
    }


def fingerprint_files(root, paths):
    records = [
        {
            "path": str(path.relative_to(root)),
            "sha256": digest(path),
            "bytes": path.stat().st_size,
        }
        for path in sorted(set(paths))
    ]
    return {
        "fingerprint": hashlib.sha256(
            json.dumps(records, sort_keys=True).encode()
        ).hexdigest(),
        "files": records,
    }


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def source_provenance():
    paths = [ROOT / p for p in git("ls-files", "src/starplot").splitlines()]
    paths += [
        Path(__file__).resolve(),
        ROOT / "benchmarks/interactive_scene_pipeline.py",
        ROOT / "benchmarks/interactive_early_input.py",
        ROOT / "benchmarks/representative_family_oracle.py",
        ROOT / "pyproject.toml",
    ]
    for name, _ in FAMILIES.values():
        paths += [
            ROOT / f"examples/{name}.py",
            ROOT / f"examples/interactive/{name}_interactive.py",
        ]
    result = fingerprint_files(ROOT, paths)
    result.update(
        {
            "git_sha": git("rev-parse", "HEAD"),
            "dirty_paths": git(
                "status", "--porcelain", "--untracked-files=all"
            ).splitlines(),
            "tracked_diff_sha256": hashlib.sha256(
                subprocess.check_output(["git", "-C", str(ROOT), "diff", "HEAD", "--"])
            ).hexdigest(),
            "scope": "tool, matched benchmark utilities, pyproject, tracked runtime, five source pairs",
        }
    )
    return result


def guard_source(before, after):
    if before["fingerprint"] != after["fingerprint"]:
        raise ValueError("scoped source drift during batch; refusing aggregates")


def delivery_bytes(directory):
    categories = dict.fromkeys(BYTE_CATEGORIES, 0)
    files = []
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("delivery symlink cannot be accounted as a regular file")
        if not path.is_file():
            continue
        name = path.name
        if path.suffix == ".arrow" or re.fullmatch(r"layers-[0-9a-f]{64}[.]bin", name):
            # V1 contains concatenated original Arrow streams, no compression
            # or header. Count every physical byte in the same data category.
            category = "arrow"
        elif name == "manifest.json":
            category = "manifest"
        elif path.suffix == ".html":
            category = "html"
        elif name == "starplot-scene-loader.js":
            category = "loader"
        elif name in ("plotly-scene-adapter.js", "starplot-selection.js"):
            category = "adapter"
        elif path.suffix == ".css":
            category = "css"
        elif path.suffix in (".ttf", ".otf", ".woff", ".woff2"):
            category = "fonts"
        elif (
            "vendor" in path.parts
            or name == "vendor.js"
            or (
                name.startswith(("plotly-starplot-", "apache-arrow-"))
                and name.endswith(".js")
            )
        ):
            category = "vendor"
        else:
            category = "other"
        size = path.stat().st_size
        categories[category] += size
        files.append(
            {
                "path": str(path.relative_to(directory)),
                "bytes": size,
                "category": category,
                "sha256": digest(path),
            }
        )
    return {
        "total": sum(categories.values()),
        "categories": categories,
        "files": files,
        "definition": "sum every unique actual regular delivered path once; no debug files",
    }


def integer_bytes(value):
    return type(value) is int and value >= 0


def valid_sha256(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(c in "0123456789abcdef" for c in value)
    )


def resource_fingerprint(files):
    """Hash the bounded font/catalog inventory, independently of tracked source."""
    if not isinstance(files, list) or not files:
        raise ValueError("missing input resource files")
    paths = set()
    for record in files:
        if (
            not isinstance(record, dict)
            or set(record) != {"path", "bytes", "sha256"}
            or not isinstance(record["path"], str)
            or not Path(record["path"]).is_absolute()
            or record["path"] in paths
            or not integer_bytes(record["bytes"])
            or not valid_sha256(record["sha256"])
        ):
            raise ValueError("invalid input resource evidence")
        paths.add(record["path"])
    return hashlib.sha256(
        json.dumps(sorted(files, key=lambda r: r["path"]), sort_keys=True).encode()
    ).hexdigest()


def guard_resources(before, after):
    if (
        before.get("fingerprint") != resource_fingerprint(before.get("files"))
        or after.get("fingerprint") != resource_fingerprint(after.get("files"))
        or before["fingerprint"] != after["fingerprint"]
    ):
        raise ValueError(
            "input resource drift during worker/batch; refusing aggregates"
        )


def comparable_inputs(sample):
    """Comparable inputs only: never PID, sys.path, elapsed time or output path."""
    environment = sample.get("environment")
    required = (
        "host",
        "platform",
        "machine",
        "python_executable",
        "python_version",
        "starplot_origin",
    )
    optional_defaults = ("pythonhashseed", "data_path", "cache_path", "config_path")
    if (
        not isinstance(environment, dict)
        or any(
            not isinstance(environment.get(k), str) or not environment[k]
            for k in required
        )
        or any(
            k not in environment
            or (environment[k] is not None and not isinstance(environment[k], str))
            for k in optional_defaults
        )
        or environment.get("cache_policy")
        != "fresh Python process; shared OS disk/cache state not cold"
    ):
        raise ValueError("missing/invalid comparable environment evidence")
    dependencies = environment.get("dependencies")
    if not isinstance(dependencies, dict) or any(
        not isinstance(dependencies.get(k), str) or not dependencies[k]
        for k in DEPENDENCIES
    ):
        raise ValueError("missing/invalid dependency evidence")
    observer = plain(sample.get("observer"))
    viewport = plain(sample.get("viewport"))
    if (
        not isinstance(observer, dict)
        or set(observer) != {"dt", "lat", "lon", "elevation"}
        or not isinstance(observer["dt"], str)
        or not observer["dt"]
        or any(
            isinstance(observer[k], bool)
            or not isinstance(observer[k], (int, float))
            or not math.isfinite(observer[k])
            for k in ("lat", "lon", "elevation")
        )
    ):
        raise ValueError("missing/invalid observer evidence")
    if (
        not isinstance(viewport, dict)
        or any(
            not finite(viewport.get(k)) or viewport[k] <= 0
            for k in ("reference_width", "reference_height")
        )
        or not isinstance(viewport.get("data_bounds"), dict)
        or any(
            isinstance(viewport["data_bounds"].get(k), bool)
            or not isinstance(viewport["data_bounds"].get(k), (int, float))
            or not math.isfinite(viewport["data_bounds"][k])
            for k in ("x_min", "x_max", "y_min", "y_max")
        )
    ):
        raise ValueError("missing/invalid viewport evidence")
    inputs = sample.get("input_files")
    if not isinstance(inputs, dict):
        raise ValueError("missing resource snapshot evidence")  # noqa: TRY004 - evidence rejection
    fingerprint = resource_fingerprint(inputs.get("files"))
    if any(
        sample.get(k) != fingerprint
        for k in ("resource_fingerprint_before", "resource_fingerprint_after")
    ):
        raise ValueError("missing/mismatched before/after resource evidence")
    if inputs.get("fingerprint") != fingerprint:
        raise ValueError("resource fingerprint does not bind input file hashes")
    result = {
        "environment": {
            k: environment[k] for k in (*required, *optional_defaults, "cache_policy")
        },
        "dependencies": dependencies,
        "observer": observer,
        "viewport": viewport,
        "resource_fingerprint": fingerprint,
    }
    # Also refuse nonfinite fields elsewhere in the full viewport input record.
    json.dumps(result, allow_nan=False)
    return result


def validate_delivery(sample, expected_directory=None):
    """Require declared evidence AND bind it to the retained regular files."""
    if sample.get("original_delivery") != {
        "data_mode": "inline",
        "library_mode": "inline",
    } or sample.get("measured_delivery") != {
        "data_mode": "external",
        "library_mode": "directory",
    }:
        raise ValueError("missing/incorrect original and measured delivery modes")
    counters = sample.get("export_counters")
    expected = {
        "native_suppressed": 1,
        "inline_suppressed": 1,
        "native_rasters": 0,
        "scene_exports": 1,
    }
    if (
        not isinstance(counters, dict)
        or counters != expected
        or any(type(value) is not int for value in counters.values())
    ):
        raise ValueError("missing/incorrect export counters")
    evidence = sample.get("delivery_bytes")
    if not isinstance(evidence, dict) or not integer_bytes(evidence.get("total")):
        raise ValueError("missing/invalid delivered byte total")
    categories = evidence.get("categories")
    files = evidence.get("files")
    if (
        not isinstance(categories, dict)
        or set(categories) != set(BYTE_CATEGORIES)
        or any(not integer_bytes(v) for v in categories.values())
        or not isinstance(files, list)
        or not files
    ):
        raise ValueError("missing/invalid delivery categories or files")
    sums = dict.fromkeys(BYTE_CATEGORIES, 0)
    paths = set()
    for record in files:
        if not isinstance(record, dict) or set(record) != {
            "path",
            "bytes",
            "category",
            "sha256",
        }:
            raise ValueError("invalid delivered file record")
        name = record["path"]
        if (
            not isinstance(name, str)
            or not name
            or "\\" in name
            or "\0" in name
            or PurePosixPath(name).is_absolute()
            or ".." in PurePosixPath(name).parts
            or str(PurePosixPath(name)) != name
            or name in paths
            or not integer_bytes(record["bytes"])
            or record["category"] not in sums
            or not valid_sha256(record["sha256"])
        ):
            raise ValueError("invalid/nonunique delivered path/size/hash/category")
        paths.add(name)
        sums[record["category"]] += record["bytes"]
    if sums != categories or sum(sums.values()) != evidence["total"]:
        raise ValueError("delivered byte/category/file sums disagree")
    if any(
        categories[k] <= 0
        for k in ("arrow", "manifest", "html", "loader", "adapter", "fonts", "vendor")
    ):
        raise ValueError("missing required delivered bundle category")
    root = sample.get("retained_delivery_root")
    if not isinstance(root, str) or not Path(root).is_absolute():
        raise ValueError("missing absolute retained delivery directory")
    directory = Path(root)
    if (
        expected_directory is not None
        and directory.resolve() != Path(expected_directory).resolve()
    ):
        raise ValueError("retained delivery does not match known worker directory")
    if directory.name != "delivery" or directory.is_symlink() or not directory.is_dir():
        raise ValueError("invalid retained delivery directory")
    actual = delivery_bytes(directory)
    if (
        actual["total"] != evidence["total"]
        or actual["categories"] != categories
        or actual["files"] != sorted(files, key=lambda r: r["path"])
    ):
        raise ValueError(
            "retained delivery files differ from declared paths/hashes/bytes"
        )
    return directory.resolve()


def semantic_counts(scene, scene_hash):
    counts = {
        "scene_hash": scene_hash,
        "layers": len(scene.layers),
        "native_nodes": len(scene.native_display["nodes"]),
        "table_rows": 0,
        "identity_rows": 0,
        "star_identity_rows": 0,
        "dso_polygon_vertices": 0,
    }
    stars, dsos = set(), set()
    layer_counts = []
    for layer in scene.layers:
        rows = layer.data.row_count
        counts["table_rows"] += rows
        layer_counts.append({"id": layer.id, "kind": layer.kind.value, "rows": rows})
        if layer.interaction.value == "none" or "object_id" not in layer.data.columns:
            continue
        ids = [str(v) for v in layer.data["object_id"]]
        counts["identity_rows"] += rows
        types = layer.data["type"] if "type" in layer.data.columns else [None] * rows
        for identity, object_type in zip(ids, types, strict=True):
            if object_type == "star":
                counts["star_identity_rows"] += 1
                stars.add(identity)
            elif object_type == "dso":
                dsos.add(identity)
                if layer.kind.value == "polygon":
                    counts["dso_polygon_vertices"] += 1
    counts.update(
        {
            "star_objects": len(stars),
            "dso_objects": len(dsos),
            "layer_counts": layer_counts,
        }
    )
    return counts


def finite(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (float, int))
        and math.isfinite(value)
        and value >= 0
    )


def aggregate_samples(samples, fingerprint):
    if len(samples) < 5:
        raise ValueError("at least five fresh worker samples required")
    pids = set()
    expected = samples[0]
    expected_inputs = comparable_inputs(expected)
    delivery_roots = set()
    for sample in samples:
        if sample.get("status") != "measured":
            raise ValueError("failed or missing worker sample")
        if (
            sample.get("family") not in FAMILIES
            or not isinstance(sample.get("seed"), int)
            or isinstance(sample["seed"], bool)
        ):
            raise ValueError("missing family/seed evidence")
        semantic = sample.get("semantic")
        count_keys = (
            "layers",
            "native_nodes",
            "table_rows",
            "identity_rows",
            "star_identity_rows",
            "star_objects",
            "dso_objects",
            "dso_polygon_vertices",
        )
        if not isinstance(semantic, dict):
            raise ValueError("missing semantic evidence")  # noqa: TRY004 - evidence rejection contract
        scene_hash = semantic.get("scene_hash", "")
        if (
            not isinstance(scene_hash, str)
            or not scene_hash.startswith("sha256:")
            or len(scene_hash) != 71
            or any(c not in "0123456789abcdef" for c in scene_hash[7:])
        ):
            raise ValueError("invalid SceneHash")
        if any(
            not isinstance(semantic.get(k), int)
            or isinstance(semantic[k], bool)
            or semantic[k] < 0
            for k in count_keys
        ):
            raise ValueError("missing/invalid semantic counts")
        if not (
            semantic["star_objects"]
            <= semantic["star_identity_rows"]
            <= semantic["identity_rows"]
            <= semantic["table_rows"]
            and semantic["dso_polygon_vertices"] <= semantic["identity_rows"]
            and semantic["dso_objects"] <= semantic["identity_rows"]
        ):
            raise ValueError("inconsistent business identity counts")
        layer_counts = semantic.get("layer_counts")
        if (
            not isinstance(layer_counts, list)
            or len(layer_counts) != semantic["layers"]
            or sum(layer.get("rows", -1) for layer in layer_counts)
            != semantic["table_rows"]
        ):
            raise ValueError("missing/inconsistent layer row evidence")
        pid = sample.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid in pids:
            raise ValueError("workers must have distinct fresh process identities")
        pids.add(pid)
        if sample.get("source_fingerprint") != fingerprint:
            raise ValueError("source drift")
        if comparable_inputs(sample) != expected_inputs:
            raise ValueError(
                "comparable environment/resource/observer/viewport input drift"
            )
        directory = validate_delivery(sample)
        if directory in delivery_roots:
            raise ValueError("each fresh worker must retain its own delivery directory")
        delivery_roots.add(directory)
        for key in ("semantic", "family", "seed"):
            if sample.get(key) != expected.get(key):
                raise ValueError(f"worker {key} drift")
        for stage in STAGES:
            timing = sample.get("timings", {}).get(stage + "_seconds")
            rss = sample.get("rss", {}).get(stage, {})
            if (
                not finite(timing)
                or not finite(rss.get("mb"))
                or not finite(rss.get("raw"))
            ):
                raise ValueError("missing/nonfinite timings or RSS")
            unit = "bytes" if rss.get("platform") == "darwin" else "KiB"
            if (
                not isinstance(rss.get("platform"), str)
                or not rss["platform"]
                or rss.get("unit") != unit
                or rss.get("mb") != rss_mb(rss["raw"], rss.get("platform"))
            ):
                raise ValueError("invalid RSS units/conversion")
    # Reuse the matched harness's interpolation convention, not its gate schema.
    spec = importlib.util.spec_from_file_location(
        "representative_matched_utilities",
        ROOT / "benchmarks/interactive_scene_pipeline.py",
    )
    utilities = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(utilities)

    timings = {}
    for stage in STAGES:
        values = [s["timings"][stage + "_seconds"] for s in samples]
        timings[stage + "_seconds"] = {
            "median": statistics.median(values),
            "p95": utilities.percentile(values, 95),
        }
    return {
        "stage_status": "COMPLETE",
        "sample_count": len(samples),
        "timings": timings,
        "overall": "NOT_MEASURED",
        "browser": "NOT_MEASURED",
        "interaction": "NOT_MEASURED",
        "comparison": "not_available",
    }


def aggregate_browser_samples(samples):
    """Aggregate all repetitions, refusing missing or unverifiable evidence."""
    try:
        from benchmarks.interactive_scene_pipeline import percentile
    except ModuleNotFoundError:
        from interactive_scene_pipeline import percentile

    failures, measured = [], []
    for index, sample in enumerate(samples, 1):
        browser = sample.get("browser")
        if not isinstance(browser, dict):
            failures.append({"sample": index, "error": "missing browser observation"})
            continue
        source = (
            Path(sample["retained_delivery_root"]).parent
            / "browser-source-targets.json"
        )
        if (
            browser.get("status") != "measured"
            or not source.is_file()
            or digest(source) != browser.get("source_sha256")
            or not all(finite(browser.get(key)) for key in BROWSER_METRICS)
            or not browser.get("engine_version")
            or any(
                browser.get(f"{phase}_navigation", {}).get("completion_signal")
                != "starplot-product-promise"
                for phase in ("cold", "warm", "offline")
            )
            or browser.get("offline_rendered") is not True
            or set(browser.get("network", {})) != {"cold", "warm", "offline"}
            or any(
                not receipt.get("resources")
                or receipt.get("external_requests") != []
                or not finite(receipt.get("transfer_bytes"))
                for receipt in browser.get("network", {}).values()
            )
            or [r.get("metric") for r in browser.get("identity_receipts", [])]
            != [
                "first_hover_ms",
                "first_click_ms",
                "post_pan_pick_ms",
                "post_zoom_pick_ms",
            ]
            or any(
                r.get("verified") is not True
                for r in browser.get("identity_receipts", [])
            )
            or [r.get("metric") for r in browser.get("navigation_receipts", [])]
            != ["pan_relayout_ms", "zoom_relayout_ms"]
            or any(
                r.get("verified") is not True
                for r in browser.get("navigation_receipts", [])
            )
        ):
            failures.append(
                {
                    "sample": index,
                    "error": browser.get("error", "incomplete browser receipt"),
                }
            )
            continue
        targets = json.loads(source.read_text())["targets"]
        if any(
            _aim_family(receipt["geometry"], targets, receipt["expected"]["client"])
            != receipt["expected"]
            or family_identity_match(receipt["expected"], receipt["event"]) is not True
            for receipt in browser["identity_receipts"]
        ):
            failures.append(
                {"sample": index, "error": "saved source/gesture identity mismatch"}
            )
            continue
        policy, early = browser.get("grid_policy"), browser.get("early_input", {})
        if policy == "eager":
            valid_early = (
                browser.get("grid_warm_ms") == -1
                and early.get("status") == "not_applicable"
            )
        else:
            valid_early = (
                policy == "deferred"
                and finite(browser.get("grid_warm_ms"))
                and set(early) == {"hover", "click"}
                and all(
                    r.get("status") == "measured"
                    and r.get("identity") is True
                    and finite(r.get("ms"))
                    and family_early_receipt_verified(targets, r)
                    for r in early.values()
                )
            )
        if not valid_early:
            failures.append(
                {
                    "sample": index,
                    "error": "missing grid readiness / early gesture proof",
                }
            )
            continue
        if measured and any(
            browser.get(key) != measured[0].get(key)
            for key in ("viewport", "engine_version", "cache_policy", "grid_policy")
        ):
            failures.append(
                {"sample": index, "error": "browser measurement input drift"}
            )
            continue
        measured.append(browser)
    if failures or len(samples) < 5:
        return {
            "status": "failed",
            "failures": failures,
            "raw_sample_count": len(samples),
            "interaction": "INCOMPLETE",
        }

    def summarize(values):
        return {
            "raw": values,
            "median": statistics.median(values),
            "p95": percentile(values, 95),
        }

    timings = {key: summarize([r[key] for r in measured]) for key in BROWSER_METRICS}
    interaction = {key: timings[key] for key in BROWSER_METRICS[2:]}
    if measured[0]["grid_policy"] == "deferred":
        for kind in ("hover", "click"):
            interaction[f"early_{kind}_ms"] = summarize(
                [r["early_input"][kind]["ms"] for r in measured]
            )
        interaction["grid_warm_ms"] = summarize([r["grid_warm_ms"] for r in measured])
    else:
        interaction["grid_warm_ms"] = {
            "status": "not_applicable",
            "raw": [-1] * len(measured),
        }
    return {
        "status": "measured",
        "sample_count": len(samples),
        "timings": timings,
        "interaction": interaction,
        "network_transfer_bytes": {
            phase: summarize([r["network"][phase]["transfer_bytes"] for r in measured])
            for phase in ("cold", "warm", "offline")
        },
    }


def create_output(path):
    path.mkdir(parents=True, exist_ok=False)


def run_process(command, directory, root):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + str(root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with (
        (directory / "stdout.txt").open("w") as out,
        (directory / "stderr.txt").open("w") as err,
    ):
        process = subprocess.run(
            command, cwd=root, env=env, stdout=out, stderr=err, check=False
        )
    result = {"returncode": process.returncode, "command": command, "cwd": str(root)}
    write_json(directory / "process.json", result)
    return result


def environment_evidence():
    import starplot

    dependencies = {}
    for package in DEPENDENCIES:
        try:
            dependencies[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            dependencies[package] = "not-installed-as-distribution"
    return {
        "python_executable": sys.executable,
        "python_version": sys.version,
        "sys_path": sys.path,
        "starplot_origin": starplot.__file__,
        "dependencies": dependencies,
        "host": platform.node(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "pythonhashseed": os.environ.get("PYTHONHASHSEED"),
        "cache_policy": "fresh Python process; shared OS disk/cache state not cold",
        "data_path": os.environ.get("STARPLOT_DATA_PATH"),
        "cache_path": os.environ.get("XDG_CACHE_HOME"),
        "config_path": os.environ.get("XDG_CONFIG_HOME"),
    }


def resource_files():
    roots = [ROOT / "src/starplot/data", ROOT / "src/starplot/styles"]
    data_root = Path(os.environ.get("STARPLOT_DATA_PATH", ROOT))
    roots.append(data_root / "fonts")
    paths = set()
    # These official examples read catalogs/ephemerides directly under the
    # configured locator. Do not inventory copied delivery fonts, virtualenvs
    # or previous evidence when the locator itself is the worktree root.
    for entries in [data_root.glob("*"), *(root.rglob("*") for root in roots)]:
        for path in entries:
            if path.is_file() and path.suffix in (
                ".parquet",
                ".bsp",
                ".ttf",
                ".otf",
                ".woff2",
            ):
                paths.add(path.resolve())
    records = [
        {"path": str(path), "bytes": path.stat().st_size, "sha256": digest(path)}
        for path in sorted(paths)
    ]
    return {
        "definition": "available catalog/font input inventory, not an access trace",
        "files": records,
        "fingerprint": resource_fingerprint(records),
    }


def family_targets(scene, captured, bound):
    """Bound a small source-derived set of isolated, clipped marker centers.

    Row indices refer to the original unfiltered marker batch. A marker near
    another identity or an identity polygon is unsuitable for a deterministic
    timing probe; any actual paint occlusion still has to pass real picking.
    """
    import numpy as np
    from shapely import Polygon, contains_xy

    from starplot.interactive.scene import final_scene_coordinates

    layers = {layer.id: layer for layer in scene.layers}
    markers = [record for record in bound if record["kind"] == "markers"]
    polygons = [
        Polygon(record["geometry"]["rings"][0])
        for record in bound
        if record["kind"] == "polygon"
    ]
    if not markers:
        raise ValueError("family oracle contains no selectable marker rows")
    centers = np.concatenate(
        [
            np.column_stack((record["geometry"]["x"], record["geometry"]["y"]))
            for record in markers
        ]
    )
    sizes = np.concatenate(
        [np.asarray(record["geometry"]["sizes"]) for record in markers]
    )
    order = np.argsort(centers[:, 0], kind="stable")
    sorted_x = centers[order, 0]
    max_radius = float(np.max(sizes)) / 2 + 4
    targets = []
    offset = 0
    for record in markers:
        shape = record["geometry"]
        layer = layers[record["layer_id"]]
        x, y = np.asarray(shape["x"]), np.asarray(shape["y"])
        size = np.asarray(shape["sizes"])
        opacity = np.asarray(shape["opacity"])
        clip = Polygon(record["clip"]["points"]) if record["clip"] else None
        viable = (size >= 4) & (opacity > 0) & (record["ancestor_opacity"] > 0)
        if clip is not None:
            viable &= contains_xy(clip.buffer(-3), x, y)
        for polygon in polygons:
            viable &= ~contains_xy(polygon.buffer(3), x, y)
        rows = np.flatnonzero(viable)
        # Spread targets through each independently recorded layer.
        rows = rows[:: max(1, len(rows) // 512)]
        final_x, final_y = final_scene_coordinates(layer)
        for row in rows:
            px, py = x[row], y[row]
            left = np.searchsorted(sorted_x, px - max_radius)
            right = np.searchsorted(sorted_x, px + max_radius, side="right")
            near = order[left:right]
            near = near[near != offset + row]
            if np.any(
                np.hypot(centers[near, 0] - px, centers[near, 1] - py)
                <= sizes[near] / 2 + 4
            ):
                continue
            # Geometry was strictly bound by the source oracle, including
            # encoding precision. Retain the exact reconstructed wire values
            # used by the public event while deriving metadata from source.
            values = record["business_metadata"][row]
            fields = list(layer.hover_fields)
            customdata = [
                values.get(field, "" if layer.data[field].dtype.kind in "US" else None)
                for field in fields
            ]
            targets.append(
                {
                    "source_address": record["source_address"],
                    "layerId": record["layer_id"],
                    "sourceRow": int(row),
                    "x": float(final_x[row]),
                    "y": float(final_y[row]),
                    "source_xy": [float(px), float(py)],
                    "customdata": customdata,
                    "fields": fields,
                }
            )
        offset += len(x)
    if not targets:
        raise ValueError(
            "no isolated source marker center available for a family probe"
        )
    return targets


def _aim_family(geometry, targets, pointer=None):
    for target in targets:
        client = [
            round(
                geometry["offset"][i]
                + geometry[axis][0]
                + geometry[axis][1] * target[axis]
            )
            for i, axis in enumerate(("x", "y"))
        ]
        if all(
            20 < client[i] < geometry["viewport"][i] - 20
            and 20 < client[i] - geometry["offset"][i] < geometry["bounds"][i] - 20
            for i in (0, 1)
        ) and (pointer is None or client == pointer):
            return {**target, "client": client}
    return None


def normalize_family_event(expected, event):
    """Encode observed IEEE-754 metadata without losing missing-value proof.

    The independent source oracle binds missing numeric metadata to Arrow
    float64 NaN. A browser event may therefore carry NaN for source None.
    Only this exact source-field case has null semantics; all other
    non-finite metadata is explicitly tagged and cannot pass identity.
    Timing and coordinates are deliberately untouched.
    """
    if not isinstance(event, dict) or not isinstance(event.get("customdata"), list):
        return
    try:
        from benchmarks.representative_family_oracle import NUMERIC_FIELDS
    except ModuleNotFoundError:
        from representative_family_oracle import NUMERIC_FIELDS
    actual = event["customdata"]
    fields = expected.get("fields", []) if isinstance(expected, dict) else []
    wanted = expected.get("customdata", []) if isinstance(expected, dict) else []
    same_row = isinstance(expected, dict) and (
        event.get("layerId") == expected.get("layerId")
        and event.get("sourceRow") == expected.get("sourceRow")
        and len(fields) == len(wanted) == len(actual)
    )
    nonfinite = []
    for index, value in enumerate(actual):
        if not isinstance(value, float) or math.isfinite(value):
            continue
        field = fields[index] if same_row else None
        label = "NaN" if math.isnan(value) else "Infinity" if value > 0 else "-Infinity"
        missing = same_row and field in NUMERIC_FIELDS and wanted[index] is None and label == "NaN"
        nonfinite.append({"index": index, "field": field, "value": label, "source_missing": missing})
        actual[index] = None if missing else {"nonfinite_metadata": label}
    if nonfinite:
        event["nonfinite_metadata"] = nonfinite


def family_identity_match(expected, event):
    """Revalidate normalized identity and its retained raw missing proof."""
    try:
        from benchmarks.interactive_scene_pipeline import _source_identity_match
        from benchmarks.representative_family_oracle import NUMERIC_FIELDS
    except ModuleNotFoundError:
        from interactive_scene_pipeline import _source_identity_match
        from representative_family_oracle import NUMERIC_FIELDS
    verified = _source_identity_match(expected, event)
    if verified is not True:
        return verified
    observations = event.get("nonfinite_metadata", [])
    if not isinstance(observations, list):
        return False
    indices = set()
    fields = expected.get("fields", [])
    for observation in observations:
        if not isinstance(observation, dict):
            return False
        index = observation.get("index")
        if (
            type(index) is not int or not 0 <= index < len(fields)
            or index >= len(expected["customdata"]) or index in indices
            or observation.get("field") != fields[index] or fields[index] not in NUMERIC_FIELDS
            or observation.get("value") != "NaN" or observation.get("source_missing") is not True
            or expected["customdata"][index] is not None or event["customdata"][index] is not None
        ):
            return False
        indices.add(index)
    return True


def family_early_receipt_verified(targets, receipt):
    """Rebind a persisted strict early gesture to its source and timeline."""
    try:
        from benchmarks.interactive_early_input import evaluate_early_input
    except ModuleNotFoundError:
        from interactive_early_input import evaluate_early_input
    verification = receipt.get("source_verification", {})
    if not isinstance(verification, dict) or not isinstance(receipt.get("timing"), dict):
        return False
    expected = verification.get("expected")
    geometry = verification.get("geometry")
    if not isinstance(expected, dict) or not isinstance(geometry, dict):
        return False
    try:
        return (
            _aim_family(geometry, targets, expected.get("client")) == expected
            and family_identity_match(expected, receipt.get("event")) is True
            and evaluate_early_input(receipt["timing"])["status"] == "measured"
        )
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return False


def _measure_family_gestures(page, utilities, targets, timeout_ms):
    """Observe trusted physical picks and actual changed-axis relayouts."""
    page.evaluate("""() => {
        const gd = document.getElementById('starplot-chart');
        window.__familyEvents = [];
        window.__familyInput = [];
        window.__familyLayouts = [];
        for (const kind of ['hover', 'click']) gd.on('plotly_' + kind, e => {
            const p = e?.points?.[0], meta = p?.data?.meta;
            const index = p?.pointIndex ?? p?.pointNumber;
            window.__familyEvents.push({
                kind, layerId: meta?.starplot_layer_id ?? null,
                sourceRow: meta?.starplot_source_rows?.[index] ?? null,
                x: p?.x ?? null, y: p?.y ?? null, customdata: p?.customdata ?? null,
            });
        });
        for (const kind of ['pointermove', 'pointerdown', 'pointerup', 'wheel']) {
            window.addEventListener(kind, e => window.__familyInput.push({
                kind, trusted: e.isTrusted, client: [e.clientX, e.clientY]
            }), true);
        }
        gd.on('plotly_relayout', () => window.__familyLayouts.push([
            ...gd._fullLayout.xaxis.range, ...gd._fullLayout.yaxis.range
        ]));
    }""")
    warm = page.wait_for_function(
        """() => {
        const gd = document.getElementById('starplot-chart');
        const pick = gd._starplotGridPick;
        return !pick?.entries?.length ? -1
            : Number.isFinite(pick.warmedAt) ? pick.warmedAt : false;
    }""",
        timeout=timeout_ms,
    ).json_value()
    render_ms = float(page.evaluate("document.body.dataset.starplotRenderMs"))
    result = {
        "grid_warm_ms": warm,
        "identity_ready_ms": render_ms if warm == -1 else warm,
        "grid_policy": "eager" if warm == -1 else "deferred",
        "identity_receipts": [],
        "navigation_receipts": [],
    }

    def aim():
        geometry = utilities._source_oracle_geometry(page)
        target = _aim_family(geometry, targets)
        if target is None:
            raise ValueError(
                "no reachable independent source marker in current viewport"
            )
        return target, geometry

    def pick(kind, timing):
        target, geometry = aim()
        pointer = target["client"]
        page.mouse.move(1, 1)
        page.wait_for_timeout(80)
        utilities._wait_single_gesture(page, timeout_ms)
        page.evaluate("window.__familyEvents.length = window.__familyInput.length = 0")
        started = time.perf_counter()
        if kind == "hover":
            page.mouse.move(*pointer)
        else:
            page.mouse.click(*pointer)
        page.wait_for_function(
            "kind => window.__familyEvents.some(e => e.kind === kind)",
            arg=kind,
            timeout=timeout_ms,
        )
        elapsed = (time.perf_counter() - started) * 1000
        receipt = page.evaluate(
            "kind => ({event: window.__familyEvents.find(e => e.kind === kind), input: window.__familyInput})",
            kind,
        )
        normalize_family_event(target, receipt["event"])
        trusted = any(
            item["trusted"] is True
            and item["client"] == pointer
            and item["kind"] == ("pointermove" if kind == "hover" else "pointerup")
            for item in receipt["input"]
        )
        verified = (
            trusted
            and family_identity_match(target, receipt["event"]) is True
        )
        result[timing] = elapsed
        result["identity_receipts"].append(
            {
                "metric": timing,
                "expected": target,
                "geometry": geometry,
                "verified": verified,
                **receipt,
            }
        )

    def navigate(kind, timing):
        target, _geometry = aim()
        x, y = target["client"]
        utilities._wait_single_gesture(page, timeout_ms)
        page.mouse.move(x, y)
        before = page.evaluate("""() => {
            const gd = document.getElementById('starplot-chart');
            window.__familyLayouts.length = window.__familyInput.length = 0;
            return [...gd._fullLayout.xaxis.range, ...gd._fullLayout.yaxis.range];
        }""")
        started = time.perf_counter()
        if kind == "pan":
            page.mouse.down()
            page.mouse.move(x + 15, y + 10, steps=5)
            page.mouse.up()
        else:
            page.mouse.wheel(0, -140)
        page.wait_for_function(
            "before => window.__familyLayouts.some(r => r.some((v, i) => v !== before[i]))",
            arg=before,
            timeout=timeout_ms,
        )
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        result[timing] = (time.perf_counter() - started) * 1000
        receipt = page.evaluate(
            "() => ({after: window.__familyLayouts.at(-1), input: window.__familyInput})"
        )
        gesture = "pointerup" if kind == "pan" else "wheel"
        result["navigation_receipts"].append(
            {
                "metric": timing,
                "before": before,
                **receipt,
                "verified": receipt["after"] != before
                and any(
                    item["kind"] == gesture and item["trusted"] is True
                    for item in receipt["input"]
                ),
            }
        )

    pick("hover", "first_hover_ms")
    pick("click", "first_click_ms")
    navigate("pan", "pan_relayout_ms")
    pick("click", "post_pan_pick_ms")
    navigate("zoom", "zoom_relayout_ms")
    pick("click", "post_zoom_pick_ms")
    return result


def _network_receipt(page, requests, origin):
    resources = page.evaluate("""() => [
        ...performance.getEntriesByType('navigation'),
        ...performance.getEntriesByType('resource')
    ].map(e => ({url:e.name, kind:e.entryType, transfer:e.transferSize,
        encoded:e.encodedBodySize, decoded:e.decodedBodySize}))""")
    external = [
        url
        for url in requests
        if urlsplit(url).scheme in ("http", "https")
        and urlsplit(url).netloc != urlsplit(origin).netloc
    ]
    return {
        "requests": list(requests),
        "external_requests": external,
        "resources": resources,
        "transfer_bytes": sum(entry["transfer"] for entry in resources),
        "encoded_body_bytes": sum(entry["encoded"] for entry in resources),
        "cache_hit_resources": [
            entry["url"]
            for entry in resources
            if entry["transfer"] == 0 and entry["encoded"] > 0
        ],
    }


def measure_family_browser(delivery, viewport, targets, timeout_ms=30_000):
    """Measure one retained bundle, fresh and warm HTTP cache then offline.

    The actual browser engine and viewport are part of the receipt. Only the
    isolated offline probe installs routing, which would disable HTTP caching.
    """
    from playwright.sync_api import sync_playwright

    from starplot.cli import create_server

    try:
        from benchmarks import interactive_scene_pipeline as utilities
        from benchmarks.interactive_early_input import measure_early_input
    except ModuleNotFoundError:
        import interactive_scene_pipeline as utilities
        from interactive_early_input import measure_early_input

    server = create_server(delivery, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    uri = origin + "/scene.html"
    result = {"status": "failed", "viewport": viewport, "network": {}}
    try:
        with sync_playwright() as playwright:
            browser = utilities._launch_browser(playwright)
            try:
                result["engine_version"] = browser.version
                result["cache_policy"] = (
                    "fresh Chromium context cold; same context warm; separate network-denied offline control"
                )
                context = browser.new_context(
                    viewport=viewport, device_scale_factor=1, service_workers="block"
                )
                try:
                    for phase in ("cold", "warm"):
                        page = context.new_page()
                        page.add_init_script(
                            "performance.setResourceTimingBufferSize(10000)"
                        )
                        requests = []
                        page.on(
                            "request",
                            lambda request, log=requests: log.append(request.url),
                        )
                        try:
                            sample = utilities._measure_browser_page(
                                page, uri, timeout_ms
                            )
                            if (
                                page.evaluate("document.body.dataset.starplotRendered")
                                != "true"
                                or sample["completion_signal"]
                                != "starplot-product-promise"
                            ):
                                raise ValueError("product render completion absent")
                            result[f"{phase}_render_ms"] = sample["elapsed_ms"]
                            result[f"{phase}_navigation"] = sample
                            if phase == "warm":
                                result.update(
                                    _measure_family_gestures(
                                        page, utilities, targets, timeout_ms
                                    )
                                )
                            result["network"][phase] = _network_receipt(
                                page, requests, origin
                            )
                        finally:
                            page.close()
                    if result["grid_policy"] == "deferred":
                        early = {}
                        for kind in ("hover", "click"):
                            page = context.new_page()
                            page.add_init_script(
                                "performance.setResourceTimingBufferSize(10000)"
                            )
                            requests = []
                            page.on(
                                "request",
                                lambda request, log=requests: log.append(request.url),
                            )
                            verification = {}

                            def verify_early(
                                page, aim, event, pointer, receipt=verification
                            ):
                                geometry = utilities._source_oracle_geometry(page)
                                expected = _aim_family(
                                    geometry, targets, pointer["client"]
                                )
                                receipt.update(
                                    {"geometry": geometry, "expected": expected}
                                )
                                normalize_family_event(expected, event)
                                return family_identity_match(expected, event)

                            try:
                                early[kind] = measure_early_input(
                                    page,
                                    uri,
                                    kind,
                                    timeout_ms,
                                    lambda _page: {
                                        "candidates": [
                                            [target["x"], target["y"]]
                                            for target in targets
                                        ]
                                    },
                                    verify_early,
                                )
                                early[kind]["source_verification"] = verification
                                # Even an unverified early observation must
                                # remain serializable and must not hide NaN.
                                normalize_family_event(verification.get("expected"), early[kind].get("event"))
                                fast_ready = early[kind].get("ready_before_handler_evidence", {})
                                normalize_family_event(verification.get("expected"), fast_ready.get("event"))
                                early[kind]["network"] = _network_receipt(
                                    page, requests, origin
                                )
                            finally:
                                page.close()
                        result["early_input"] = early
                    else:
                        result["early_input"] = {
                            "status": "not_applicable",
                            "reason": "eager identity; no deferred grid",
                        }
                finally:
                    context.close()
                offline = browser.new_context(
                    viewport=viewport, device_scale_factor=1, service_workers="block"
                )
                try:
                    page = offline.new_page()
                    page.add_init_script(
                        "performance.setResourceTimingBufferSize(10000)"
                    )
                    requests = []
                    page.on("request", lambda request: requests.append(request.url))
                    offline.route(
                        "**/*",
                        lambda route: (
                            route.continue_()
                            if urlsplit(route.request.url).netloc
                            == urlsplit(origin).netloc
                            else route.abort()
                        ),
                    )
                    result["offline_navigation"] = utilities._measure_browser_page(
                        page, uri, timeout_ms
                    )
                    result["offline_rendered"] = (
                        page.evaluate("document.body.dataset.starplotRendered")
                        == "true"
                        and result["offline_navigation"]["completion_signal"]
                        == "starplot-product-promise"
                    )
                    result["network"]["offline"] = _network_receipt(
                        page, requests, origin
                    )
                finally:
                    offline.close()
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001 - retain failed/partial measurements
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    if (
        result["offline_rendered"]
        and all(
            not receipt["external_requests"] for receipt in result["network"].values()
        )
        and all(receipt["verified"] for receipt in result["identity_receipts"])
        and all(receipt["verified"] for receipt in result["navigation_receipts"])
        and (
            result["grid_policy"] == "eager"
            or all(
                probe["status"] == "measured"
                and probe["identity"] is True
                and not probe["network"]["external_requests"]
                for probe in result["early_input"].values()
            )
        )
    ):
        result["status"] = "measured"
    return result


def _measure_worker(family, seed, directory, provenance, *, browser=False):
    contract = source_contract(ROOT, family)
    started = time.perf_counter()
    random.seed(seed)
    import numpy as np

    np.random.seed(seed)
    interactive = importlib.import_module("starplot.interactive")
    tree = ast.parse(Path(contract["interactive_source"]).read_text())
    imports = ast.Module(
        body=[n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))],
        type_ignores=[],
    )
    # Only committed, AST-validated imports; draw bodies execute once via runpy.
    exec(compile(imports, contract["interactive_source"], "exec"), {})  # noqa: S102
    plot_class = getattr(interactive, contract["plot_class"])
    from starplot.interactive import export_scene_html

    timings = {"imports_seconds": time.perf_counter() - started}
    rss = {"imports": rss_snapshot()}
    write_json(directory / "stages.json", {"timings": timings, "rss": rss})
    write_json(directory / "source-contract.json", contract)
    write_json(directory / "provenance.json", provenance)
    environment = environment_evidence()
    origin = Path(environment["starplot_origin"]).resolve()
    if not origin.is_relative_to(ROOT / "src"):
        raise ValueError("source-first module origin required")
    begin = time.perf_counter()
    with capture_exports(plot_class, contract) as captured:
        namespace = runpy.run_path(contract["interactive_source"], run_name="__main__")
    timings["record_seconds"] = time.perf_counter() - begin
    rss["record"] = rss_snapshot()
    write_json(directory / "stages.json", {"timings": timings, "rss": rss})
    plot = captured["plot"]
    if namespace.get("p") is not plot:
        raise ValueError("unexpected script plot")
    begin = time.perf_counter()
    scene = plot.compile_scene()
    timings["compile_seconds"] = time.perf_counter() - begin
    rss["compile"] = rss_snapshot()
    write_json(directory / "stages.json", {"timings": timings, "rss": rss})
    delivery = directory / "delivery"
    create_output(delivery)
    begin = time.perf_counter()
    exported = export_scene_html(
        scene, delivery / "scene.html", data_mode="external", library_mode="directory"
    )
    timings["export_seconds"] = time.perf_counter() - begin
    rss["export"] = rss_snapshot()
    write_json(directory / "stages.json", {"timings": timings, "rss": rss})
    observer = plot.observer
    result = {
        "status": "measured",
        "family": family,
        "seed": seed,
        "pid": os.getpid(),
        "source_fingerprint": provenance["fingerprint"],
        "timings": timings,
        "rss": rss,
        "rss_definition": "cumulative process high-water after each stage; no independent allocation deltas",
        "imports_definition": "seeded NumPy/product and original script import preloads; source evidence hashing excluded",
        "record_definition": "actual unchanged runpy construction/draw including cached import statements",
        "compile_definition": "first Scene compile including pending scalar pick flush",
        "export_definition": "one public export_scene_html of compiled Scene; external/directory supplemental delivery",
        "startup_seconds": started - PROCESS_STARTED,
        "startup_definition": "CLI dispatch/source contract/provenance before worker imports; interpreter/stdlib startup excluded",
        "semantic": semantic_counts(scene, exported.scene_hash),
        "delivery_bytes": delivery_bytes(delivery),
        "retained_delivery_root": str(delivery.resolve()),
        "original_delivery": contract["original_delivery"],
        "measured_delivery": {"data_mode": "external", "library_mode": "directory"},
        "export_counters": {
            "native_suppressed": captured["native_calls"],
            "inline_suppressed": captured["html_calls"],
            "native_rasters": 0,
            "scene_exports": 1,
        },
        "observer": {
            key: getattr(observer, key, None)
            for key in ("dt", "lat", "lon", "elevation")
        },
        "viewport": scene.viewport,
        "constructor_source": [
            ast.unparse(n)
            for n in tree.body
            if isinstance(n, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id in ("p", "observer", "dt")
                for t in n.targets
            )
        ],
        "environment": environment,
        "browser": "NOT_MEASURED",
        "interaction": "NOT_MEASURED",
        "overall": "NOT_MEASURED",
    }
    if browser:
        try:
            from benchmarks.representative_family_oracle import (
                bind_family_oracle,
                capture_example_source,
            )
        except ModuleNotFoundError:
            from representative_family_oracle import (
                bind_family_oracle,
                capture_example_source,
            )

        source = capture_example_source(plot)
        bound = bind_family_oracle(scene, source)
        targets = family_targets(scene, source, bound)
        targets_path = directory / "browser-source-targets.json"
        write_json(targets_path, {"objects": bound, "targets": targets})
        viewport = {
            "width": math.ceil(source.width),
            "height": math.ceil(source.height),
        }
        browser_result = measure_family_browser(delivery, viewport, targets)
        browser_result["source_sha256"] = digest(targets_path)
        result["browser"] = result["interaction"] = browser_result
        write_json(directory / "browser.json", browser_result)
    return result


def worker(family, seed, directory, *, browser=False):
    provenance = source_provenance()
    before = resource_files()
    write_json(directory / "resources-before.json", before)
    try:
        result = _measure_worker(family, seed, directory, provenance, browser=browser)
    finally:
        after = resource_files()
        write_json(directory / "resources-after.json", after)
        guard_resources(before, after)
        guard_source(provenance, source_provenance())
    result.update(
        {
            "input_files": after,
            "resource_fingerprint_before": before["fingerprint"],
            "resource_fingerprint_after": after["fingerprint"],
        }
    )
    comparable_inputs(result)
    validate_delivery(result, directory / "delivery")
    write_json(directory / "sample.json", result)
    print(
        json.dumps(
            {
                "family": family,
                "pid": os.getpid(),
                "timings": result["timings"],
                "scene_hash": result["semantic"]["scene_hash"],
            }
        )
    )
    return result


def svg_finalization_control(directory):
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot, export_scene_html

    plot = InteractiveMapPlot(
        projection=Miller(), ra_min=30, ra_max=60, dec_min=0, dec_max=10, resolution=300
    )
    style = {"marker": {"symbol": "ellipse", "fill": "red", "size": 5}}
    plot.marker(
        40,
        5,
        style=style,
        legend_label="Real scalar control",
        metadata={"type": "dso", "object_id": "dso:control"},
    )
    plot.legend()
    plot.marker(
        42, 5, style=style, metadata={"type": "star", "object_id": "star:control"}
    )
    pending = len(plot.canvas._pending_picks)
    before = plot.compile_scene()
    first = export_scene_html(
        before,
        directory / "before.html",
        data_mode="external",
        library_mode="directory",
    )
    plot.export(directory / "control.svg")
    after = plot.compile_scene()
    second = export_scene_html(
        after, directory / "after.html", data_mode="external", library_mode="directory"
    )
    result = {
        "pending_before_compile": pending,
        "legend_handles": len(plot._legend_handles),
        "legend_nodes": sum(
            "legend" in str(node) for node in before.native_display["nodes"]
        ),
        "before": semantic_counts(before, first.scene_hash),
        "after": semantic_counts(after, second.scene_hash),
    }
    if (
        not pending
        or not result["legend_handles"]
        or not result["legend_nodes"]
        or result["before"] != result["after"]
    ):
        raise ValueError("SVG finalization legend/pending-pick control failed")
    write_json(directory / "finalization-control.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--families", default=",".join(FAMILIES))
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--seed", type=int, default=20261013)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--browser",
        action="store_true",
        help="measure cold/warm Chromium render, real identity gestures and offline delivery",
    )
    parser.add_argument(
        "--development",
        action="store_true",
        help="allow below-five probes; no acceptance",
    )
    parser.add_argument("--worker", choices=FAMILIES, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        try:
            worker(args.worker, args.seed, args.output.resolve(), browser=args.browser)
            return 0
        except Exception as exc:  # noqa: BLE001 - persist any failed worker, never accept it
            write_json(
                args.output / "failure.json",
                {"status": "failed", "pid": os.getpid(), "error": str(exc)},
            )
            traceback.print_exc()
            return 1
    families = args.families.split(",")
    if (
        not families
        or len(set(families)) != len(families)
        or any(f not in FAMILIES for f in families)
    ):
        parser.error("families must be unique names from " + ",".join(FAMILIES))
    if args.repeats < 1 or (args.repeats < 5 and not args.development):
        parser.error("at least five repeats required unless --development")
    output = args.output.resolve()
    create_output(output)
    before = source_provenance()
    write_json(output / "source-before.json", before)
    resources_before = resource_files()
    write_json(output / "resources-before.json", resources_before)
    summary = {
        "schema": "representative-family-stages-v1",
        "development": args.development,
        "families": {},
        "overall": "NOT_MEASURED",
        "browser": "NOT_MEASURED",
        "interaction": "NOT_MEASURED",
        "comparison": "not_available",
        "browser_requested": args.browser,
    }
    failed = False
    try:
        for family in families:
            samples = []
            for index in range(args.repeats):
                directory = output / family / f"sample-{index + 1:02d}"
                create_output(directory)
                command = [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--worker",
                    family,
                    "--seed",
                    str(args.seed),
                    "--output",
                    str(directory),
                ]
                if args.browser:
                    command.append("--browser")
                process = run_process(command, directory, ROOT)
                guard_source(before, source_provenance())
                resources_after = resource_files()
                write_json(output / "resources-after.json", resources_after)
                guard_resources(resources_before, resources_after)
                if process["returncode"]:
                    failed = True
                    samples.append({"status": "failed", "process": process})
                else:
                    sample = json.loads((directory / "sample.json").read_text())
                    comparable_inputs(sample)
                    validate_delivery(sample, directory / "delivery")
                    if (
                        sample["resource_fingerprint_before"]
                        != resources_before["fingerprint"]
                    ):
                        raise ValueError("worker/batch resource drift")
                    samples.append(sample)
                    if (
                        args.browser
                        and sample.get("browser", {}).get("status") != "measured"
                    ):
                        failed = True
            record = {"raw_samples": samples, "stage_status": "DEVELOPMENT_BELOW_FIVE"}
            if args.repeats >= 5:
                record.update(aggregate_samples(samples, before["fingerprint"]))
                if args.browser:
                    record["browser"] = aggregate_browser_samples(samples)
                    record["interaction"] = record["browser"]["interaction"]
                    if record["browser"]["status"] != "measured":
                        failed = True
            elif any(s["status"] != "measured" for s in samples):
                record["stage_status"] = "FAILED"
            summary["families"][family] = record
        after = source_provenance()
        guard_source(before, after)
        write_json(output / "source-after.json", after)
        resources_after = resource_files()
        write_json(output / "resources-after.json", resources_after)
        guard_resources(resources_before, resources_after)
    except Exception as exc:  # noqa: BLE001 - preserve partial batch and nonzero failure
        failed = True
        summary["error"] = str(exc)
        traceback.print_exc()
    if args.browser:
        summary["browser"] = summary["interaction"] = (
            "FAILED" if failed else "DEVELOPMENT" if args.development else "MEASURED"
        )
    summary["status"] = (
        "FAILED"
        if failed
        else (
            "DEVELOPMENT"
            if args.development
            else "BROWSER_AND_STAGES"
            if args.browser
            else "STAGES_ONLY"
        )
    )
    write_json(output / "summary.json", summary)
    print(
        json.dumps(
            {
                "status": summary["status"],
                "output": str(output),
                "overall": "NOT_MEASURED",
            }
        )
    )
    return 1 if failed else 0


PROCESS_STARTED = time.perf_counter()

if __name__ == "__main__":
    raise SystemExit(main())
