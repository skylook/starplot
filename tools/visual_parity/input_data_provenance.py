"""Observed reader-input provenance — H2 contract implementation.

Acceptance wording is frozen in
``docs/handoffs/2026-10-24/H2-provenance-contract.md``: observed data-reader
inputs plus stable file bytes within reviewed reader routes.  This is not a
physical OS I/O trace; routes never claimed are machine-readable in
``uncovered[]``.

``record_input_data`` is entered once inside a disposable child process before
any observed package is imported.  ``compare_input_records`` runs parent-side
on the two manifests and never hooks anything.
"""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import importlib
import importlib.util
import inspect
import io
import json
import os
import pkgutil
import sys
import threading
from pathlib import Path

SCHEMA = "input-provenance-v1"

WITNESS_PREFIXES = (
    "starplot",
    "skyfield",
    "jplephem",
    "fontTools",
    "ibis",
    "duckdb",
    "pandas",
    "pyarrow",
)

CALLER_PREFIXES = ("starplot", "tools.visual_parity")

CANDIDATE_EXTRA_PREFIXES = (
    "/src/starplot/interactive/",
    "/src/starplot/styles/fonts-library/",
)
SOURCE_EXTRA_PREFIXES: tuple[str, ...] = ()

UNCOVERED_ROUTES = (
    {
        "route": "pyproj Transformer.from_crs PROJ bundled proj.db native SQLite read",
        "reason": "PROJ reads happen inside the native library; no Python-level read hook",
    },
    {
        "route": "DuckDBPyConnection.execute/sql",
        "reason": "legitimate starplot queries share the route; raw SQL can embed read_parquet literals",
    },
    {
        "route": "DuckDBPyConnection.read_parquet/read_csv/read_json/from_parquet/table_function",
        "reason": "C-extension type methods cannot be patched",
    },
    {
        "route": "ibis Backend.execute/sql/table/raw_sql and Table.sql",
        "reason": "raw-SQL routes are legitimately used by starplot; input reads inside them cannot be distinguished",
    },
    {
        "route": "duckdb module-level execute/sql/query statement execution",
        "reason": "statement execution is not itself a file-read route",
    },
    {
        "route": "cairosvg/cairo/fontconfig native system-font reads (PNG export path)",
        "reason": "native rasterization reads happen below Python",
    },
    {
        "route": "os.open/os.fdopen",
        "reason": "not an observed route",
    },
    {
        "route": "certifi CA bundle reads on real HTTPS downloads",
        "reason": "read inside ssl/certifi internals",
    },
    {
        "route": "numpy.load file-path reads",
        "reason": "not an observed route",
    },
    {
        "route": "third-party Path.read_*/mmap readers",
        "reason": "caller frames outside starplot.*/tools.visual_parity.* are not recorded by the open filter",
    },
    {
        "route": "third-party pkgutil.get_data/importlib.resources for non-skyfield packages",
        "reason": "observer records only skyfield package payloads",
    },
    {
        "route": "example-script own open() and Image.open on file-like streams",
        "reason": "Pillow path reads outside the output directory are observed, arbitrary streams and direct __main__ reads are not",
    },
    {
        "route": "module-source .py reads via io.open_code/SourceFileLoader (imports and runpy script loads)",
        "reason": "import machinery reads bypass the open filter; the observed script itself is bound via script.sha256",
    },
)

GLOB_METACHARS = frozenset("*?[]{}")

_IBIS_SENTINELS = (
    "read_csv",
    "read_json",
    "read_delta",
    "read_geo",
    "read_postgres",
    "read_mysql",
    "read_sqlite",
)
_DUCKDB_MODULE_SENTINELS = (
    "read_parquet",
    "read_csv",
    "read_json",
    "from_parquet",
    "from_csv_auto",
)


class _Observer:
    """Child-local optional reader-input observer (contract §3-§4)."""

    def __init__(self, output, *, role, script, seed):
        self.output = Path(output).resolve()
        self.role = role
        self.script_arg = script
        self.seed = seed
        self._real_open = builtins.open
        self._local = threading.local()
        self._active = False
        self._completed = False
        self._restores = []
        self._files = {}
        self._package_resources = {}
        self._glob_rows = []
        self._events = []
        self._downloads = []
        self._unsupported = []
        self._reasons = []
        self._cwd = Path.cwd().resolve()
        self._startup_clean = True
        self._preimported = []
        self._observers = []
        self._glob_con = None
        self._sentinels = {}

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self):
        self._preimported = sorted(
            name
            for name in sys.modules
            if name.split(".")[0] in WITNESS_PREFIXES
        )
        self._startup_clean = not self._preimported
        if not self._startup_clean:
            self._reasons.append(
                "startup witness failed: observed packages already imported"
            )
        # Active before install: the observer's own imports (e.g. starplot
        # submodules for download slots) trigger real recorded reads like the
        # style-extension YAML loads at starplot.styles.extensions import.
        self._active = True
        try:
            self._install()
        except Exception as exc:  # noqa: BLE001
            self._reasons.append(f"observer install failed: {exc!r}")
            self._startup_clean = False
        return self

    def __exit__(self, exc_type, exc, tb):
        self._active = False
        self._completed = exc_type is None
        if exc_type is not None:
            self._reasons.append(f"child exception: {exc_type.__name__}: {exc}")
        try:
            try:
                self._after_pass()
            except Exception as after_exc:  # noqa: BLE001
                self._reasons.append(f"after-pass failed: {after_exc!r}")
            try:
                payload = json.dumps(self._manifest(self._status()), indent=1)
            except Exception as manifest_exc:  # noqa: BLE001
                # Never mask the child's real exception or forfeit the sidecar;
                # a minimal blocked manifest still fails admission downstream.
                self._reasons.append(f"manifest build failed: {manifest_exc!r}")
                payload = json.dumps(self._fallback_manifest(), indent=1)
        finally:
            self._restore()
        try:
            self.output.write_text(payload)
        except OSError:
            pass
        return False

    def _status(self):
        if not self._completed:
            return "incomplete"
        if not self._startup_clean:
            return "blocked"
        if self._unsupported:
            return "blocked"
        unstable = (
            any(not f["stable"] for f in self._files.values())
            or any(not g["stable"] for g in self._glob_rows)
            or any(not r["stable"] for r in self._package_resources.values())
        )
        return "blocked" if unstable else "complete"

    def _restore(self):
        while self._restores:
            owner, name, saved = self._restores.pop()
            setattr(owner, name, saved)

    # -- hook installation -------------------------------------------------

    def _patch(self, owner, name, replacement):
        try:
            saved = inspect.getattr_static(owner, name)
        except AttributeError:
            return False
        setattr(owner, name, replacement)
        self._restores.append((owner, name, saved))
        label = getattr(owner, "__name__", type(owner).__name__)
        self._observers.append(f"{label}.{name}")
        return True

    def _install(self):
        # pkgutil.get_data and the open filter must precede every observed
        # package import (skyfield binds get_data by from-import).
        self._patch(pkgutil, "get_data", self._get_data_wrapper())
        open_wrapper = self._open_wrapper()
        self._patch(builtins, "open", open_wrapper)
        self._patch(io, "open", open_wrapper)
        self._install_jplephem()
        self._install_fonttools()
        self._install_duckdb()
        self._install_ibis()
        self._install_pandas()
        self._install_pyarrow()
        self._install_skyfield()
        self._install_starplot_downloads()

    def _install_jplephem(self):
        try:
            spk = importlib.import_module("jplephem.spk")
        except ImportError:
            return
        saved = inspect.getattr_static(spk.SPK, "open")

        def spk_open(cls, path, *args, **kwargs):
            bound = saved.__get__(cls, cls) if hasattr(saved, "__get__") else saved
            if not self._active:
                return bound(path, *args, **kwargs)
            event = self._event(
                "jplephem.spk.SPK.open",
                spelling=_text(path),
                args=repr(args)[:200],
            )
            try:
                resolved = Path(os.fspath(path)).resolve()
            except (OSError, RuntimeError, TypeError):
                resolved = None
                self._unsupported.append(
                    {
                        "api": "jplephem.spk.SPK.open",
                        "reason": "input path cannot be resolved for byte binding",
                    }
                )
            if resolved is not None:
                event["normalized"] = str(resolved)
                self._record_file(resolved, path)
            try:
                return bound(path, *args, **kwargs)
            except Exception as exc:
                event["result"] = "error"
                event["error_type"] = type(exc).__name__
                raise

        self._patch(spk.SPK, "open", classmethod(spk_open))

    def _install_fonttools(self):
        try:
            ttlib = importlib.import_module("fontTools.ttLib")
        except ImportError:
            return
        real_init = ttlib.TTFont.__init__

        def ttfont_init(instance, file=None, *args, **kwargs):
            if not self._active:
                real_init(instance, file, *args, **kwargs)
                return None
            if isinstance(file, (str, os.PathLike)):
                event = self._event(
                    "fontTools.ttLib.TTFont",
                    spelling=_text(file),
                    args=repr(args)[:200],
                )
                try:
                    resolved = Path(file).resolve()
                except (OSError, RuntimeError):
                    resolved = None
                    self._unsupported.append(
                        {
                            "api": "fontTools.ttLib.TTFont",
                            "reason": "input path cannot be resolved for byte binding",
                        }
                    )
                if resolved is not None:
                    event["normalized"] = str(resolved)
                    self._record_file(resolved, file)
                try:
                    real_init(instance, file, *args, **kwargs)
                except Exception as exc:
                    event["result"] = "error"
                    event["error_type"] = type(exc).__name__
                    raise
                return None
            if file is not None:
                self._unsupported.append(
                    {
                        "api": "fontTools.ttLib.TTFont",
                        "reason": "file-like stream input cannot be byte-bound",
                    }
                )
                self._event(
                    "fontTools.ttLib.TTFont",
                    spelling=repr(file)[:200],
                    result="unsupported",
                )
            return real_init(instance, file, *args, **kwargs)

        self._patch(ttlib.TTFont, "__init__", ttfont_init)

    def _install_duckdb(self):
        try:
            duckdb = importlib.import_module("duckdb")
        except ImportError:
            return
        for name in _DUCKDB_MODULE_SENTINELS:
            sentinel = self._sentinel(f"duckdb.{name}")
            if sentinel is not None:
                self._patch(duckdb, name, sentinel)

    def _install_ibis(self):
        try:
            backend = importlib.import_module("ibis.backends.duckdb")
        except ImportError:
            return
        cls = backend.Backend
        real = cls.read_parquet
        observer = self

        def read_parquet(self_backend, path, *args, **kwargs):
            if not observer._active:
                return real(self_backend, path, *args, **kwargs)
            event = observer._event(
                "ibis.backends.duckdb.Backend.read_parquet",
                spelling=repr(path)[:400],
                args=repr(args)[:300],
                options=repr(kwargs)[:400],
            )
            try:
                forwarded = observer._observe_parquet_spelling(path)
            except Exception as exc:
                event["result"] = "error"
                event["error_type"] = type(exc).__name__
                raise
            try:
                return real(self_backend, forwarded, *args, **kwargs)
            except Exception as exc:
                event["result"] = "error"
                event["error_type"] = type(exc).__name__
                raise

        self._patch(cls, "read_parquet", read_parquet)
        for name in _IBIS_SENTINELS:
            sentinel = self._sentinel(f"ibis.backends.duckdb.Backend.{name}")
            if sentinel is not None:
                self._patch(cls, name, sentinel)

    def _install_pandas(self):
        try:
            pandas = importlib.import_module("pandas")
        except ImportError:
            return
        sentinel = self._sentinel("pandas.read_parquet")
        if sentinel is not None:
            self._patch(pandas, "read_parquet", sentinel)

    def _install_pyarrow(self):
        try:
            parquet = importlib.import_module("pyarrow.parquet")
        except ImportError:
            return
        for name in ("read_table", "ParquetFile"):
            sentinel = self._sentinel(f"pyarrow.parquet.{name}")
            if sentinel is not None:
                self._patch(parquet, name, sentinel)

    def _install_skyfield(self):
        try:
            iokit = importlib.import_module("skyfield.iokit")
        except ImportError:
            return
        loader = iokit.Loader
        real_assure = loader._assure
        real_open = loader.open

        def assure(loader_self, url, filename, reload, backup):
            if not self._active:
                return real_assure(loader_self, url, filename, reload, backup)
            event = self._event(
                "skyfield.iokit.Loader._assure",
                spelling=f"{url!r} -> {filename!r}",
                args=repr((url, filename, reload, backup))[:300],
            )
            try:
                path = real_assure(loader_self, url, filename, reload, backup)
            except Exception as exc:
                event["result"] = "error"
                event["error_type"] = type(exc).__name__
                raise
            try:
                resolved = Path(path).resolve()
            except (OSError, RuntimeError, TypeError):
                resolved = None
                self._unsupported.append(
                    {
                        "api": "skyfield.iokit.Loader._assure",
                        "reason": "materialized path cannot be resolved for byte binding",
                    }
                )
            if resolved is not None:
                event["normalized"] = str(resolved)
                self._record_file(resolved, path)
            return path

        def open_(loader_self, url, mode="rb", reload=False, filename=None, backup=False):
            if not self._active:
                return real_open(
                    loader_self, url, mode, reload=reload, filename=filename, backup=backup
                )
            remote = "://" in str(url)
            event = self._event(
                "skyfield.iokit.Loader.open",
                spelling=_text(url),
                args=repr((mode,))[:200],
                options=repr({"reload": reload, "filename": filename, "backup": backup}),
            )
            if not remote:
                try:
                    resolved = Path(
                        os.path.join(loader_self.directory, url)
                    ).resolve()
                except (OSError, RuntimeError, TypeError):
                    resolved = None
                    self._unsupported.append(
                        {
                            "api": "skyfield.iokit.Loader.open",
                            "reason": "local path cannot be resolved for byte binding",
                        }
                    )
                if resolved is not None:
                    event["normalized"] = str(resolved)
                    self._record_file(resolved, url)
            prior = len(self._events)
            try:
                result = real_open(
                    loader_self, url, mode, reload=reload, filename=filename, backup=backup
                )
            except Exception as exc:
                event["result"] = "error"
                event["error_type"] = type(exc).__name__
                raise
            if remote and not any(
                later["api"] == "skyfield.iokit.Loader._assure"
                and later.get("normalized")
                and later.get("result") == "ok"
                for later in self._events[prior:]
            ):
                self._unsupported.append(
                    {
                        "api": "skyfield.iokit.Loader.open",
                        "reason": "remote open did not bind a local file",
                    }
                )
            return result

        self._patch(loader, "_assure", assure)
        self._patch(loader, "open", open_)
        self._patch(iokit, "download", self._download_wrapper("skyfield.iokit.download", iokit.download))

    def _install_starplot_downloads(self):
        for name in (
            "starplot.data.utils",
            "starplot.data.catalogs",
            "starplot.svg.fonts",
        ):
            try:
                module = importlib.import_module(name)
            except ImportError:
                continue
            real = getattr(module, "download", None)
            if callable(real):
                self._patch(
                    module,
                    "download",
                    self._download_wrapper(f"{name}.download", real),
                )

    # -- generic wrappers ----------------------------------------------------

    def _sentinel(self, api):
        def wrapped(*args, **kwargs):
            if not self._active:
                return self._sentinels[api](*args, **kwargs)
            self._unsupported.append(
                {"api": api, "reason": "unreviewed reader route"}
            )
            self._event(
                api,
                spelling=repr(args)[:300],
                args=repr(args)[:300],
                options=repr(kwargs)[:200],
                result="unsupported",
            )
            return self._sentinels[api](*args, **kwargs)

        owner_name, _, attr = api.rpartition(".")
        try:
            owner = importlib.import_module(owner_name)
        except ImportError:
            owner = None
        real = getattr(owner, attr, None) if owner is not None else None
        if real is None and "." in owner_name:
            # class sentinel like ibis.backends.duckdb.Backend.read_csv
            module_name, _, cls_name = owner_name.rpartition(".")
            try:
                cls = getattr(importlib.import_module(module_name), cls_name)
                real = getattr(cls, attr, None)
            except (ImportError, AttributeError):
                real = None
        if real is None:
            return None
        self._sentinels[api] = real
        return wrapped

    def _download_wrapper(self, api, real):
        def wrapped(url, *args, **kwargs):
            if not self._active:
                return real(url, *args, **kwargs)
            target = None
            if len(args) >= 1:
                target = args[0]
            for key in ("download_path", "path", "filename", "target"):
                if key in kwargs:
                    target = kwargs[key]
            self._downloads.append(
                {"api": api, "url": str(url), "target": None if target is None else str(target)}
            )
            event = self._event(
                api,
                spelling=str(url)[:400],
                args=repr(args)[:200],
                options=repr(kwargs)[:200],
            )
            try:
                return real(url, *args, **kwargs)
            except Exception as exc:
                event["result"] = "error"
                event["error_type"] = type(exc).__name__
                raise

        return wrapped

    def _get_data_wrapper(self):
        real = pkgutil.get_data

        def wrapped(package, resource):
            if not self._active:
                return real(package, resource)
            observed = package in ("skyfield", "skyfield.data")
            event = (
                self._event(
                    "pkgutil.get_data",
                    spelling=f"{package}:{resource}",
                    args=repr((package, resource))[:300],
                )
                if observed
                else None
            )
            try:
                data = real(package, resource)
            except Exception as exc:
                if event is not None:
                    event["result"] = "error"
                    event["error_type"] = type(exc).__name__
                raise
            if observed:
                resolved = self._resolve_resource(package, resource)
                key = (package, resource)
                entry = self._package_resources.get(key)
                if entry is None:
                    file_sha = (
                        self._sha256(resolved) if resolved is not None else None
                    )
                    entry = {
                        "package": package,
                        "resource": resource,
                        "resolved_path": None if resolved is None else str(resolved),
                        "payload_sha256": hashlib.sha256(data).hexdigest()
                        if data is not None
                        else None,
                        "sha256_before": file_sha,
                        "sha256_after": None,
                        "stable": None,
                        "_resolved": resolved,
                    }
                    self._package_resources[key] = entry
                event["normalized"] = entry["resolved_path"]
            return data

        return wrapped

    def _resolve_resource(self, package, resource):
        try:
            spec = importlib.util.find_spec(package)
        except (ImportError, AttributeError, ValueError):
            return None
        origin = getattr(spec, "origin", None)
        if not origin or origin == "namespace":
            return None
        candidate = Path(origin).parent / resource
        try:
            return candidate.resolve() if candidate.is_file() else None
        except (OSError, RuntimeError):
            return None

    # -- filtered open -------------------------------------------------------

    def _open_wrapper(self):
        real = self._real_open

        def wrapped(file, mode="r", *args, **kwargs):
            event = self._observe_open(file, mode, args)
            try:
                return real(file, mode, *args, **kwargs)
            except Exception as exc:
                if event is not None:
                    event["result"] = "error"
                    event["error_type"] = type(exc).__name__
                raise

        return wrapped

    @staticmethod
    def _is_read_mode(mode):
        if not isinstance(mode, str):
            return False
        return mode.replace("t", "").replace("b", "") == "r"

    def _observe_open(self, file, mode, args=()):
        if not self._active or not self._is_read_mode(mode):
            return
        if getattr(self._local, "busy", False):
            return None
        try:
            if not isinstance(file, (str, bytes, os.PathLike)):
                return None
            resolved = Path(os.fsdecode(file)).resolve()
        except (OSError, ValueError, RuntimeError, TypeError):
            return None
        try:
            if resolved.is_relative_to(self._cwd):
                return None
        except OSError:
            return None
        caller = self._caller_module()
        if resolved.suffix.lower() not in (".yml", ".yaml") and not (
            caller in ("starplot", "PIL.Image")
            or any(caller.startswith(p + ".") for p in CALLER_PREFIXES)
        ):
            return None
        resolved_str = str(resolved)
        event = self._event(
            "open",
            spelling=_text(file),
            normalized=resolved_str,
            args=repr(args)[:200],
            options=repr({"mode": mode}),
            caller=caller,
        )
        self._record_file(resolved, file)
        return event

    def _caller_module(self):
        frame = inspect.currentframe()
        try:
            while frame is not None:
                name = frame.f_globals.get("__name__", "")
                if name != __name__ and name.split(".")[0] not in sys.stdlib_module_names:
                    return name
                frame = frame.f_back
            return ""
        finally:
            del frame

    # -- parquet spelling observation ----------------------------------------

    def _observe_parquet_spelling(self, path):
        # Observation iterates the spelling once; a one-shot iterator forwards
        # the materialized list, re-iterable containers forward unchanged.
        if isinstance(path, (str, bytes, os.PathLike)):
            items = [path]
            forwarded = path
        else:
            try:
                iterator = iter(path)
            except TypeError:
                items = [path]
                forwarded = path
            else:
                items = list(path)
                # One-shot iterators must forward the materialized list;
                # re-iterable containers forward the original unchanged.
                forwarded = items if iterator is path else path
        for item in items:
            try:
                spelled = os.fsdecode(os.fspath(item))
            except TypeError:
                spelled = repr(item)
            if "://" in spelled:
                self._unsupported.append(
                    {
                        "api": "ibis.backends.duckdb.Backend.read_parquet",
                        "reason": f"remote input not materialized locally: {spelled[:120]}",
                    }
                )
                continue
            spelled_path = Path(spelled)
            if spelled_path.is_dir():
                self._unsupported.append(
                    {
                        "api": "ibis.backends.duckdb.Backend.read_parquet",
                        "reason": "directory spelled input is not a file set",
                    }
                )
                continue
            expanded = self._duckdb_glob(spelled)
            has_meta = any(c in GLOB_METACHARS for c in spelled)
            if has_meta and not expanded and spelled_path.exists():
                self._unsupported.append(
                    {
                        "api": "ibis.backends.duckdb.Backend.read_parquet",
                        "reason": "glob metachar path did not round-trip through duckdb glob",
                    }
                )
            self._glob_rows.append(
                {
                    "pattern": spelled,
                    "normalized": os.path.normpath(spelled),
                    "files_before": expanded,
                    "files_after": None,
                    "stable": None,
                }
            )
            for name in expanded:
                try:
                    self._record_file(Path(name).resolve(), spelled)
                except (OSError, RuntimeError):
                    self._unsupported.append(
                        {
                            "api": "ibis.backends.duckdb.Backend.read_parquet",
                            "reason": f"expanded file cannot be resolved: {name[:120]}",
                        }
                    )
        return forwarded

    def _duckdb_glob(self, pattern):
        if self._glob_con is None:
            import duckdb

            self._glob_con = duckdb.connect(":memory:")
        try:
            rows = self._glob_con.execute(
                "select file from glob(?) order by file", [pattern]
            ).fetchall()
        except Exception:  # noqa: BLE001
            return []
        return [str(row[0]) for row in rows]

    # -- records --------------------------------------------------------------

    def _event(
        self,
        api,
        spelling="",
        normalized=None,
        args="()",
        options="",
        caller=None,
        result="ok",
    ):
        event = {
            "seq": len(self._events),
            "api": api,
            "args": args,
            "spelling": spelling,
            "normalized": normalized,
            "options": options,
            "result": result,
            "caller": caller,
        }
        self._events.append(event)
        return event

    def _record_file(self, resolved, spelled):
        key = str(resolved)
        entry = self._files.get(key)
        if entry is None:
            stat = self._stat(resolved)
            digest = self._sha256(resolved) if stat is not None else None
            entry = {
                "spelled": [],
                "resolved": key,
                "size": stat["size"] if stat else None,
                "sha256_before": digest,
                "sha256_after": None,
                "stat_before": stat,
                "stat_after": None,
                "stable": None,
            }
            self._files[key] = entry
        spelled = _text(spelled)
        if spelled not in entry["spelled"]:
            entry["spelled"].append(spelled)
        return entry

    def _stat(self, path):
        try:
            info = Path(path).stat()
        except OSError:
            return None
        return {"ino": info.st_ino, "mtime_ns": info.st_mtime_ns, "size": info.st_size}

    def _sha256(self, path):
        try:
            digest = hashlib.sha256()
            self._local.busy = True
            try:
                with self._real_open(path, "rb") as stream:
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        digest.update(chunk)
            finally:
                self._local.busy = False
            return digest.hexdigest()
        except OSError:
            return None

    # -- after pass ------------------------------------------------------------

    def _after_pass(self):
        for entry in self._files.values():
            stat = self._stat(entry["resolved"])
            digest = self._sha256(entry["resolved"]) if stat is not None else None
            entry["stat_after"] = stat
            entry["sha256_after"] = digest
            entry["stable"] = (
                entry["stat_before"] == stat
                and entry["sha256_before"] == digest
            )
        for row in self._glob_rows:
            row["files_after"] = self._duckdb_glob(row["pattern"])
            row["stable"] = row["files_before"] == row["files_after"]
        for entry in self._package_resources.values():
            resolved = entry.pop("_resolved", None)
            digest = self._sha256(resolved) if resolved is not None else None
            entry["sha256_after"] = digest
            entry["stable"] = entry["sha256_before"] == digest
        if self._glob_con is not None:
            with contextlib.suppress(Exception):
                self._glob_con.close()

    def _ambient_context(self):
        context = []
        try:
            import pyproj
            import pyproj.datadir

            data_dir = Path(pyproj.datadir.get_data_dir())
            proj_db = data_dir / "proj.db"
            entry = {
                "kind": "pyproj",
                "version": getattr(pyproj, "__version__", None),
                "data_dir": str(data_dir),
                "proj_db": None,
            }
            if proj_db.is_file():
                entry["proj_db"] = {
                    "path": str(proj_db),
                    "size": proj_db.stat().st_size,
                    "sha256": self._sha256(proj_db),
                }
            context.append(entry)
        except ImportError:
            pass
        try:
            import duckdb

            # starplot loads spatial from settings.data_path/duckdb-extensions
            # (data/db.py connect()); data_path falls back to the process cwd
            # when STARPLOT_DATA_PATH is unset. Default extension root bound too.
            roots = [
                Path.home() / ".duckdb" / "extensions",
                self._cwd / "duckdb-extensions",
            ]
            data_path = os.environ.get("STARPLOT_DATA_PATH")
            if data_path:
                roots.append(Path(data_path) / "duckdb-extensions")
            artifacts = []
            for extension_root in roots:
                if not extension_root.is_dir():
                    continue
                for path in sorted(extension_root.rglob("*spatial*")):
                    if path.is_file():
                        artifacts.append(
                            {
                                "path": str(path),
                                "size": path.stat().st_size,
                                "sha256": self._sha256(path),
                            }
                        )
            context.append(
                {
                    "kind": "duckdb_spatial_extension",
                    "version": getattr(duckdb, "__version__", None),
                    "searched": [str(root) for root in roots],
                    "artifacts": artifacts,
                }
            )
        except ImportError:
            pass
        return context

    # -- manifest ---------------------------------------------------------------

    def _package_versions(self):
        versions = {}
        for prefix in WITNESS_PREFIXES:
            module = sys.modules.get(prefix)
            if module is None:
                continue
            versions[prefix] = {
                "version": getattr(module, "__version__", None),
                "path": getattr(module, "__file__", None),
            }
        return versions

    def _manifest(self, status):
        script_path = Path(self.script_arg)
        return {
            "schema": SCHEMA,
            "role": self.role,
            "script": {
                "path": str(script_path.resolve()),
                "sha256": self._sha256(script_path),
            },
            "seed": self.seed,
            "cwd": str(self._cwd),
            "settings_context": {
                k: v for k, v in os.environ.items() if k.startswith("STARPLOT_")
            },
            "runtime": {
                "python": sys.version.split()[0],
                "executable": sys.executable,
                "packages": self._package_versions(),
            },
            "startup_clean": {
                "checked": list(WITNESS_PREFIXES),
                "clean": self._startup_clean,
                "preimported": self._preimported,
            },
            "observers": self._observers,
            "events": self._events,
            "files": [
                {k: v for k, v in entry.items() if not k.startswith("_")}
                for entry in self._files.values()
            ],
            "package_resources": [
                {k: v for k, v in entry.items() if not k.startswith("_")}
                for entry in self._package_resources.values()
            ],
            "glob_expansions": self._glob_rows,
            "downloads": self._downloads,
            "unsupported": self._unsupported,
            "uncovered": [dict(item) for item in UNCOVERED_ROUTES],
            "ambient_context": self._ambient_context(),
            "completed": self._completed,
            "status": status,
            "reasons": self._reasons,
        }

    def _fallback_manifest(self):
        return {
            "schema": SCHEMA,
            "role": self.role,
            "script": {"path": str(self.script_arg), "sha256": None},
            "seed": self.seed,
            "cwd": str(self._cwd),
            "settings_context": {},
            "runtime": {
                "python": sys.version.split()[0],
                "executable": sys.executable,
                "packages": {},
            },
            "startup_clean": {
                "checked": list(WITNESS_PREFIXES),
                "clean": False,
                "preimported": self._preimported,
            },
            "observers": self._observers,
            "events": [],
            "files": [],
            "package_resources": [],
            "glob_expansions": [],
            "downloads": [],
            "unsupported": self._unsupported,
            "uncovered": [dict(item) for item in UNCOVERED_ROUTES],
            "ambient_context": [],
            "completed": False,
            "status": "blocked",
            "reasons": self._reasons,
        }


def _text(value):
    """JSON-safe text for a path-like value (bytes are decoded, not repr'd)."""
    try:
        return os.fsdecode(value)
    except TypeError:
        return str(value)


def record_input_data(output_path, *, role, script, seed):
    """Context manager observing reader inputs inside the observed child."""
    return _Observer(output_path, role=role, script=script, seed=seed)


# -- parent-side comparison ----------------------------------------------------


def _load_manifest(value):
    if isinstance(value, (str, os.PathLike)):
        return json.loads(Path(value).read_text())
    return value


def _under_prefixes(path, prefixes):
    normalized = path.replace("\\", "/")
    return any(prefix in normalized for prefix in prefixes)


def compare_input_records(source, candidate):
    """Compare two input-provenance manifests (contract §4).

    Shared resolved paths must hash-equal; single-side extras are admissible
    only under the declared role prefixes.  Never degrades to subset matching.
    """
    source = _load_manifest(source)
    candidate = _load_manifest(candidate)
    result = {
        "status": "PASS",
        "differences": [],
        "extras": {"source": [], "candidate": []},
        "uncovered": [],
        "reasons": [],
    }
    blocked = []
    for label, manifest in (("source", source), ("candidate", candidate)):
        if manifest.get("schema") != SCHEMA:
            blocked.append(f"{label}: schema mismatch")
            continue
        if manifest.get("completed") is not True:
            blocked.append(f"{label}: manifest incomplete")
        if not manifest.get("startup_clean", {}).get("clean"):
            blocked.append(f"{label}: startup witness not clean")
        if manifest.get("status") != "complete":
            blocked.append(f"{label}: status={manifest.get('status')}")
        if manifest.get("unsupported"):
            blocked.append(f"{label}: unsupported inputs present")
        unstable = [
            f["resolved"]
            for f in manifest.get("files", [])
            if not f.get("stable")
        ]
        unstable += [
            g["pattern"]
            for g in manifest.get("glob_expansions", [])
            if not g.get("stable")
        ]
        unstable += [
            f"{r['package']}:{r['resource']}"
            for r in manifest.get("package_resources", [])
            if not r.get("stable")
        ]
        if unstable:
            blocked.append(f"{label}: unstable inputs {unstable[:5]}")
    if blocked:
        result["status"] = "BLOCKED"
        result["reasons"] = blocked
        result["uncovered"] = _uncovered_union(source, candidate)
        return result

    source_files = {f["resolved"]: f for f in source.get("files", [])}
    candidate_files = {f["resolved"]: f for f in candidate.get("files", [])}
    for path in sorted(source_files.keys() & candidate_files.keys()):
        if source_files[path].get("sha256_before") != candidate_files[path].get(
            "sha256_before"
        ):
            result["differences"].append(f"hash mismatch: {path}")
    source_extra = sorted(source_files.keys() - candidate_files.keys())
    candidate_extra = sorted(candidate_files.keys() - source_files.keys())
    result["extras"]["source"] = source_extra
    result["extras"]["candidate"] = candidate_extra
    for path in source_extra:
        if not _under_prefixes(path, SOURCE_EXTRA_PREFIXES):
            result["differences"].append(f"undeclared source-only input: {path}")
    for path in candidate_extra:
        if not _under_prefixes(path, CANDIDATE_EXTRA_PREFIXES):
            result["differences"].append(
                f"undeclared candidate-only input: {path}"
            )

    source_res = {
        (r["package"], r["resource"]): r
        for r in source.get("package_resources", [])
    }
    candidate_res = {
        (r["package"], r["resource"]): r
        for r in candidate.get("package_resources", [])
    }
    for key in sorted(source_res.keys() | candidate_res.keys()):
        if key not in source_res:
            result["differences"].append(f"candidate-only resource: {key[0]}:{key[1]}")
        elif key not in candidate_res:
            result["differences"].append(f"source-only resource: {key[0]}:{key[1]}")
        elif source_res[key].get("payload_sha256") != candidate_res[key].get(
            "payload_sha256"
        ):
            result["differences"].append(
                f"resource payload mismatch: {key[0]}:{key[1]}"
            )

    source_globs = {}
    for row in source.get("glob_expansions", []):
        source_globs.setdefault(row["pattern"], set()).update(
            row.get("files_before") or []
        )
    candidate_globs = {}
    for row in candidate.get("glob_expansions", []):
        candidate_globs.setdefault(row["pattern"], set()).update(
            row.get("files_before") or []
        )
    if set(source_globs) != set(candidate_globs):
        result["differences"].append(
            "glob pattern sets differ: "
            f"source-only={sorted(set(source_globs) - set(candidate_globs))} "
            f"candidate-only={sorted(set(candidate_globs) - set(source_globs))}"
        )
    for pattern in sorted(set(source_globs) & set(candidate_globs)):
        if source_globs[pattern] != candidate_globs[pattern]:
            result["differences"].append(f"glob expansion differs: {pattern}")

    def download_key(row):
        return (row.get("api"), row.get("url"), row.get("target"))

    # Set equality per contract: duplicate call counts do not differentiate.
    if set(map(download_key, source.get("downloads", []))) != set(
        map(download_key, candidate.get("downloads", []))
    ):
        result["differences"].append("download event sets differ")

    result["uncovered"] = _uncovered_union(source, candidate)
    if result["differences"]:
        result["status"] = "FAIL"
    return result


def _uncovered_union(source, candidate):
    seen = {}
    for manifest in (source or {}, candidate or {}):
        for item in manifest.get("uncovered") or []:
            if isinstance(item, dict):
                seen[item.get("route", "")] = dict(item)
    return [seen[k] for k in sorted(seen)]
