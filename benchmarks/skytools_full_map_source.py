"""SHA-bound, source-only capture of one actual Skytools full-map fixture.

No rendering or geometry lowering. Namespace shells bypass eager application
initializers, not the actual loaders. Audit hooks are execution safeguards, not
a hostile-code sandbox. Invoke the CLI to create a disposable guarded child.
"""

from __future__ import annotations
import __future__

import argparse
import ast
import errno
import hashlib
import importlib
import importlib.metadata
import json
import logging
import math
import os
import subprocess
import sys
import time
import traceback
import types
from datetime import datetime
from pathlib import Path

WHEN = "2026-10-14T12:00:00+00:00"
PREFIX = "skytools/server/core/starmap/"
PLOTTING_SHA = "456a537e5bd6ac4c50690b103c6c59738c019925f519daf8ff1969c360fc3ac0"
INPUT_HASHES = {
    PREFIX
    + "data/hyg_v38.csv": "f85288f582e0fcd3043b51de6da85eea5e2e56c02601feb87bf3dbb033c83a45",
    PREFIX
    + "data/constellations.bounds.json": "c8784cc7be117b96a3e5b4926e414501f001df2128827ef3a708a52bec60a2bd",
    PREFIX
    + "data/constellations.json": "ab4ae692027cbc042c0d6791a84456a65eb7c55656107fd00c58ff6e55d4d8b2",
    "skytools/data/constellationship.fab": "ea70df9c191baeffe3b45eea21396341600c42718ca9c62292ce1ca8faa9526c",
    "skytools/data/hip_main.dat": "cdd27ec321ed0c2dca4ce749bbd0ae58852e31e9efbd195039ccd85d557d3188",
    PREFIX
    + "config/starmap.json": "182201e4767019b75d307e7dfd90ca8fbf849635861e31eec1104e6f9223fd81",
}
PACKAGES = (
    "skytools",
    "skytools.server",
    "skytools.server.core",
    "skytools.server.core.starmap",
    "skytools.server.core.constellations",
    "skytools.server.utils",
)
SIGNATURES = {
    "plot_star": ("ax", "star", "config"),
    "plot_stars": ("ax", "stars", "config"),
    "plot_line_segment_with_meridian": ("ax", "ra1", "dec1", "ra2", "dec2"),
    "plot_grid": ("ax", "config"),
    "plot_constellation_boundaries": ("ax", "data", "config"),
    "plot_constellation_lines": ("ax", "data", "config"),
    "plot_constellation_names": ("ax", "data", "config"),
}
SOURCE_FILES = {
    PREFIX + "plotting.py": PLOTTING_SHA,
    PREFIX
    + "data_loaders.py": "bb4498b72440af7d66afd7ae86aed9edefe8231effae9ed60e43c84b400f6c50",
    PREFIX
    + "coordinate_utils.py": "ba190f7bdcb8a2a60378dc36d10b99900716ff9980608a85a14f6d7d9f5b440d",
    PREFIX + "config.py": None,
    "skytools/server/utils/data_manager.py": None,
    "skytools/server/utils/format.py": None,
    "skytools/server/core/constellations/constellation_lines_loader.py": None,
    **{name.replace(".", "/") + "/__init__.py": None for name in PACKAGES},
}
_CHILD = False


def fingerprint_files(root, expected):
    result = {}
    for name, required in expected.items():
        path = root / name
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if required is not None and digest != required:
            raise ValueError(f"source/input hash mismatch: {name}")
        result[name] = {"sha256": digest, "bytes": path.stat().st_size}
    return result


def extract_helpers(text, filename, namespace, expected_sha):
    if hashlib.sha256(text.encode()).hexdigest() != expected_sha:
        raise ValueError("plotting source hash mismatch")
    tree = ast.parse(text, filename)
    selected, hashes = [], {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name not in SIGNATURES:
            continue
        args = node.args
        variadic = node.name == "plot_line_segment_with_meridian"
        if (
            not isinstance(node, ast.FunctionDef)
            or node.decorator_list
            or node.name in hashes
            or args.defaults
            or args.kw_defaults
            or args.posonlyargs
            or args.kwonlyargs
            or args.vararg
            or tuple(arg.arg for arg in args.args) != SIGNATURES[node.name]
            or (args.kwarg.arg if args.kwarg else None)
            != ("kwargs" if variadic else None)
        ):
            raise ValueError(f"unexpected helper definition/signature: {node.name}")
        selected.append(node)
        hashes[node.name] = hashlib.sha256(
            ast.get_source_segment(text, node).encode()
        ).hexdigest()
    if set(hashes) != set(SIGNATURES):
        raise ValueError("missing selected helper")
    module = ast.Module(body=selected, type_ignores=[])
    # The seven complete SHA-bound source FunctionDefs are deliberately run.
    exec(  # noqa: S102 - seven complete SHA-bound FunctionDefs only
        compile(
            module,
            filename,
            "exec",
            flags=__future__.annotations.compiler_flag,
            dont_inherit=True,
        ),
        namespace,
    )
    return namespace, hashes


def _number(value):
    if isinstance(value, (str, bool)):
        raise TypeError("numeric source value required")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("nonfinite drawing value")
    return result


class CallSink:
    """Only the five operations exercised by the unchanged source helpers."""

    def __init__(self):
        self.scatter_calls = []
        self.lines = []
        self.annotations = []
        self.operations = []
        self.category = None
        self.identity = None

    def _record(self, target, operation, values, style):
        item = {
            "operation": operation,
            "category": self.category,
            "object_id": self.identity,
            **values,
            "style": style,
        }
        item["source_helper"] = {
            "grid": "plot_grid",
            "stars": "plot_star",
            "boundaries": "plot_constellation_boundaries",
            "constellation_lines": "plot_constellation_lines",
            "constellation_names": "plot_constellation_names",
        }.get(self.category)
        self.operations.append(
            {"operation": operation, "category": self.category, "index": len(target)}
        )
        target.append(item)

    def scatter(self, x, y, *, s, color, alpha):
        self._record(
            self.scatter_calls,
            "scatter",
            {"x": _number(x), "y": _number(y)},
            {"s": _number(s), "color": _color(color), "alpha": _number(alpha)},
        )

    def annotate(
        self, text, xy, *, xytext, textcoords, fontsize, color, alpha, ha=None, va=None
    ):
        if not isinstance(text, str) or textcoords != "offset points":
            raise TypeError("unexpected source annotation")
        if (ha, va) not in ((None, None), ("center", "bottom")):
            raise TypeError("unexpected source alignment")
        self._record(
            self.annotations,
            "annotate",
            {"text": text, "xy": _pair(xy)},
            {
                "xytext": _pair(xytext),
                "textcoords": textcoords,
                "fontsize": _number(fontsize),
                "color": _color(color),
                "alpha": _number(alpha),
                "ha": ha,
                "va": va,
            },
        )

    def plot(self, x, y, *, color, alpha, linestyle, linewidth):
        if linestyle not in ("-", "--"):
            raise TypeError("unexpected line style")
        self._record(
            self.lines,
            "plot",
            {"x": _pair(x), "y": _pair(y)},
            {
                "color": _color(color),
                "alpha": _number(alpha),
                "linestyle": linestyle,
                "linewidth": _number(linewidth),
            },
        )

    def axvline(self, x, *, color, alpha, linestyle, linewidth):
        self._axis_line(
            "axvline", {"x": _number(x)}, color, alpha, linestyle, linewidth
        )

    def axhline(self, y, *, color, alpha, linestyle, linewidth):
        self._axis_line(
            "axhline", {"y": _number(y)}, color, alpha, linestyle, linewidth
        )

    def _axis_line(self, operation, values, color, alpha, linestyle, linewidth):
        if linestyle != "-":
            raise TypeError("unexpected grid style")
        self._record(
            self.lines,
            operation,
            values,
            {
                "color": _color(color),
                "alpha": _number(alpha),
                "linestyle": linestyle,
                "linewidth": _number(linewidth),
            },
        )


def _pair(value):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise TypeError("source pair required")
    return [_number(v) for v in value]


def _color(value):
    if not isinstance(value, str) or not value:
        raise TypeError("source color required")
    return value


def _safe(value):
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_safe(v) for v in value]
    if hasattr(value, "item"):
        return _safe(value.item())
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    raise TypeError(f"not JSON-safe: {type(value).__name__}")


def source_records(rows):
    result, seen = [], set()
    for index, row in enumerate(rows):
        identity = row.get("id")
        if (
            identity is None
            or isinstance(identity, (bool, str))
            or not math.isfinite(identity)
            or int(identity) != identity
        ):
            raise ValueError(f"invalid HYG identity at row {index}")
        object_id = f"hyg:{int(identity)}"
        if object_id in seen:
            raise ValueError(f"duplicate HYG identity: {object_id}")
        seen.add(object_id)
        raw = {
            key: row[key] for key in ("id", "hip", "hd", "proper", "ra", "dec", "mag")
        }
        normalized = _safe(raw)
        result.append(
            {
                **normalized,
                "object_id": object_id,
                "source_row": index,
                "missing": {key: value is None for key, value in normalized.items()},
            }
        )
    return result


def validate_constellations(data):
    if not data["lines"] or not data["bounds"] or not len(data["info"]):
        raise ValueError(
            "empty constellation loader result (possible swallowed failure)"
        )


def capture_star_calls(helpers, sink, stars, config, records):
    """Bind identities around unchanged plot_star, preserving plot_stars order."""
    sink.category = "stars"
    for index, ((_, row), record) in enumerate(
        zip(stars.iterrows(), records, strict=True)
    ):
        if (
            row["id"] != record["id"]
            or record["source_row"] != index
            or record["object_id"] != f"hyg:{int(row['id'])}"
        ):
            raise ValueError("source identity/order mismatch before helper call")
        sink.identity = record["object_id"]
        helpers["plot_star"](sink, row, config)
    sink.identity = None


class ExecutionGuard:
    """Deny effects outside output, recording attempted prohibited actions."""

    def __init__(self, writable, source_root):
        self.writable = Path(writable).resolve()
        self.source_root = Path(source_root).resolve()
        self.attempts = []
        self.existing_directory_calls = []
        self.cwd = Path.cwd().resolve()

    def unexplained_attempts(self):
        probes = [a for a in self.attempts if a.get("expected_refused_probe")]
        return [
            a for a in self.attempts if not a.get("expected_refused_probe")
        ] + probes[1:]

    def __call__(self, event, args):
        denied = False
        if (
            event == "import" and args[0].split(".")[0] in ("matplotlib", "cartopy")
        ) or event in (
            "socket.connect",
            "socket.bind",
            "socket.getaddrinfo",
            "socket.gethostbyname",
            "socket.gethostbyaddr",
            "socket.getnameinfo",
            "socket.sendto",
            "socket.sendmsg",
            "subprocess.Popen",
            "os.system",
            "os.posix_spawn",
            "os.fork",
            "os.forkpty",
            "os.exec",
            "os.spawn",
        ):
            denied = True
        elif event == "open":
            path, _mode, flags = args
            writing = bool(
                flags
                & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            )
            if writing and not isinstance(path, int):
                denied = not Path(path).resolve().is_relative_to(self.writable)
        elif event in (
            "os.remove",
            "os.rmdir",
            "os.rename",
            "os.mkdir",
            "os.link",
            "os.symlink",
            "os.chmod",
            "os.truncate",
            "os.utime",
        ):
            paths = (
                args[:2]
                if event in ("os.rename", "os.link", "os.symlink")
                else args[:1]
            )
            denied = any(
                not Path(p).resolve().is_relative_to(self.writable) for p in paths
            )
            # Actual DataManager calls makedirs(exist_ok=True) on this existing
            # directory. Reproduce EEXIST before any filesystem effect.
            if (
                event == "os.mkdir"
                and Path(args[0]).resolve()
                in (self.source_root / "skytools/data", self.cwd)
                and Path(args[0]).is_dir()
            ):
                self.existing_directory_calls.append(str(args[0]))
                # Reproduce the existing-directory OS result without issuing
                # a mkdir syscall at all (even if an external actor races us).
                raise FileExistsError(
                    errno.EEXIST, "audited pre-existing directory", args[0]
                )
        if denied:
            stack = traceback.extract_stack()
            probe = (
                event == "socket.bind"
                and args[1] == ("::1", 0)
                and any(
                    frame.name == "_has_ipv6"
                    and frame.filename.endswith("/urllib3/util/connection.py")
                    for frame in stack
                )
            )
            self.attempts.append(
                {
                    "event": event,
                    "arguments": repr(args),
                    "outcome": "REFUSED_BEFORE_EFFECT",
                    "expected_refused_probe": probe,
                    "stack": [
                        {"filename": f.filename, "function": f.name, "line": f.lineno}
                        for f in stack
                    ],
                }
            )
            raise PermissionError(f"source capture prohibited action: {event}")


def capture_full_map_calls(root: Path, when: str) -> dict:
    if when != WHEN:
        raise ValueError("fixed source date required")
    if not _CHILD:
        raise RuntimeError("capture must run in the disposable guarded child")
    started = time.perf_counter()
    root = Path(root).resolve()
    before = fingerprint_files(root, {**SOURCE_FILES, **INPUT_HASHES})
    for name in PACKAGES:
        if name in sys.modules:
            raise RuntimeError(f"source namespace already loaded: {name}")
        module = types.ModuleType(name)
        module.__path__ = [str(root.joinpath(*name.split(".")))]
        sys.modules[name] = module
    import numpy as np

    base = "skytools.server.core.starmap"
    config_module = importlib.import_module(base + ".config")
    loaders = importlib.import_module(base + ".data_loaders")
    importlib.import_module(base + ".coordinate_utils")
    namespace = {"__package__": base, "np": np, "logger": logging.getLogger(base)}
    helpers, definition_hashes = extract_helpers(
        (root / PREFIX / "plotting.py").read_text(),
        str(root / PREFIX / "plotting.py"),
        namespace,
        PLOTTING_SHA,
    )
    config = config_module.StarMapConfig()
    imported = time.perf_counter()
    stars = loaders.load_star_data()
    constellations = loaders.load_constellation_data()
    validate_constellations(constellations)
    records = source_records(stars.to_dict("records"))
    loaded = time.perf_counter()
    sink = CallSink()
    sink.category = "grid"
    helpers["plot_grid"](sink, config)
    capture_star_calls(helpers, sink, stars, config, records)
    for category, helper in (
        ("boundaries", "plot_constellation_boundaries"),
        ("constellation_lines", "plot_constellation_lines"),
        ("constellation_names", "plot_constellation_names"),
    ):
        sink.category = category
        helpers[helper](sink, constellations, config)
    counts = (len(records), len(sink.lines), len(sink.annotations))
    if (
        counts != (5071, 2466, 114)
        or sum(r["hip"] is None for r in records) != 30
        or "hyg:0" not in {r["object_id"] for r in records}
    ):
        raise ValueError(f"fixed source count/identity discrepancy: {counts}")
    finished = time.perf_counter()
    forbidden = sorted(
        n for n in sys.modules if n.split(".")[0] in ("matplotlib", "cartopy")
    )
    if forbidden:
        raise RuntimeError(f"forbidden imports: {forbidden}")
    executed = {
        str(Path(m.__file__).resolve().relative_to(root)): None
        for n, m in list(sys.modules.items())
        if n.startswith("skytools.") and getattr(m, "__file__", None)
    }
    if not set(executed).issubset(before):
        raise RuntimeError(
            f"unfingerprinted executed source: {set(executed) - set(before)}"
        )
    after = fingerprint_files(root, {**SOURCE_FILES, **INPUT_HASHES})
    if before != after:
        raise RuntimeError("source/input changed during capture")
    snapshot = {
        "schema": 1,
        "source_fingerprints": {
            "before": before,
            "after": after,
            "definitions": definition_hashes,
        },
        "inputs": {
            "root": str(root),
            "when": when,
            "magnitude_limit": 6.0,
            "config": _safe(vars_by_section(config)),
            "files": {n: before[n] for n in INPUT_HASHES},
        },
        "stars": records,
        "scatter": sink.scatter_calls,
        "lines": sink.lines,
        "annotations": sink.annotations,
        "workflow": {
            "helper_sequence": [
                "grid",
                "stars",
                "boundaries",
                "constellation_lines",
                "constellation_names",
                "title",
            ],
            "operations": sink.operations,
            "title": f"Star Map ({datetime.fromisoformat(when).strftime('%Y-%m-%d %H:%M UTC')})",
            "native_zorder_context": {
                "stars": 1,
                "axes": 1.5,
                "lines": 2,
                "spines": 2.5,
                "text": 3,
            },
            "zorder_status": "reference context only; no rendering in source capture",
        },
        "timings": {
            "imports_preflight_seconds": imported - started,
            "actual_loader_seconds": loaded - imported,
            "source_calls_seconds": finished - loaded,
        },
        "import_audit": {
            "forbidden_modules": forbidden,
            "executed_source_modules": executed,
            "package_initializers_bypassed": list(PACKAGES),
            "interpreter": sys.executable,
            "python": sys.version,
            "versions": {
                n: importlib.metadata.version(n)
                for n in (
                    "numpy",
                    "pandas",
                    "skyfield",
                    "requests",
                    "urllib3",
                    "markupsafe",
                )
            },
            "urllib3_ipv6_probe_fallback": importlib.import_module(
                "urllib3.util.connection"
            ).HAS_IPV6
            is False,
        },
    }
    json.dumps(snapshot, allow_nan=False)
    return snapshot


def vars_by_section(config):
    return {name: vars(section) for name, section in vars(config).items()}


def validate_output(root, output, *, worker=False, when=WHEN):
    """Validate writable authority before either CLI entry can write/grant it."""
    root, output = Path(root).resolve(), Path(output).resolve()
    script = Path(__file__).resolve()
    for protected in (root, script.parents[1]):
        if output.is_relative_to(protected) or protected.is_relative_to(output):
            raise ValueError("output must not overlap source or product repositories")
    if worker:
        expected_names = {"cache", "command.json", "stdout.log", "stderr.log"}
        if not output.is_dir() or {p.name for p in output.iterdir()} != expected_names:
            raise FileExistsError("worker requires fresh parent-prepared output")
        if any((output / name).is_symlink() for name in expected_names):
            raise FileExistsError("worker requires fresh non-symlink output entries")
        cache = output / "cache"
        if (
            not cache.is_dir()
            or any(cache.iterdir())
            or not all((output / name).is_file() for name in expected_names - {"cache"})
            or any(
                (output / name).stat().st_size for name in ("stdout.log", "stderr.log")
            )
        ):
            raise FileExistsError("worker requires fresh output files and empty cache")
        try:
            metadata = json.loads((output / "command.json").read_text())
        except (OSError, ValueError) as exc:
            raise ValueError("worker requires fresh parent command metadata") from exc
        command = metadata.get("command") if isinstance(metadata, dict) else None
        expected = [
            str(script),
            "--worker",
            "--skytools-root",
            str(root),
            "--when",
            when,
            "--output",
            str(output),
        ]
        if (
            not isinstance(command, list)
            or len(command) != len(expected) + 1
            or not isinstance(command[0], str)
            or command[1:] != expected
            or Path(command[0]).resolve() != Path(sys.executable).resolve()
        ):
            raise ValueError("worker requires fresh matching parent command metadata")
    return root, output


def _write_json(path, value):
    # Exclusive creation also preserves evidence if a stale file appears after
    # the entry check. This is output hygiene, not a hostile-code sandbox.
    with path.open("x") as stream:
        json.dump(value, stream, allow_nan=False, indent=2)


def run_capture(root, when, output, interpreter=sys.executable):
    root, output = validate_output(root, output)
    output.mkdir(parents=False, exist_ok=False)
    cache = output / "cache"
    cache.mkdir()
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": "src",
        "XDG_CACHE_HOME": str(cache),
        "TMPDIR": str(cache),
        "MPLCONFIGDIR": str(cache),
    }
    command = [
        str(interpreter),
        str(Path(__file__).resolve()),
        "--worker",
        "--skytools-root",
        str(root),
        "--when",
        when,
        "--output",
        str(output),
    ]
    _write_json(
        output / "command.json",
        {
            "command": command,
            "timeout_seconds": 120,
            "environment_overrides": {
                k: env[k]
                for k in (
                    "PYTHONDONTWRITEBYTECODE",
                    "PYTHONPATH",
                    "XDG_CACHE_HOME",
                    "TMPDIR",
                    "MPLCONFIGDIR",
                )
            },
        },
    )
    with (
        (output / "stdout.log").open("x") as stdout,
        (output / "stderr.log").open("x") as stderr,
    ):
        result = subprocess.run(
            command, env=env, stdout=stdout, stderr=stderr, timeout=120, check=False
        )
    if result.returncode:
        raise RuntimeError(
            f"source worker failed ({result.returncode}); see {output / 'stderr.log'}"
        )
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skytools-root", required=True, type=Path)
    parser.add_argument("--when", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.worker:
        print(run_capture(args.skytools_root, args.when, args.output))
        return
    if os.environ.get("PYTHONDONTWRITEBYTECODE") != "1":
        raise RuntimeError("child must disable bytecode writes")
    args.skytools_root, args.output = validate_output(
        args.skytools_root, args.output, worker=True, when=args.when
    )
    global _CHILD
    _CHILD = True
    guard = ExecutionGuard(args.output, args.skytools_root)
    sys.addaudithook(guard)
    before = None
    try:
        before = fingerprint_files(args.skytools_root, {**SOURCE_FILES, **INPUT_HASHES})
        snapshot = capture_full_map_calls(args.skytools_root, args.when)
        snapshot["guard"] = {
            "prohibited_attempts": guard.attempts,
            "existing_directory_calls": guard.existing_directory_calls,
            "limitations": "execution safeguards, not a hostile-code sandbox",
        }
        if guard.unexplained_attempts() or (
            guard.attempts
            and not snapshot["import_audit"]["urllib3_ipv6_probe_fallback"]
        ):
            raise RuntimeError(
                "forbidden action attempted even if source swallowed refusal"
            )
        _write_json(args.output / "snapshot.json", snapshot)
    finally:
        _write_json(
            args.output / "guard.json",
            {
                "prohibited_attempts": guard.attempts,
                "existing_directory_calls": guard.existing_directory_calls,
            },
        )
        integrity = {"status": "PREFLIGHT_FAILED", "before": before, "after": None}
        if before is not None:
            after = fingerprint_files(args.skytools_root, dict.fromkeys(before))
            integrity.update(
                status="UNCHANGED" if before == after else "CHANGED", after=after
            )
        _write_json(args.output / "integrity.json", integrity)
        if integrity["status"] == "CHANGED":
            raise RuntimeError("source/input changed during worker")


if __name__ == "__main__":
    main()
