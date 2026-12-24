"""Reproducible pre-Arrow benchmark for the interactive Scene pipeline.

The synthetic command is built before timing starts, so catalog access and
Matplotlib drawing cannot contaminate the renderer measurements. Each Python
repeat runs in a fresh bounded subprocess so its peak RSS is isolated from
other repeats and from browser measurement.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

try:
    import resource
except ImportError:
    resource = None
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterable
from contextlib import contextmanager

import numpy as np

REQUIRED_RESULT_KEYS = {
    "browser",
    "environment",
    "payload_bytes",
    "peak_rss_mb",
    "point_count",
    "scene_compile",
}
# Schema stays 3: the gate surface is unchanged and every new field
# (interaction latency, catalog repeats/browser, gate_report) is additive,
# Schema equality alone never proves comparability: legacy measurements
# without matching route/workload/lifecycle contracts remain BLOCKED.
BENCHMARK_SCHEMA_VERSION = 3
REQUIRED_ARTIFACT_KEYS = REQUIRED_RESULT_KEYS | {
    "artifact_role",
    "legacy_renderer_preparation",
    "legacy_renderer_total",
    "native_catalog",
    "native_pipeline",
    "plot_type_coverage",
    "plotly_construction",
    "provenance",
    "raw_repetitions",
    "schema_version",
}
REQUIRED_LEGACY_BASELINE_KEYS = {
    "artifact_role",
    "browser",
    "environment",
    "ordinary_chart",
    "peak_rss_mb",
    "point_count",
    "provenance",
    "scene_compile",
    "schema_version",
}
REQUIRED_ENVIRONMENT_KEYS = {
    "browser",
    "captured_at_utc",
    "cpu",
    "cpu_count",
    "host_fingerprint",
    "machine",
    "numpy",
    "os",
    "playwright",
    "plotly",
    "pyarrow",
    "python",
    "shapely",
    "starplot",
}

# These are release gates, not tuning targets.  A missing measurement fails the
# gate so a benchmark record cannot turn an unavailable dependency into a pass.
PERFORMANCE_GATES = {
    "scene_compile_ratio_max": 0.50,
    "peak_rss_ratio_max": 0.60,
    "arrow_payload_bytes_max": 30 * 1024 * 1024,
    "external_html_bytes_max": 1 * 1024 * 1024,
    # Transport overhead gate: Arrow load/validation/decoding must not add more
    # than 10% over the same-Scene direct Plotly fixture on the same host.
    "browser_complete_render_ratio_max": 1.10,
    # Product-facing absolute budget, kept separate from transport overhead.
    "browser_complete_render_p95_ms_max": 5000,
    "browser_cold_start_ms_max": 5000,
    "ordinary_chart_regression_ratio_max": 1.10,
    "viewport_warm_median_ms_max": 500,
    "viewport_warm_p95_ms_max": 1000,
    # Matched-workload product-path budget from the migration plan: the
    # shipped record->compile->export pipeline may regress at most 20% on
    # peak RSS versus the isolated external control with matching source
    # geometry/style/viewport proof, and Arrow payload on the shared rows.
    # Product-path browser render permits at most 10% over the paired
    # same-scene direct-Plotly reference.
    "native_peak_rss_ratio_max": 1.20,
    "native_arrow_payload_ratio_max": 1.20,
    "native_browser_render_ratio_max": 1.10,
    # Real-catalog gates: the shipped BIG_SKY workload must actually be the
    # dense one (~1M rows), repeated at least five times, and its browser
    # render must stay inside the same product render budget while not
    # regressing past 10% versus the paired legacy rendering of the same
    # catalog scene.
    "catalog_row_count_min": 900_000,
    "catalog_repeats_min": 5,
    "catalog_browser_render_ratio_max": 1.10,
    # Identity/readiness budgets: paint-complete is not identity-ready.  The
    # spatial index must finish inside a bounded window after load, early
    # user input during index construction must still be answered, and a
    # post-navigation pick must stay interactive.  These are regression
    # ceilings, not responsiveness goals — the catalog's ~3.7s identity-ready
    # median sits far below them.
    "native_identity_ready_p95_ms_max": 15_000,
    "native_early_input_median_ms_max": 10_000,
    "native_post_navigation_pick_p95_ms_max": 2_000,
}

_SEED = 20260716
_DEFAULT_REPEAT_TIMEOUT_SECONDS = 300.0
# The catalog sample is a single-shot ~1M-row run through the product path;
# record alone takes several minutes, so it gets its own bound rather than
# the per-repeat timeout.
_DEFAULT_CATALOG_TIMEOUT_SECONDS = 1800.0
_BROWSER_TIMEOUT_MS = 300_000
# Cold measurements must be taken from a fresh browser context.  A minimum of
# five cold samples satisfies the approved cold/warm measurement minimum.
_BROWSER_COLD_SAMPLES = 5
_ALLOWED_UNTRACKED_REVIEW_DOCS = frozenset(
    {
        "INTERACTIVE_BACKEND_FINAL_REVIEW_HANDOFF.md",
        "INTERACTIVE_BACKEND_REVIEW.md",
        "REVIEW_PROMPT.md",
        "VISUAL_REVIEW_HANDOFF.md",
        "WEAK_AGENT_VISUAL_PARITY_HANDOFF.md",
        "parity-review.md",
    }
)
_SCENE_COMPILE_SEMANTICS = "Native SceneCompiler.compile timing."
_PLOT_TYPE_COVERAGE_SEMANTICS = (
    "One small, real recording/compile_scene/export_scene_html sample for each "
    "supported interactive plot family, paired with external-Arrow browser "
    "diagnostics; this is coverage evidence, not a cross-family performance gate."
)
_PLOT_TYPE_BROWSER_SEMANTICS = (
    "One warm-up plus repeated external-Arrow HTTP renders for every supported "
    "interactive plot family; timings are diagnostic and have no cross-family gate."
)
# In-page completion signals the validator recognizes.  These are the only
# legitimate values for browser completion evidence.
_BROWSER_COMPLETION_SIGNALS = frozenset({"starplot-product-promise", "plotly-fallback"})
_SUPPORTED_INTERACTIVE_PLOT_KINDS = frozenset(
    {"map", "horizon", "zenith", "optic", "galaxy"}
)
_SOURCE_FINGERPRINT_SCOPE = [
    "benchmarks/interactive_scene_pipeline.py",
    "benchmarks/interactive_early_input.py",
    "pyproject.toml",
    "src/starplot/** (tracked files)",
]
_LEGACY_MEASUREMENT_KINDS = {
    "dense_workload": "historical-pre-arrow-release-baseline",
    "ordinary_chart": "isolated-control-backfill",
}
_COMPARABLE_ENVIRONMENT_KEYS = (
    "host_fingerprint",
    "cpu",
    "cpu_count",
    "machine",
    "os",
    "python",
    "numpy",
    "plotly",
    "pyarrow",
    "shapely",
)
_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_PLOTLY_COMPLETION_INIT_SCRIPT = r"""
(() => {
  const state = window.__starplotBenchmark = {
    calls: 0,
    complete: false,
    completedAt: null,
    completionSignal: null,
    method: null,
    navigationTimings: null,
    startedAt: null,
    starplotCalls: 0,
    starplotCompletedAt: null
  };

  const afterFinalPaint = (callback) => {
    requestAnimationFrame(() => requestAnimationFrame(callback));
  };

  const recordNavigation = () => {
    state.navigationTimings = performance.getEntriesByType("navigation").map(
      (entry) => ({
        startTime: entry.startTime,
        duration: entry.duration,
        domComplete: entry.domComplete,
        loadEventEnd: entry.loadEventEnd,
        responseEnd: entry.responseEnd,
      })
    );
  };

  const markStarplotComplete = () => {
    if (state.starplotCompletedAt !== null) return;
    state.starplotCompletedAt = performance.now();
    state.completionSignal = "starplot-product-promise";
    recordNavigation();
  };

  const markPlotlyComplete = (generation) => {
    // The Plotly fallback is only legitimate when no Starplot product render
    // promise is present.  If starplotCalls is non-zero the product owns the
    // completion and any Plotly callback must be ignored.
    if (state.starplotCalls > 0) return;
    if (state.completedAt !== null) return;
    if (generation !== state.calls) return;
    state.completedAt = performance.now();
    state.complete = true;
    state.completionSignal = "plotly-fallback";
    recordNavigation();
  };

  const wrapPlotly = (plotly) => {
    if (!plotly || plotly.__starplotBenchmarkWrapped) return;
    Object.defineProperty(plotly, "__starplotBenchmarkWrapped", {
      value: true,
      configurable: true
    });
    for (const method of ["newPlot", "react"]) {
      const original = plotly[method];
      if (typeof original !== "function") continue;
      plotly[method] = function(...args) {
        const generation = ++state.calls;
        state.complete = false;
        state.method = method;
        state.startedAt = performance.now();
        const result = original.apply(this, args);
        Promise.resolve(result).then(() => {
          afterFinalPaint(() => {
            markPlotlyComplete(generation);
          });
        }, () => {});
        // Instrumentation must not add paint frames to the product promise.
        return result;
      };
    }
  };

  let plotlyValue = window.Plotly;
  if (plotlyValue) wrapPlotly(plotlyValue);
  const descriptor = Object.getOwnPropertyDescriptor(window, "Plotly");
  if (!descriptor || descriptor.configurable) {
    Object.defineProperty(window, "Plotly", {
      configurable: true,
      enumerable: true,
      get: () => plotlyValue,
      set: (value) => {
        plotlyValue = value;
        wrapPlotly(value);
      }
    });
  }

  let renderPromiseValue = window.__starplotRenderPromise;
  const observeRenderPromise = (value) => {
    const generation = ++state.starplotCalls;
    state.starplotCompletedAt = null;
    Promise.resolve(value).then(() => {
      if (generation === state.starplotCalls) {
        // renderScene resolves only after its own final-paint contract.
        markStarplotComplete();
      }
    }, () => {});
  };
  if (renderPromiseValue) observeRenderPromise(renderPromiseValue);
  const renderDescriptor = Object.getOwnPropertyDescriptor(
    window, "__starplotRenderPromise"
  );
  if (!renderDescriptor || renderDescriptor.configurable) {
    Object.defineProperty(window, "__starplotRenderPromise", {
      configurable: true,
      enumerable: true,
      get: () => renderPromiseValue,
      set: (value) => {
        renderPromiseValue = value;
        observeRenderPromise(value);
      }
    });
  }
})();
"""


def validate_result(result: dict) -> None:
    missing = REQUIRED_RESULT_KEYS - result.keys()
    if missing:
        raise ValueError(f"Missing benchmark keys: {sorted(missing)}")


def _validate_environment(environment: object) -> None:
    if not isinstance(environment, dict):
        raise TypeError("Benchmark environment must be a mapping")
    missing_environment = REQUIRED_ENVIRONMENT_KEYS - environment.keys()
    if missing_environment:
        raise ValueError(
            f"Missing benchmark environment keys: {sorted(missing_environment)}"
        )


def _require_positive_integer(mapping: dict, key: str, label: str) -> int:
    value = mapping.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _require_nonempty_string(mapping: dict, key: str, label: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_scene_hash(mapping: dict, key: str, label: str) -> str:
    value = _require_nonempty_string(mapping, key, label)
    prefix = "sha256:"
    digest = value[len(prefix) :] if value.startswith(prefix) else ""
    if len(digest) != 64 or any(
        character not in "0123456789abcdef" for character in digest
    ):
        raise ValueError(f"{label} must be a sha256 hash")
    return value


def _require_nonnegative_number(mapping: dict, key: str, label: str) -> float:
    value = mapping.get(key)
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{label} must be a finite non-negative number")
    return float(value)


def _validate_timing_summary(summary: object, label: str) -> None:
    if not isinstance(summary, dict):
        raise TypeError(f"{label} must be a mapping")
    median = _require_nonnegative_number(
        summary, "median_seconds", f"{label}.median_seconds"
    )
    p95 = _require_nonnegative_number(summary, "p95_seconds", f"{label}.p95_seconds")
    if p95 < median:
        raise ValueError(f"{label}.p95_seconds must be at least median_seconds")


def _git_output(*args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=_REPOSITORY_ROOT,
        capture_output=True,
        check=True,
        text=True,
    )
    return completed.stdout


def _git_bytes(*args: str) -> bytes:
    return subprocess.run(
        ["git", *args],
        cwd=_REPOSITORY_ROOT,
        capture_output=True,
        check=True,
    ).stdout


def _source_fingerprint_paths() -> list[Path]:
    tracked = _git_output(
        "ls-files",
        "--",
        "benchmarks/interactive_scene_pipeline.py",
        "benchmarks/interactive_early_input.py",
        "pyproject.toml",
        "src/starplot",
    )
    return [
        _REPOSITORY_ROOT / relative_path
        for relative_path in sorted(filter(None, tracked.splitlines()))
    ]


def _fingerprint_source_entries(
    entries: Iterable[tuple[str, bytes]],
) -> str:
    digest = hashlib.sha256()
    for relative_path_text, content in entries:
        relative_path = relative_path_text.encode()
        digest.update(len(relative_path).to_bytes(8, "big"))
        digest.update(relative_path)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return f"sha256:{digest.hexdigest()}"


def _source_fingerprint() -> str:
    return _fingerprint_source_entries(
        (
            path.relative_to(_REPOSITORY_ROOT).as_posix(),
            path.read_bytes(),
        )
        for path in _source_fingerprint_paths()
    )


def _source_fingerprint_at_revision(revision: str) -> str:
    tracked = _git_output(
        "ls-tree",
        "-r",
        "--name-only",
        revision,
        "--",
        "benchmarks/interactive_scene_pipeline.py",
        "benchmarks/interactive_early_input.py",
        "pyproject.toml",
        "src/starplot",
    )
    paths = sorted(filter(None, tracked.splitlines()))
    return _fingerprint_source_entries(
        (path, _git_bytes("show", f"{revision}:{path}")) for path in paths
    )


def _tracked_worktree_dirty() -> bool:
    status = _git_output("status", "--porcelain=v1", "--untracked-files=all")
    for line in status.splitlines():
        if not line:
            continue
        path = line[3:].split(" -> ")[-1]
        if line.startswith("?? "):
            if path in _ALLOWED_UNTRACKED_REVIEW_DOCS:
                continue
            return True
        if path.startswith("benchmarks/baselines/") and path.endswith(".json"):
            continue
        return True
    return False


def _current_source_provenance() -> dict[str, object]:
    return {
        "fingerprint": _source_fingerprint(),
        "fingerprint_scope": list(_SOURCE_FINGERPRINT_SCOPE),
        "git_revision": _git_output("rev-parse", "HEAD").strip(),
        "tracked_dirty": _tracked_worktree_dirty(),
    }


def _workload_provenance(
    point_count: int,
    ordinary_point_count: int | None,
    repeats: int,
) -> dict[str, object]:
    workload: dict[str, object] = {
        # identity_fields made the marker layer actually interactive; without
        # them interaction gates measured a workload that emitted no events.
        "identity_fields": ["magnitude", "object_id", "type"],
        "ordinary_point_count": ordinary_point_count,
        "point_count": point_count,
        "repeats": repeats,
        "seed": _SEED,
    }
    encoded = json.dumps(workload, sort_keys=True, separators=(",", ":")).encode()
    return {
        **workload,
        "fingerprint": f"sha256:{hashlib.sha256(encoded).hexdigest()}",
    }


def _is_full_git_revision(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 40
        and all(character in "0123456789abcdef" for character in value)
    )


def _validate_source_revision(revision: str, expected_fingerprint: str) -> None:
    try:
        object_type = _git_output("cat-file", "-t", revision).strip()
    except subprocess.CalledProcessError as error:
        raise ValueError(
            "provenance.source.git_revision does not identify an existing commit"
        ) from error
    if object_type != "commit":
        raise ValueError(
            "provenance.source.git_revision does not identify an existing commit"
        )
    ancestor = subprocess.run(
        ["git", "merge-base", "--is-ancestor", revision, "HEAD"],
        cwd=_REPOSITORY_ROOT,
        capture_output=True,
        check=False,
    )
    if ancestor.returncode != 0:
        raise ValueError(
            "provenance.source.git_revision is not an ancestor of the current HEAD"
        )
    if _source_fingerprint_at_revision(revision) != expected_fingerprint:
        raise ValueError(
            "provenance.source fingerprint does not match its git_revision"
        )


def _validate_candidate_provenance(result: dict) -> int:
    provenance = result.get("provenance")
    if not isinstance(provenance, dict):
        raise TypeError("provenance must be a mapping")
    source = provenance.get("source")
    if not isinstance(source, dict):
        raise TypeError("provenance.source must be a mapping")
    _require_scene_hash(source, "fingerprint", "provenance.source.fingerprint")
    if source.get("fingerprint_scope") != _SOURCE_FINGERPRINT_SCOPE:
        raise ValueError("provenance.source.fingerprint_scope is invalid")
    revision = source.get("git_revision")
    if not _is_full_git_revision(revision):
        raise ValueError("provenance.source.git_revision must be a full git revision")
    if not isinstance(source.get("tracked_dirty"), bool):
        raise TypeError("provenance.source.tracked_dirty must be boolean")
    _validate_source_revision(revision, source["fingerprint"])

    current_source = _current_source_provenance()
    # An artifact-only follow-up commit legitimately changes HEAD without
    # changing any fingerprinted runtime source.  Keep the measured full SHA
    # as provenance, but bind validity to content and relevant dirty state.
    for key in ("fingerprint", "fingerprint_scope", "tracked_dirty"):
        if source.get(key) != current_source.get(key):
            raise ValueError(
                f"provenance.source.{key} does not match the current workspace"
            )

    workload = provenance.get("workload")
    if not isinstance(workload, dict):
        raise TypeError("provenance.workload must be a mapping")
    repeats = _require_positive_integer(
        workload, "repeats", "provenance.workload.repeats"
    )
    ordinary = result.get("ordinary_chart")
    ordinary_point_count = (
        ordinary.get("point_count") if isinstance(ordinary, dict) else None
    )
    expected_workload = _workload_provenance(
        result.get("point_count"), ordinary_point_count, repeats
    )
    if workload != expected_workload:
        raise ValueError("provenance.workload does not match the benchmark workload")
    for key, label in (
        ("raw_repetitions", "raw_repetitions"),
        ("ordinary_chart", "ordinary_chart.raw_repetitions"),
    ):
        if key == "ordinary_chart":
            values = (
                ordinary.get("raw_repetitions") if isinstance(ordinary, dict) else None
            )
        else:
            values = result.get(key)
        if values is not None and (
            not isinstance(values, list) or len(values) != repeats
        ):
            raise ValueError(f"{label} must contain exactly {repeats} repeats")
    return repeats


def _require_worker_repetition(entry: object, index: int, label: str) -> dict:
    if not isinstance(entry, dict):
        raise TypeError(f"{label}[{index}] must be a mapping")
    for key in (
        "arrow_payload_bytes",
        "external_html_bytes",
        "legacy_renderer_preparation_seconds",
        "legacy_renderer_total_seconds",
        "payload_bytes",
        "peak_rss_mb",
        "plotly_construction_seconds",
        "viewport_warm_ms",
    ):
        if key not in entry:
            raise ValueError(f"{label}[{index}] must contain {key}")
    return entry


def _validated_worker_repetitions(
    repetitions: object, repeats: int, label: str
) -> list[dict]:
    if not isinstance(repetitions, list) or len(repetitions) != repeats:
        raise ValueError(f"{label} must contain exactly {repeats} repeats")
    for index, entry in enumerate(repetitions):
        _require_worker_repetition(entry, index, label)
    return repetitions


def _raw_floats(repetitions: list[dict], key: str, label: str) -> list[float]:
    return [
        _require_nonnegative_number(repetition, key, f"{label}[{index}].{key}")
        for index, repetition in enumerate(repetitions)
    ]


def _raw_ints(repetitions: list[dict], key: str, label: str) -> set[int]:
    return {
        _require_positive_integer(repetition, key, f"{label}[{index}].{key}")
        for index, repetition in enumerate(repetitions)
    }


def _validate_summary_against_raw(
    summary: object, raw_values: list[float], label: str
) -> None:
    if not isinstance(summary, dict):
        raise TypeError(f"{label} must be a mapping")
    expected = summarize(raw_values)
    for field in ("median_seconds", "p95_seconds"):
        observed = _require_nonnegative_number(summary, field, f"{label}.{field}")
        if not math.isclose(observed, expected[field], rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError(f"{label}.{field} does not match raw repetitions")


def _validate_viewport_against_raw(
    viewport: object, repetitions: list[dict], label: str
) -> None:
    if not isinstance(viewport, dict):
        raise TypeError("viewport_warm must be a mapping")
    samples: list[float] = []
    for index, repetition in enumerate(repetitions):
        values = repetition.get("viewport_warm_ms")
        if not isinstance(values, list) or not values:
            raise ValueError(
                f"{label}[{index}].viewport_warm_ms must be a non-empty list"
            )
        for sample_index, value in enumerate(values):
            samples.append(
                _require_nonnegative_number(
                    {"value": value},
                    "value",
                    f"{label}[{index}].viewport_warm_ms[{sample_index}]",
                )
            )
    if not samples:
        raise ValueError(f"{label} viewport_warm_ms produced no samples")
    expected = {
        "median_ms": percentile(samples, 50),
        "p95_ms": percentile(samples, 95),
    }
    for field in ("median_ms", "p95_ms"):
        observed = _require_nonnegative_number(
            viewport, field, f"viewport_warm.{field}"
        )
        if not math.isclose(observed, expected[field], rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError(f"viewport_warm.{field} does not match raw repetitions")


def _validate_candidate_aggregates(result: dict, repeats: int) -> None:
    """Recompute every persisted aggregate from raw worker repetitions."""
    raw = _validated_worker_repetitions(
        result.get("raw_repetitions"), repeats, "raw_repetitions"
    )

    expected_point_count = result.get("point_count")
    for index, repetition in enumerate(raw):
        if "point_count" in repetition:
            observed = _require_positive_integer(
                repetition,
                "point_count",
                f"raw_repetitions[{index}].point_count",
            )
            if observed != expected_point_count:
                raise ValueError(
                    f"raw_repetitions[{index}].point_count does not match workload"
                )

    for key in ("payload_bytes", "arrow_payload_bytes", "external_html_bytes"):
        if key not in result:
            raise ValueError(f"{key} is missing")
        raw_values = _raw_ints(raw, key, "raw_repetitions")
        if len(raw_values) != 1:
            raise ValueError(f"{key} values are not identical across raw repetitions")
        top_value = _require_positive_integer(result, key, key)
        if top_value != raw_values.pop():
            raise ValueError(f"{key} does not match raw repetitions")

    peak_rss_values = _raw_floats(raw, "peak_rss_mb", "raw_repetitions")
    expected_peak_rss = max(peak_rss_values)
    observed_peak_rss = _require_nonnegative_number(
        result, "peak_rss_mb", "peak_rss_mb"
    )
    if not math.isclose(
        observed_peak_rss, expected_peak_rss, rel_tol=1e-12, abs_tol=1e-12
    ):
        raise ValueError("peak_rss_mb does not match raw repetitions")

    _validate_summary_against_raw(
        result.get("scene_compile"),
        _raw_floats(raw, "legacy_renderer_preparation_seconds", "raw_repetitions"),
        "scene_compile",
    )
    _validate_summary_against_raw(
        result.get("legacy_renderer_preparation"),
        _raw_floats(raw, "legacy_renderer_preparation_seconds", "raw_repetitions"),
        "legacy_renderer_preparation",
    )
    _validate_summary_against_raw(
        result.get("plotly_construction"),
        _raw_floats(raw, "plotly_construction_seconds", "raw_repetitions"),
        "plotly_construction",
    )
    _validate_summary_against_raw(
        result.get("legacy_renderer_total"),
        _raw_floats(raw, "legacy_renderer_total_seconds", "raw_repetitions"),
        "legacy_renderer_total",
    )

    browser = result.get("browser")
    if isinstance(browser, dict) and browser.get("status") == "measured":
        arrow_payload = result.get("arrow_payload_bytes")
        if (
            arrow_payload is not None
            and browser.get("arrow_payload_bytes") != arrow_payload
        ):
            raise ValueError(
                "browser.arrow_payload_bytes does not match raw repetitions"
            )

    if "viewport_warm" in result:
        _validate_viewport_against_raw(result["viewport_warm"], raw, "raw_repetitions")

    ordinary = result.get("ordinary_chart")
    if isinstance(ordinary, dict):
        expected_ordinary_points = (
            result.get("provenance", {}).get("workload", {}).get("ordinary_point_count")
        )
        if (
            expected_ordinary_points is not None
            and ordinary.get("point_count") != expected_ordinary_points
        ):
            raise ValueError("ordinary_chart.point_count does not match workload")
        ordinary_raw = _validated_worker_repetitions(
            ordinary.get("raw_repetitions"),
            repeats,
            "ordinary_chart.raw_repetitions",
        )
        for index, repetition in enumerate(ordinary_raw):
            if "point_count" in repetition:
                observed = _require_positive_integer(
                    repetition,
                    "point_count",
                    f"ordinary_chart.raw_repetitions[{index}].point_count",
                )
                if observed != expected_ordinary_points:
                    raise ValueError(
                        f"ordinary_chart.raw_repetitions[{index}].point_count "
                        "does not match workload"
                    )
        _validate_summary_against_raw(
            ordinary,
            _raw_floats(
                ordinary_raw,
                "legacy_renderer_total_seconds",
                "ordinary_chart.raw_repetitions",
            ),
            "ordinary_chart",
        )


def _validate_native_pipeline(pipeline: object) -> None:
    """The product-path block the matched-workload gates actually read."""
    if not isinstance(pipeline, dict):
        raise TypeError("native_pipeline must be a mapping")
    _require_nonnegative_number(pipeline, "peak_rss_mb", "native_pipeline.peak_rss_mb")
    _require_positive_integer(
        pipeline, "arrow_payload_bytes", "native_pipeline.arrow_payload_bytes"
    )
    _require_positive_integer(pipeline, "point_count", "native_pipeline.point_count")
    for key in ("scene_record", "scene_compile", "scene_export", "scene_total"):
        _validate_timing_summary(pipeline.get(key), f"native_pipeline.{key}")
    delivery_modes = pipeline.get("delivery_modes")
    if not isinstance(delivery_modes, dict):
        raise TypeError("native_pipeline.delivery_modes must be a mapping")
    for mode in ("external", "inline"):
        block = delivery_modes.get(mode)
        if not isinstance(block, dict):
            raise TypeError(f"native_pipeline.delivery_modes.{mode} must be a mapping")
        _require_nonnegative_number(
            block, "peak_rss_mb", f"native_pipeline.delivery_modes.{mode}.peak_rss_mb"
        )
        raw = block.get("raw_repetitions")
        if not isinstance(raw, list) or not raw:
            raise ValueError(
                f"native_pipeline.delivery_modes.{mode}.raw_repetitions "
                "must be a non-empty list"
            )
        for index, item in enumerate(raw):
            if item.get("delivery_mode") != mode:
                raise ValueError(
                    f"native_pipeline.delivery_modes.{mode}.raw_repetitions[{index}] "
                    f"has delivery_mode {item.get('delivery_mode')!r}"
                )
            stages = item.get("stage_peak_rss_mb")
            if not isinstance(stages, dict) or not all(
                isinstance(value, (int, float)) and math.isfinite(value) and value >= 0
                for value in stages.values()
            ):
                raise ValueError(
                    f"native_pipeline.delivery_modes.{mode}.raw_repetitions[{index}]"
                    ".stage_peak_rss_mb must hold finite non-negative numbers"
                )
        for key in ("scene_record", "scene_compile", "scene_export", "scene_total"):
            _validate_timing_summary(
                block.get(key), f"native_pipeline.delivery_modes.{mode}.{key}"
            )
    if (
        not isinstance(delivery_modes.get("inline", {}).get("inline_html_bytes"), int)
        or delivery_modes["inline"]["inline_html_bytes"] <= 0
    ):
        raise ValueError(
            "native_pipeline.delivery_modes.inline.inline_html_bytes must be a "
            "positive integer"
        )
    browser = pipeline.get("browser")
    if not isinstance(browser, dict):
        raise TypeError("native_pipeline.browser must be a mapping")
    if browser.get("status") not in {
        "measured",
        "measurement_failed",
        "playwright_not_installed",
    }:
        raise ValueError("native_pipeline.browser has invalid status")
    if browser["status"] == "measured":
        _validate_cold_browser_series(browser, "native_pipeline.browser")
        paired = browser.get("legacy_same_scene")
        if not isinstance(paired, dict):
            raise TypeError("native_pipeline.browser.legacy_same_scene must be a mapping")
        if paired.get("status") == "unsupported":
            reason = _require_nonempty_string(
                paired, "error", "native_pipeline.browser.legacy_same_scene.error"
            )
            if not reason.strip():
                raise ValueError(
                    "native_pipeline.browser.legacy_same_scene.error "
                    "must contain a non-whitespace reason"
                )
        else:
            _validate_cold_browser_series(paired, "native_pipeline.browser.legacy_same_scene")


def _validate_native_catalog(catalog: object) -> None:
    """The real dense-catalog workload is required gated evidence.

    A ``status: "unsupported"`` block still carries the real row count,
    five staged repetitions, and the refusal reason — the workload ran
    through record/compile and was honestly refused at export rather than
    skipped, so the gate can report BLOCKED with evidence.
    """
    if not isinstance(catalog, dict):
        raise TypeError("native_catalog must be a mapping")
    if catalog.get("catalog") != "BIG_SKY":
        raise ValueError("native_catalog.catalog must be BIG_SKY")
    status = catalog.get("status", "measured")
    if status not in ("measured", "unsupported"):
        raise ValueError(
            f"native_catalog.status must be measured or unsupported, got {status!r}"
        )
    _require_positive_integer(catalog, "row_count", "native_catalog.row_count")
    _require_nonnegative_number(catalog, "peak_rss_mb", "native_catalog.peak_rss_mb")
    if status == "measured":
        _require_positive_integer(
            catalog, "arrow_payload_bytes", "native_catalog.arrow_payload_bytes"
        )
    else:
        _require_nonempty_string(catalog, "error", "native_catalog.error")
    raw = catalog.get("raw_repetitions")
    if not isinstance(raw, list) or len(raw) < 5:
        raise ValueError(
            "native_catalog.raw_repetitions must hold at least 5 subprocess samples"
        )
    for index, item in enumerate(raw):
        for key in (
            "scene_record_seconds",
            "scene_compile_seconds",
            "scene_export_seconds",
            "scene_total_seconds",
            "peak_rss_mb",
            "row_count",
        ):
            _require_nonnegative_number(
                item, key, f"native_catalog.raw_repetitions[{index}].{key}"
            )
        if int(item["row_count"]) != int(catalog["row_count"]):
            raise ValueError(
                "native_catalog.raw_repetitions row_count differs from "
                "native_catalog.row_count"
            )
    for key in ("scene_record", "scene_compile", "scene_export", "scene_total"):
        summary = catalog.get(key)
        if not isinstance(summary, dict):
            raise TypeError(f"native_catalog.{key} must be a summary mapping")
        for stat in ("median_seconds", "p95_seconds"):
            _require_nonnegative_number(summary, stat, f"native_catalog.{key}.{stat}")
    browser = catalog.get("browser")
    if not isinstance(browser, dict):
        raise TypeError("native_catalog.browser must be a mapping")
    if status == "unsupported":
        if browser.get("status") != "unsupported":
            raise ValueError(
                "native_catalog.browser.status must be unsupported when the "
                f"workload is unsupported (got {browser.get('status')!r})"
            )
        return
    if browser.get("status") != "measured":
        raise ValueError(
            "native_catalog browser measurement is required and must be "
            f"measured (got {browser.get('status')!r})"
        )
    _validate_cold_browser_series(browser, "native_catalog.browser")
    for key in ("complete_render_median_ms", "complete_render_p95_ms"):
        _require_nonnegative_number(browser, key, f"native_catalog.browser.{key}")
    paired = browser.get("legacy_same_scene")
    if not isinstance(paired, dict):
        raise TypeError("native_catalog.browser.legacy_same_scene must be a mapping")
    if paired.get("status") == "unsupported":
        # The paired baseline is best-effort: the catalog scene can
        # exceed the Figure subset, and the gate then reports BLOCKED
        # with the adapter's refusal instead of a fabricated ratio.
        _require_nonempty_string(
            paired, "error", "native_catalog.browser.legacy_same_scene.error"
        )
    elif not isinstance(
        paired.get("complete_render_median_ms"), (int, float)
    ) or not math.isfinite(paired["complete_render_median_ms"]):
        raise ValueError(
            "native_catalog.browser.legacy_same_scene paired baseline is "
            "required for catalog gating"
        )
    else:
        _validate_cold_browser_series(paired, "native_catalog.browser.legacy_same_scene")


def _validate_legacy_provenance(result: dict) -> None:
    provenance = result.get("provenance")
    if not isinstance(provenance, dict) or set(provenance) != set(
        _LEGACY_MEASUREMENT_KINDS
    ):
        raise ValueError("provenance must contain dense_workload and ordinary_chart")
    for segment, measurement_kind in _LEGACY_MEASUREMENT_KINDS.items():
        evidence = provenance.get(segment)
        if not isinstance(evidence, dict):
            raise TypeError(f"provenance.{segment} must be a mapping")
        if evidence.get("measurement_kind") != measurement_kind:
            raise ValueError(f"provenance.{segment}.measurement_kind is not recognized")
        if not _is_full_git_revision(evidence.get("revision")):
            raise ValueError(
                f"provenance.{segment}.revision must be a full git revision"
            )
        captured_at = evidence.get("captured_at_utc")
        try:
            parsed = datetime.fromisoformat(captured_at)
        except (TypeError, ValueError):
            parsed = None
        if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(
                f"provenance.{segment}.captured_at_utc must be timezone-aware ISO time"
            )


def _require_raw_repeats(
    mapping: dict,
    key: str,
    label: str,
    repeats: int,
) -> list[float]:
    values = mapping.get(key)
    if not isinstance(values, list) or len(values) != repeats:
        raise ValueError(f"{label} must contain exactly {repeats} repeats")
    return [
        _require_nonnegative_number({"value": value}, "value", label)
        for value in values
    ]


def _require_nonempty_browser_repeats(
    mapping: dict,
    key: str,
    label: str,
    *,
    exact_count: int | None = None,
) -> list[float]:
    values = mapping.get(key)
    if exact_count is not None:
        if not isinstance(values, list) or len(values) != exact_count:
            raise ValueError(f"{label} must contain exactly {exact_count} repeats")
    elif not isinstance(values, list) or not values:
        raise ValueError(f"{label} must contain at least one repeat")
    return [
        _require_nonnegative_number({"value": value}, "value", label)
        for value in values
    ]


def _validate_cold_browser_series(series: dict, label: str) -> list[float]:
    """Validate every measured cold series against its retained raw samples."""
    raw_cold = _require_nonempty_browser_repeats(
        series,
        "raw_cold_repeats_ms",
        f"{label}.raw_cold_repeats_ms",
        exact_count=_BROWSER_COLD_SAMPLES,
    )
    raw_warm = _require_nonempty_browser_repeats(
        series, "raw_warm_repeats_ms", f"{label}.raw_warm_repeats_ms"
    )

    cold_start = _require_nonnegative_number(
        series, "cold_start_ms", f"{label}.cold_start_ms"
    )
    if not math.isclose(cold_start, raw_cold[0]):
        raise ValueError(
            f"{label}.cold_start_ms must be the first raw cold measurement"
        )
    cold_median = _require_nonnegative_number(
        series, "cold_start_median_ms", f"{label}.cold_start_median_ms"
    )
    cold_p95 = _require_nonnegative_number(
        series, "cold_start_p95_ms", f"{label}.cold_start_p95_ms"
    )
    if cold_p95 < cold_median:
        raise ValueError(
            f"{label}.cold_start_p95_ms must be at least cold_start_median_ms"
        )
    if not math.isclose(cold_median, percentile(raw_cold, 50)) or not math.isclose(
        cold_p95, percentile(raw_cold, 95)
    ):
        raise ValueError(
            f"{label} cold summary timings do not match raw_cold_repeats_ms"
        )
    return raw_warm


def _validate_browser_series(
    series: object,
    label: str,
    required_keys: tuple[str, ...],
    expected_completion_signal: str | None = None,
) -> list[float]:
    if not isinstance(series, dict):
        raise TypeError(f"{label} must be a mapping")
    missing = set(required_keys) - series.keys()
    if missing:
        formatted = ", ".join(sorted(f"{label}.{key}" for key in missing))
        raise ValueError(f"{label} missing keys: {formatted}")

    completion_signal = series.get("completion_signal")
    if completion_signal not in _BROWSER_COMPLETION_SIGNALS:
        raise ValueError(f"{label}.completion_signal is missing or unknown")
    if (
        expected_completion_signal is not None
        and completion_signal != expected_completion_signal
    ):
        raise ValueError(
            f"{label}.completion_signal must be {expected_completion_signal}"
        )

    raw_warm = _validate_cold_browser_series(series, label)
    # Preserve the existing primary-series policy without imposing duration
    # uniqueness on newly validated native/catalog samples from distinct runs.
    if series["cold_start_ms"] in raw_warm:
        raise ValueError(
            f"{label}.cold_start_ms must not be present in raw_warm_repeats_ms"
        )

    median = _require_nonnegative_number(
        series, "complete_render_median_ms", f"{label}.complete_render_median_ms"
    )
    p95 = _require_nonnegative_number(
        series, "complete_render_p95_ms", f"{label}.complete_render_p95_ms"
    )
    if p95 < median:
        raise ValueError(
            f"{label}.complete_render_p95_ms must be at least complete_render_median_ms"
        )
    if not math.isclose(median, percentile(raw_warm, 50)) or not math.isclose(
        p95, percentile(raw_warm, 95)
    ):
        raise ValueError(f"{label} summary timings do not match raw_warm_repeats_ms")

    all_navigation = series.get("all_navigation_timings")
    if isinstance(all_navigation, list):
        if not all_navigation:
            raise ValueError(f"{label}.all_navigation_timings must not be empty")
        for index, entry in enumerate(all_navigation):
            if not isinstance(entry, dict):
                raise TypeError(
                    f"{label}.all_navigation_timings[{index}] must be a mapping"
                )
            entry_signal = entry.get("completion_signal")
            if entry_signal not in _BROWSER_COMPLETION_SIGNALS:
                raise ValueError(
                    f"{label}.all_navigation_timings[{index}] has an unknown "
                    "completion signal"
                )
            if (
                expected_completion_signal is not None
                and entry_signal != expected_completion_signal
            ):
                raise ValueError(
                    f"{label}.all_navigation_timings[{index}] must use "
                    f"{expected_completion_signal}"
                )
            nav = entry.get("navigation_timings")
            if not isinstance(nav, list) or not nav:
                raise ValueError(
                    f"{label}.all_navigation_timings[{index}].navigation_timings "
                    "must be a non-empty list"
                )
            for nav_index, timing in enumerate(nav):
                if not isinstance(timing, dict) or not all(
                    math.isfinite(timing.get(field, float("nan")))
                    for field in (
                        "startTime",
                        "duration",
                        "domComplete",
                        "loadEventEnd",
                        "responseEnd",
                    )
                ):
                    raise ValueError(
                        f"{label}.all_navigation_timings[{index}]"
                        f".navigation_timings[{nav_index}] is not finite"
                    )

    all_signals = series.get("all_completion_signals")
    if isinstance(all_signals, list):
        if not all_signals:
            raise ValueError(f"{label}.all_completion_signals must not be empty")
        for index, signal in enumerate(all_signals):
            if signal not in _BROWSER_COMPLETION_SIGNALS:
                raise ValueError(
                    f"{label}.all_completion_signals[{index}] is an unknown signal"
                )
            if (
                expected_completion_signal is not None
                and signal != expected_completion_signal
            ):
                raise ValueError(
                    f"{label}.all_completion_signals[{index}] must be "
                    f"{expected_completion_signal}"
                )
        if isinstance(all_navigation, list):
            navigation_signals = [
                entry["completion_signal"] for entry in all_navigation
            ]
            if all_signals != navigation_signals:
                raise ValueError(
                    f"{label}.all_completion_signals must match all_navigation_timings"
                )

    return raw_warm


def _validate_primary_browser(browser: object) -> None:
    if not isinstance(browser, dict):
        raise TypeError("browser must be a mapping")
    status = browser.get("status")
    if status not in {
        "measured",
        "measurement_failed",
        "playwright_not_installed",
    }:
        raise ValueError("browser has invalid or missing status")
    if browser.get("source_kind") != "external-arrow-http":
        raise ValueError("browser.source_kind must be external-arrow-http")
    if status != "measured":
        if status == "measurement_failed":
            _require_nonempty_string(browser, "error", "browser.error")
        return

    _require_nonempty_string(browser, "engine", "browser.engine")
    _require_nonempty_string(browser, "engine_version", "browser.engine_version")
    scene_hash = _require_scene_hash(browser, "scene_hash", "browser.scene_hash")
    _require_positive_integer(
        browser, "arrow_payload_bytes", "browser.arrow_payload_bytes"
    )

    _validate_browser_series(
        browser,
        "browser",
        (
            "all_completion_signals",
            "all_navigation_timings",
            "cold_start_ms",
            "cold_start_median_ms",
            "cold_start_p95_ms",
            "completion_signal",
            "complete_render_median_ms",
            "complete_render_p95_ms",
            "raw_cold_repeats_ms",
            "raw_warm_repeats_ms",
            "scene_hash",
            "source_kind",
        ),
        expected_completion_signal="starplot-product-promise",
    )

    legacy = browser.get("legacy_same_scene")
    if not isinstance(legacy, dict):
        raise TypeError("browser.legacy_same_scene must be a mapping")
    if legacy.get("source_kind") != "direct-plotly-same-scene-http":
        raise ValueError(
            "browser.legacy_same_scene.source_kind must be "
            "direct-plotly-same-scene-http"
        )
    legacy_hash = _require_scene_hash(
        legacy, "scene_hash", "browser.legacy_same_scene.scene_hash"
    )
    if legacy_hash != scene_hash:
        raise ValueError(
            "browser.legacy_same_scene.scene_hash must match browser.scene_hash"
        )
    _validate_browser_series(
        legacy,
        "browser.legacy_same_scene",
        (
            "all_completion_signals",
            "all_navigation_timings",
            "cold_start_ms",
            "cold_start_median_ms",
            "cold_start_p95_ms",
            "completion_signal",
            "complete_render_median_ms",
            "complete_render_p95_ms",
            "raw_cold_repeats_ms",
            "raw_warm_repeats_ms",
            "scene_hash",
            "source_kind",
        ),
        expected_completion_signal="plotly-fallback",
    )


def _validate_legacy_baseline(result: dict) -> None:
    missing = REQUIRED_LEGACY_BASELINE_KEYS - result.keys()
    if missing:
        raise ValueError(f"Missing legacy baseline keys: {sorted(missing)}")
    _validate_environment(result.get("environment"))
    _require_positive_integer(result, "point_count", "point_count")
    _require_nonnegative_number(result, "peak_rss_mb", "peak_rss_mb")
    ordinary = result.get("ordinary_chart")
    if not isinstance(ordinary, dict):
        raise TypeError("ordinary_chart must be a mapping")
    _validate_timing_summary(result.get("scene_compile"), "scene_compile")
    _validate_timing_summary(ordinary, "ordinary_chart")
    _require_positive_integer(ordinary, "point_count", "ordinary_chart.point_count")
    browser = result.get("browser")
    if not isinstance(browser, dict):
        raise TypeError("browser must be a mapping")
    if browser.get("status") != "not_applicable":
        raise ValueError("legacy baseline browser.status must be not_applicable")
    _require_nonempty_string(
        browser, "source_kind", "legacy baseline browser.source_kind"
    )
    _require_nonempty_string(browser, "reason", "legacy baseline browser.reason")
    _validate_legacy_provenance(result)


def validate_benchmark_artifact(result: dict) -> None:
    """Validate the stricter schema required for a persisted baseline JSON."""
    if result.get("schema_version") != BENCHMARK_SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {BENCHMARK_SCHEMA_VERSION}")
    artifact_role = result.get("artifact_role")
    if artifact_role == "legacy_baseline":
        _validate_legacy_baseline(result)
        return
    if artifact_role != "candidate":
        raise ValueError("artifact_role must be candidate or legacy_baseline")

    validate_result(result)
    missing = REQUIRED_ARTIFACT_KEYS - result.keys()
    if missing:
        raise ValueError(f"Missing benchmark artifact keys: {sorted(missing)}")
    _validate_environment(result.get("environment"))
    _require_positive_integer(result, "point_count", "point_count")
    repeats = _validate_candidate_provenance(result)
    _validate_primary_browser(result.get("browser"))
    _validate_candidate_aggregates(result, repeats)
    _validate_native_catalog(result.get("native_catalog"))
    _validate_native_pipeline(result.get("native_pipeline"))
    coverage = result.get("plot_type_coverage")
    if not isinstance(coverage, dict) or not isinstance(coverage.get("semantics"), str):
        raise TypeError("plot_type_coverage must include string semantics")
    plot_types = coverage.get("plot_types")
    if not isinstance(plot_types, dict):
        raise TypeError("plot_type_coverage.plot_types must be a mapping")
    if set(plot_types) != _SUPPORTED_INTERACTIVE_PLOT_KINDS:
        raise ValueError(
            "plot_type_coverage.plot_types must cover exactly "
            f"{sorted(_SUPPORTED_INTERACTIVE_PLOT_KINDS)}"
        )
    for name, evidence in plot_types.items():
        if not isinstance(evidence, dict) or evidence.get("plot_kind") != name:
            raise ValueError(f"plot_type_coverage {name!r} has invalid plot_kind")
        for metric in (
            "recorded_command_count",
            "scene_layer_count",
            "rendered_primitive_count",
        ):
            value = evidence.get(metric)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(
                    f"plot_type_coverage {name!r} requires positive integer {metric}"
                )
        kinds = evidence.get("recorded_command_kinds")
        if (
            not isinstance(kinds, list)
            or not kinds
            or not all(isinstance(kind, str) and kind for kind in kinds)
        ):
            raise ValueError(
                f"plot_type_coverage {name!r} requires recorded_command_kinds"
            )
        for metric in ("scene_compile_seconds", "scene_export_seconds"):
            value = evidence.get(metric)
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError(
                    f"plot_type_coverage {name!r} requires non-negative {metric}"
                )
    browser_coverage = coverage.get("browser")
    if not isinstance(browser_coverage, dict):
        raise TypeError("plot_type_coverage.browser must be a mapping")
    if not isinstance(browser_coverage.get("semantics"), str):
        raise TypeError("plot_type_coverage.browser must include string semantics")
    browser_status = browser_coverage.get("status")
    if browser_status not in {
        "measured",
        "measurement_failed",
        "playwright_not_installed",
    }:
        raise ValueError("plot_type_coverage.browser has invalid status")
    if browser_status == "measured":
        browser_plot_types = browser_coverage.get("plot_types")
        if not isinstance(browser_plot_types, dict):
            raise ValueError("plot_type_coverage.browser.plot_types must be a mapping")
        if set(browser_plot_types) != _SUPPORTED_INTERACTIVE_PLOT_KINDS:
            raise ValueError(
                "plot_type_coverage browser plot_types must cover exactly "
                f"{sorted(_SUPPORTED_INTERACTIVE_PLOT_KINDS)}"
            )
        for name, evidence in browser_plot_types.items():
            if not isinstance(evidence, dict):
                raise TypeError(
                    f"plot_type_coverage browser {name!r} evidence must be a mapping"
                )
            payload_bytes = evidence.get("arrow_payload_bytes")
            if (
                not isinstance(payload_bytes, int)
                or isinstance(payload_bytes, bool)
                or payload_bytes <= 0
            ):
                raise ValueError(
                    f"plot_type_coverage browser {name!r} requires Arrow payload bytes"
                )
            scene_hash = evidence.get("scene_hash")
            if not isinstance(scene_hash, str) or not scene_hash.startswith("sha256:"):
                raise ValueError(
                    f"plot_type_coverage browser {name!r} requires a scene hash"
                )
            completion_signals = evidence.get("all_completion_signals")
            if (
                not isinstance(completion_signals, list)
                or len(completion_signals) != repeats
                or any(
                    signal != "starplot-product-promise"
                    for signal in completion_signals
                )
            ):
                raise ValueError(
                    f"plot_type_coverage browser {name!r} requires "
                    "starplot-product-promise for every repeat"
                )
            raw_repeats = _require_nonempty_browser_repeats(
                evidence,
                "raw_render_repeats_ms",
                f"plot_type_coverage browser {name!r}.raw_render_repeats_ms",
            )
            if len(raw_repeats) != repeats:
                raise ValueError(
                    f"plot_type_coverage browser {name!r} requires exactly "
                    f"{repeats} raw render repeats"
                )
            for metric in (
                "complete_render_median_ms",
                "complete_render_p95_ms",
            ):
                value = evidence.get(metric)
                if (
                    not isinstance(value, (int, float))
                    or isinstance(value, bool)
                    or not math.isfinite(value)
                    or value < 0
                ):
                    raise ValueError(
                        f"plot_type_coverage browser {name!r} requires non-negative "
                        f"{metric}"
                    )
            if not math.isclose(
                evidence["complete_render_median_ms"], percentile(raw_repeats, 50)
            ) or not math.isclose(
                evidence["complete_render_p95_ms"], percentile(raw_repeats, 95)
            ):
                raise ValueError(
                    f"plot_type_coverage browser {name!r} summary timings do not "
                    "match raw render repeats"
                )


def percentile(values: list[float], q: float) -> float:
    return float(np.percentile(np.asarray(values, dtype=np.float64), q))


def summarize(values: list[float]) -> dict[str, float]:
    return {
        "median_seconds": percentile(values, 50),
        "p95_seconds": percentile(values, 95),
    }


def _metric(mapping: dict, path: str) -> float | None:
    value: object = mapping
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    return numeric if math.isfinite(numeric) else None


def _metric_container(mapping: dict, path: str) -> object:
    """Resolve a dotted path without coercing — for structured blocks."""
    value: object = mapping
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def _measurement_contract_reason(before: dict, after: dict, metric: str) -> str | None:
    """Missing route/workload evidence is incomparable, never a ratio PASS."""
    old = (before.get("measurement_contracts") or {}).get(metric)
    new = (after.get("measurement_contracts") or {}).get(metric)
    if not isinstance(old, dict) or not isinstance(new, dict):
        return "measurement contract missing (metadata/workload/delivery/lifecycle unproven)"
    for field in (
        "route",
        "point_count",
        "seed",
        "projection",
        "style_distribution",
        "viewport",
        "identity_fields",
        "delivery",
        "lifecycle",
    ):
        if field not in old or field not in new:
            return f"measurement contract {field} missing"
    differences = sorted(
        key for key in old.keys() | new.keys() if old.get(key) != new.get(key)
    )
    return (
        "measurement contract differs: " + ", ".join(differences)
        if differences
        else None
    )


def _evaluate_gates(before: dict, after: dict) -> tuple[list[str], list[dict]]:
    """Shared gate evaluation: returns (failures, structured gate log).

    The structured log is what makes the verdict independently recomputable:
    every gate records its metric, both sides' raw values, the threshold and
    the verdict instead of only a prose string.
    """
    failures: list[str] = []
    gate_log: list[dict] = []

    def _entry(gate, **fields):
        gate_log.append({"gate": gate, **fields})

    def ratio_gate(
        label: str, before_path: str, after_path: str, maximum: float
    ) -> None:
        if label in ("scene_compile", "peak_rss", "ordinary_chart"):
            reason = _measurement_contract_reason(before, after, label)
            if reason:
                failures.append(f"{label} BLOCKED: {reason}")
                _entry(
                    label,
                    verdict="BLOCKED",
                    reason=reason,
                    threshold=maximum,
                    baseline=_metric(before, before_path),
                    candidate=_metric(after, after_path),
                    baseline_path=before_path,
                    candidate_path=after_path,
                )
                return
        baseline = _metric(before, before_path)
        current = _metric(after, after_path)
        if baseline is None:
            failures.append(f"{label} baseline is missing ({before_path})")
            _entry(
                label,
                verdict="FAIL",
                reason="baseline missing",
                baseline_path=before_path,
                candidate_path=after_path,
                threshold=maximum,
            )
        elif current is None:
            failures.append(f"{label} result is missing ({after_path})")
            _entry(
                label,
                verdict="FAIL",
                reason="candidate missing",
                baseline_path=before_path,
                candidate_path=after_path,
                threshold=maximum,
            )
        elif baseline == 0:
            verdict = "FAIL" if current > 0 else "PASS"
            if verdict == "FAIL":
                failures.append(
                    f"{label} baseline is zero, current {current:.6g} exceeds {maximum:.6g}"
                )
            _entry(
                label,
                verdict=verdict,
                baseline=baseline,
                candidate=current,
                threshold=maximum,
                baseline_path=before_path,
                candidate_path=after_path,
            )
        else:
            ratio = current / baseline
            verdict = "FAIL" if ratio > maximum else "PASS"
            if verdict == "FAIL":
                failures.append(
                    f"{label} ratio {ratio:.3f} exceeds {maximum:.3f} "
                    f"({current:.6g} / {baseline:.6g})"
                )
            _entry(
                label,
                verdict=verdict,
                ratio=ratio,
                baseline=baseline,
                candidate=current,
                threshold=maximum,
                baseline_path=before_path,
                candidate_path=after_path,
            )

    def maximum_gate(label: str, path: str, maximum: float) -> None:
        current = _metric(after, path)
        if current is None:
            failures.append(f"{label} is missing ({path})")
            _entry(
                label,
                verdict="FAIL",
                reason="candidate missing",
                candidate_path=path,
                threshold=maximum,
            )
        else:
            verdict = "FAIL" if current > maximum else "PASS"
            if verdict == "FAIL":
                failures.append(f"{label} {current:.6g} exceeds {maximum:.6g}")
            _entry(
                label,
                verdict=verdict,
                candidate=current,
                threshold=maximum,
                candidate_path=path,
            )

    ratio_gate(
        "scene_compile",
        "scene_compile.median_seconds",
        "scene_compile.median_seconds",
        PERFORMANCE_GATES["scene_compile_ratio_max"],
    )
    ratio_gate(
        "peak_rss",
        "peak_rss_mb",
        "peak_rss_mb",
        PERFORMANCE_GATES["peak_rss_ratio_max"],
    )
    maximum_gate(
        "arrow_payload_bytes",
        "arrow_payload_bytes",
        PERFORMANCE_GATES["arrow_payload_bytes_max"],
    )
    maximum_gate(
        "external_html_bytes",
        "external_html_bytes",
        PERFORMANCE_GATES["external_html_bytes_max"],
    )
    primary_browser = after.get("browser", {})
    paired_browser = primary_browser.get("legacy_same_scene")
    if primary_browser.get("status") != "measured":
        failures.append("browser primary measurement is not measured")
        _entry(
            "browser_complete_render",
            verdict="FAIL",
            reason="primary browser status is not measured",
            threshold=PERFORMANCE_GATES["browser_complete_render_ratio_max"],
        )
    elif isinstance(paired_browser, dict):
        legacy = _metric(paired_browser, "complete_render_median_ms")
        current = _metric(after, "browser.complete_render_median_ms")
        gate_fields = {
            "baseline": legacy,
            "candidate": current,
            "baseline_path": "browser.legacy_same_scene.complete_render_median_ms",
            "candidate_path": "browser.complete_render_median_ms",
            "threshold": PERFORMANCE_GATES["browser_complete_render_ratio_max"],
        }
        if paired_browser.get("scene_hash") != primary_browser.get("scene_hash"):
            failures.append(
                "browser_complete_render paired legacy fixture scene_hash differs"
            )
            _entry(
                "browser_complete_render",
                verdict="FAIL",
                reason="paired scene_hash differs",
                **gate_fields,
            )
        elif legacy is None:
            failures.append("browser_complete_render paired legacy result is missing")
            _entry(
                "browser_complete_render",
                verdict="FAIL",
                reason="paired baseline missing",
                **gate_fields,
            )
        elif current is None:
            failures.append(
                "browser_complete_render result is missing (browser.complete_render_median_ms)"
            )
            _entry(
                "browser_complete_render",
                verdict="FAIL",
                reason="candidate missing",
                **gate_fields,
            )
        elif legacy == 0:
            verdict = "FAIL" if current > 0 else "PASS"
            if verdict == "FAIL":
                failures.append(
                    "browser_complete_render baseline is zero, current "
                    f"{current:.6g} exceeds "
                    f"{PERFORMANCE_GATES['browser_complete_render_ratio_max']:.6g}"
                )
            _entry("browser_complete_render", verdict=verdict, **gate_fields)
        else:
            ratio = current / legacy
            verdict = (
                "FAIL"
                if ratio > PERFORMANCE_GATES["browser_complete_render_ratio_max"]
                else "PASS"
            )
            if verdict == "FAIL":
                failures.append(
                    "browser_complete_render ratio "
                    f"{ratio:.3f} exceeds "
                    f"{PERFORMANCE_GATES['browser_complete_render_ratio_max']:.3f} "
                    f"({current:.6g} / {legacy:.6g})"
                )
            _entry(
                "browser_complete_render",
                verdict=verdict,
                ratio=ratio,
                **gate_fields,
            )
    else:
        ratio_gate(
            "browser_complete_render",
            "browser.complete_render_median_ms",
            "browser.complete_render_median_ms",
            PERFORMANCE_GATES["browser_complete_render_ratio_max"],
        )
    maximum_gate(
        "browser_complete_render_p95",
        "browser.complete_render_p95_ms",
        PERFORMANCE_GATES["browser_complete_render_p95_ms_max"],
    )
    maximum_gate(
        "browser_cold_start_p95",
        "browser.cold_start_p95_ms",
        PERFORMANCE_GATES["browser_cold_start_ms_max"],
    )
    ratio_gate(
        "ordinary_chart",
        "ordinary_chart.median_seconds",
        "ordinary_chart.median_seconds",
        PERFORMANCE_GATES["ordinary_chart_regression_ratio_max"],
    )
    maximum_gate(
        "viewport_warm_median",
        "viewport_warm.median_ms",
        PERFORMANCE_GATES["viewport_warm_median_ms_max"],
    )
    maximum_gate(
        "viewport_warm_p95",
        "viewport_warm.p95_ms",
        PERFORMANCE_GATES["viewport_warm_p95_ms_max"],
    )

    def in_run_ratio_gate(
        label: str, baseline_path: str, current_path: str, maximum: float
    ) -> None:
        """Compare two series inside the candidate run's matched workload."""
        baseline = _metric(after, baseline_path)
        current = _metric(after, current_path)
        if baseline is None:
            failures.append(f"{label} in-run baseline is missing ({baseline_path})")
            _entry(
                label,
                verdict="FAIL",
                reason="in-run baseline missing",
                baseline_path=baseline_path,
                candidate_path=current_path,
                threshold=maximum,
            )
        elif current is None:
            failures.append(f"{label} result is missing ({current_path})")
            _entry(
                label,
                verdict="FAIL",
                reason="candidate missing",
                baseline_path=baseline_path,
                candidate_path=current_path,
                threshold=maximum,
            )
        elif baseline == 0:
            verdict = "FAIL" if current > 0 else "PASS"
            if verdict == "FAIL":
                failures.append(
                    f"{label} in-run baseline is zero, current {current:.6g} "
                    f"exceeds {maximum:.6g}"
                )
            _entry(
                label,
                verdict=verdict,
                baseline=baseline,
                candidate=current,
                threshold=maximum,
                baseline_path=baseline_path,
                candidate_path=current_path,
            )
        else:
            ratio = current / baseline
            verdict = "FAIL" if ratio > maximum else "PASS"
            if verdict == "FAIL":
                failures.append(
                    f"{label} ratio {ratio:.3f} exceeds {maximum:.3f} "
                    f"({current:.6g} / {baseline:.6g})"
                )
            _entry(
                label,
                verdict=verdict,
                ratio=ratio,
                baseline=baseline,
                candidate=current,
                threshold=maximum,
                baseline_path=baseline_path,
                candidate_path=current_path,
            )

    def interaction_gates(prefix: str, interaction: object) -> None:
        """Identity-ready / early-input / post-navigation checks for one
        measured native browser block."""
        label = f"{prefix}_interaction"
        if not isinstance(interaction, dict):
            failures.append(f"{label} summary is missing")
            _entry(label, verdict="FAIL", reason="interaction summary missing")
            return
        maximum = PERFORMANCE_GATES["native_identity_ready_p95_ms_max"]
        ready = _metric_container(interaction, "identity_ready_ms_p95")
        if ready is None:
            failures.append(f"{label}.identity_ready p95 is missing")
            _entry(
                f"{label}_identity_ready_p95",
                verdict="FAIL",
                reason="identity-ready p95 missing",
                threshold=maximum,
            )
        else:
            verdict = "FAIL" if ready > maximum else "PASS"
            if verdict == "FAIL":
                failures.append(
                    f"{label}.identity_ready p95 {ready:.6g}ms exceeds {maximum}ms"
                )
            _entry(
                f"{label}_identity_ready_p95",
                verdict=verdict,
                candidate=ready,
                threshold=maximum,
            )
        early_max = PERFORMANCE_GATES["native_early_input_median_ms_max"]
        for kind in ("hover", "click"):
            value = _metric_container(interaction, f"early_{kind}_ms_median")
            if value is None:
                failures.append(f"{label}.early_{kind} median is missing")
                _entry(
                    f"{label}_early_{kind}_median",
                    verdict="FAIL",
                    reason="early-input median missing",
                    threshold=early_max,
                )
            else:
                verdict = "FAIL" if value > early_max else "PASS"
                if verdict == "FAIL":
                    failures.append(
                        f"{label}.early_{kind} median {value:.6g}ms exceeds "
                        f"{early_max}ms"
                    )
                _entry(
                    f"{label}_early_{kind}_median",
                    verdict=verdict,
                    candidate=value,
                    threshold=early_max,
                )
        pick_max = PERFORMANCE_GATES["native_post_navigation_pick_p95_ms_max"]
        for kind in ("post_pan_pick", "post_zoom_pick"):
            value = _metric_container(interaction, f"{kind}_ms_p95")
            if value is None:
                failures.append(f"{label}.{kind} p95 is missing")
                _entry(
                    f"{label}_{kind}_p95",
                    verdict="FAIL",
                    reason="post-navigation pick p95 missing",
                    threshold=pick_max,
                )
            else:
                verdict = "FAIL" if value > pick_max else "PASS"
                if verdict == "FAIL":
                    failures.append(
                        f"{label}.{kind} p95 {value:.6g}ms exceeds {pick_max}ms"
                    )
                _entry(
                    f"{label}_{kind}_p95",
                    verdict=verdict,
                    candidate=value,
                    threshold=pick_max,
                )
        # Identity correctness: every measured probe must resolve the aimed
        # row.  A scene where no probe could run is a missing-measurement
        # failure, not a silent pass.
        for flag in (
            "early_hover_identity",
            "early_click_identity",
            "first_hover_identity",
            "first_click_identity",
            "post_pan_pick_identity",
            "post_zoom_pick_identity",
        ):
            passed = interaction.get(f"{flag}_pass")
            failed = interaction.get(f"{flag}_fail")
            unmeasured = interaction.get(f"{flag}_unmeasured")
            samples = interaction.get("samples")
            counts_valid = (
                all(
                    type(value) is int and value >= 0
                    for value in (passed, failed, unmeasured, samples)
                )
                and samples > 0
            )
            if not counts_valid:
                verdict = "FAIL"
                failures.append(f"{label}.{flag}: invalid or missing identity counts")
            elif failed:
                verdict = "FAIL"
                failures.append(
                    f"{label}.{flag}: {failed} probe(s) resolved wrong identity"
                )
            elif passed == samples and unmeasured == 0:
                verdict = "PASS"
            else:
                verdict = "FAIL"
                failures.append(
                    f"{label}.{flag}: no probe resolved identity completely "
                    f"({passed}/{samples} passed, {unmeasured} unmeasured)"
                )
            _entry(
                f"{label}_{flag}",
                verdict=verdict,
                passes=passed,
                failures_count=failed,
                unmeasured=unmeasured,
            )

    # RSS and Arrow bytes only compare isolated external-only lifecycles with proven
    # matching route, geometry and metadata. Shared point count alone is not
    # enough; the combined legacy diagnostic is never this denominator.
    control = after.get("external_control") or {}
    product = after.get("native_pipeline") or {}
    reason = _measurement_contract_reason(
        {
            "measurement_contracts": {
                "native_peak_rss": control.get("measurement_contract")
            }
        },
        {
            "measurement_contracts": {
                "native_peak_rss": product.get("measurement_contract")
            }
        },
        "native_peak_rss",
    )
    if not reason:
        control_proof, product_proof = (
            control.get("logical_footprint"),
            product.get("logical_footprint"),
        )
        if not isinstance(control_proof, dict) or not isinstance(product_proof, dict):
            reason = "logical source/style/viewport footprint proof missing"
        elif not control_proof.get("sha256") or control_proof != product_proof:
            reason = "logical source/style/viewport footprint differs"
    for label, metric, threshold_key in (
        ("native_peak_rss", "peak_rss_mb", "native_peak_rss_ratio_max"),
        (
            "native_arrow_payload",
            "arrow_payload_bytes",
            "native_arrow_payload_ratio_max",
        ),
    ):
        baseline_path = f"external_control.{metric}"
        candidate_path = f"native_pipeline.{metric}"
        if reason:
            failures.append(f"{label} BLOCKED: {reason}")
            _entry(
                label,
                verdict="BLOCKED",
                reason=reason,
                threshold=PERFORMANCE_GATES[threshold_key],
                baseline=_metric(after, baseline_path),
                candidate=_metric(after, candidate_path),
            )
        else:
            in_run_ratio_gate(
                label, baseline_path, candidate_path, PERFORMANCE_GATES[threshold_key]
            )
    native_browser = after.get("native_pipeline", {}).get("browser", {})
    if not isinstance(native_browser, dict):
        failures.append("native_pipeline.browser must be a mapping")
        _entry(
            "native_browser_transport",
            verdict="FAIL",
            reason="native_pipeline.browser is not a mapping",
        )
        _entry(
            "native_browser_complete_render_p95",
            verdict="FAIL",
            reason="native_pipeline.browser is not a mapping",
            threshold=PERFORMANCE_GATES["browser_complete_render_p95_ms_max"],
        )
    elif native_browser.get("status") != "measured":
        failures.append("native_pipeline browser measurement is not measured")
        _entry(
            "native_browser_transport",
            verdict="FAIL",
            reason="native browser status is not measured",
        )
        _entry(
            "native_browser_complete_render_p95",
            verdict="FAIL",
            reason="native browser status is not measured",
            threshold=PERFORMANCE_GATES["browser_complete_render_p95_ms_max"],
        )
    else:
        # The transport comparison must pair against the same-scene Figure
        # baseline produced beside the native page — never the primary
        # fixture's 1000x500 legacy scene, which is a different workload.
        native_paired = native_browser.get("legacy_same_scene")
        if (
            isinstance(native_paired, dict)
            and native_paired.get("status") == "unsupported"
        ):
            reason = "paired baseline unavailable: " + str(
                native_paired.get("error", "no reason recorded")
            )
            failures.append(f"native_browser_transport BLOCKED: {reason}")
            _entry(
                "native_browser_transport",
                verdict="BLOCKED",
                reason=reason,
                threshold=PERFORMANCE_GATES["native_browser_render_ratio_max"],
            )
        elif isinstance(native_paired, dict) and native_paired.get(
            "scene_hash"
        ) != native_browser.get("scene_hash"):
            failures.append(
                "native_browser_transport paired fixture scene_hash differs"
            )
            _entry(
                "native_browser_transport",
                verdict="FAIL",
                reason="paired scene_hash differs",
                threshold=PERFORMANCE_GATES["native_browser_render_ratio_max"],
            )
        else:
            in_run_ratio_gate(
                "native_browser_transport",
                "native_pipeline.browser.legacy_same_scene.complete_render_median_ms",
                "native_pipeline.browser.complete_render_median_ms",
                PERFORMANCE_GATES["native_browser_render_ratio_max"],
            )
        maximum_gate(
            "native_browser_complete_render_p95",
            "native_pipeline.browser.complete_render_p95_ms",
            PERFORMANCE_GATES["browser_complete_render_p95_ms_max"],
        )
        interaction_gates("native", native_browser.get("interaction"))
    plot_type_browser = after.get("plot_type_coverage", {}).get("browser", {})
    if plot_type_browser.get("status") != "measured":
        failures.append("plot_type_coverage browser diagnostics are not measured")
        _entry(
            "plot_type_coverage_browser",
            verdict="FAIL",
            reason="plot_type_coverage browser status is not measured",
        )
    else:
        _entry("plot_type_coverage_browser", verdict="PASS")

    # Every measured browser series inside one candidate run must report the
    # same engine version: paired comparisons assume a single browser.
    engine_versions = {}
    for path in (
        "browser",
        "native_pipeline.browser",
        "native_catalog.browser",
        "plot_type_coverage.browser",
    ):
        block = _metric_container(after, path)
        if isinstance(block, dict) and block.get("status") == "measured":
            version = block.get("engine_version")
            if version:
                engine_versions[path] = version
    if len(set(engine_versions.values())) > 1:
        failures.append(
            f"browser engine versions differ inside one run: {engine_versions}"
        )
        _entry(
            "browser_engine_consistency",
            verdict="FAIL",
            reason="measured browser series report different engine versions",
            engine_versions=engine_versions,
        )
    elif engine_versions:
        _entry(
            "browser_engine_consistency",
            verdict="PASS",
            engine_versions=engine_versions,
        )

    # Real-catalog gates: the shipped dense example enters the comparison
    # surface like any other product workload.
    catalog = after.get("native_catalog")
    if not isinstance(catalog, dict):
        failures.append("native_catalog is missing")
    else:
        row_count = catalog.get("row_count")
        if (
            not isinstance(row_count, int)
            or row_count < PERFORMANCE_GATES["catalog_row_count_min"]
        ):
            failures.append(
                f"native_catalog row_count {row_count} is below the dense "
                f"workload minimum "
                f"{PERFORMANCE_GATES['catalog_row_count_min']}"
            )
        repeats = catalog.get("raw_repetitions") or []
        if len(repeats) < PERFORMANCE_GATES["catalog_repeats_min"]:
            failures.append(
                f"native_catalog has {len(repeats)} repeats; "
                f"{PERFORMANCE_GATES['catalog_repeats_min']} required"
            )
        catalog_browser = catalog.get("browser") or {}
        if catalog.get("status") == "unsupported":
            # Capability boundary, not a measurement defect: the scene
            # compiled on real catalog data but export refused because
            # order-exact dense paint exceeds the bounded DOM budget.
            reason = "workload unsupported at export: " + str(
                catalog.get("error", "no reason recorded")
            )
            failures.append(f"catalog_browser_render BLOCKED: {reason}")
            _entry(
                "catalog_browser_render",
                verdict="BLOCKED",
                reason=reason,
                threshold=PERFORMANCE_GATES["catalog_browser_render_ratio_max"],
            )
            _entry(
                "native_catalog_browser_render_p95",
                verdict="BLOCKED",
                reason=reason,
                threshold=PERFORMANCE_GATES["browser_complete_render_p95_ms_max"],
            )
        elif catalog_browser.get("status") != "measured":
            failures.append("native_catalog browser measurement is not measured")
            _entry(
                "catalog_browser_measured",
                verdict="FAIL",
                reason="status not measured",
            )
        else:
            paired = catalog_browser.get("legacy_same_scene") or {}
            if paired.get("status") == "unsupported":
                reason = "paired baseline unavailable: " + str(
                    paired.get("error", "no reason recorded")
                )
                failures.append(f"catalog_browser_render BLOCKED: {reason}")
                _entry(
                    "catalog_browser_render",
                    verdict="BLOCKED",
                    reason=reason,
                    threshold=PERFORMANCE_GATES["catalog_browser_render_ratio_max"],
                )
            else:
                in_run_ratio_gate(
                    "catalog_browser_render",
                    "native_catalog.browser.legacy_same_scene."
                    "complete_render_median_ms",
                    "native_catalog.browser.complete_render_median_ms",
                    PERFORMANCE_GATES["catalog_browser_render_ratio_max"],
                )
            maximum_gate(
                "native_catalog_browser_render_p95",
                "native_catalog.browser.complete_render_p95_ms",
                PERFORMANCE_GATES["browser_complete_render_p95_ms_max"],
            )
            interaction_gates("catalog", catalog_browser.get("interaction"))
    return failures, gate_log


def _comparability_checks(before: dict, after: dict) -> tuple[list[dict], list[str]]:
    """One declared comparability policy for compare_results/build_gate_report.

    Every check is recorded with the values it inspected so the sidecar
    carries the full comparison surface — including checks that pass — and
    both entry points apply the identical verdicts.  ``blocking: false``
    checks are documented diagnostics: they inform the comparability scope
    without by themselves invalidating the comparison (the historical
    baseline legitimately ran an older browser engine, for example).
    """
    checks: list[dict] = []
    failures: list[str] = []

    def record(
        check: str,
        verdict: str,
        *,
        failure: str | None = None,
        blocking: bool = True,
        **fields,
    ) -> None:
        checks.append(
            {"check": check, "verdict": verdict, "blocking": blocking, **fields}
        )
        if verdict == "FAIL" and blocking:
            failures.append(failure or f"{check} failed")

    for metric in ("scene_compile", "peak_rss", "ordinary_chart"):
        reason = _measurement_contract_reason(before, after, metric)
        record(
            f"measurement_contract.{metric}",
            "BLOCKED" if reason else "PASS",
            blocking=False,
            scope="metric-specific; unaffected absolute/within-run gates remain evaluatable",
            reason=reason,
            baseline=(before.get("measurement_contracts") or {}).get(metric),
            candidate=(after.get("measurement_contracts") or {}).get(metric),
        )

    before_role = before.get("artifact_role")
    after_role = after.get("artifact_role")
    roles_ok = (before_role, after_role) == ("legacy_baseline", "candidate")
    record(
        "artifact_roles",
        "PASS" if roles_ok else "FAIL",
        failure=(
            "artifact roles are not comparable; expected legacy_baseline -> "
            f"candidate but got {before_role} -> {after_role}"
        ),
    )
    same_schema = (
        before.get("schema_version") == BENCHMARK_SCHEMA_VERSION
        and after.get("schema_version") == BENCHMARK_SCHEMA_VERSION
    )
    record(
        "schema_version",
        "PASS" if same_schema else "FAIL",
        failure=(
            f"schema_version must be {BENCHMARK_SCHEMA_VERSION} for comparable "
            "artifacts"
        ),
    )
    before_point_count = before.get("point_count")
    after_point_count = after.get("point_count")
    same_points = before_point_count == after_point_count
    record(
        "point_count",
        "PASS" if same_points else "FAIL",
        failure=(
            "point_count differs; benchmark workloads are not comparable "
            f"({before_point_count} != {after_point_count})"
        ),
        baseline=before_point_count,
        candidate=after_point_count,
    )
    if same_points:
        positive = (
            isinstance(before_point_count, int)
            and not isinstance(before_point_count, bool)
            and before_point_count > 0
        )
        record(
            "point_count_positive",
            "PASS" if positive else "FAIL",
            failure="point_count must be a positive integer for comparable workloads",
        )
    before_ordinary = before.get("ordinary_chart", {})
    after_ordinary = after.get("ordinary_chart", {})
    before_ordinary_points = (
        before_ordinary.get("point_count")
        if isinstance(before_ordinary, dict)
        else None
    )
    after_ordinary_points = (
        after_ordinary.get("point_count") if isinstance(after_ordinary, dict) else None
    )
    record(
        "ordinary_chart_point_count",
        "PASS" if before_ordinary_points == after_ordinary_points else "FAIL",
        failure=(
            "ordinary_chart.point_count differs; benchmark workloads are not "
            f"comparable ({before_ordinary_points} != {after_ordinary_points})"
        ),
        baseline=before_ordinary_points,
        candidate=after_ordinary_points,
    )
    dirty = bool((after.get("provenance") or {}).get("source", {}).get("tracked_dirty"))
    record(
        "candidate_tracked_clean",
        "FAIL" if dirty else "PASS",
        failure="candidate source provenance is tracked-dirty; regenerate from "
        "a clean commit",
    )
    source_scope = (
        (after.get("provenance") or {}).get("source", {}).get("fingerprint_scope")
    )
    if source_scope is not None:
        scope_matches = source_scope == _SOURCE_FINGERPRINT_SCOPE
        record(
            "candidate_source_scope",
            "PASS" if scope_matches else "BLOCKED",
            candidate=source_scope,
            expected=_SOURCE_FINGERPRINT_SCOPE,
            reason=None
            if scope_matches
            else "stored fingerprint excludes current benchmark dependencies; do not rewrite historical provenance",
        )
        if not scope_matches:
            failures.append(
                "candidate source fingerprint scope is unsupported; regenerate from a clean commit with the current helper included"
            )

    # Python-side environment keys are hard comparability requirements: a
    # mismatch makes the Python measurements incomparable.
    before_environment = before.get("environment") or {}
    after_environment = after.get("environment") or {}
    for key in _COMPARABLE_ENVIRONMENT_KEYS:
        before_value = before_environment.get(key)
        after_value = after_environment.get(key)
        record(
            f"environment.{key}",
            "PASS" if before_value == after_value else "FAIL",
            failure=(
                f"environment.{key} differs; benchmark workloads are not "
                f"comparable ({before_value!r} != {after_value!r})"
            ),
            baseline=before_value,
            candidate=after_value,
        )
    # The browser engine version is recorded but non-blocking: the stored
    # historical baseline legitimately ran an older Chromium.  Within-run
    # pairs share one engine by construction (same browser launch), so a
    # mismatch here scopes the historical Python-vs-browser comparison only.
    before_browser = before_environment.get("browser")
    after_browser = after_environment.get("browser")
    record(
        "environment.browser_engine_version",
        "PASS" if before_browser == after_browser else "WARN",
        blocking=False,
        baseline=before_browser,
        candidate=after_browser,
        scope=(
            "historical-baseline engine drift; within-run paired browser "
            "series always share one engine version"
        ),
    )
    return checks, failures


def compare_results(before: dict, after: dict) -> list[str]:
    """Return one auditable failure for each missed final-performance gate."""
    _checks, failures = _comparability_checks(before, after)
    if failures:
        return failures

    for label, artifact in (("baseline", before), ("candidate", after)):
        try:
            validate_benchmark_artifact(artifact)
        except ValueError as error:
            return [f"{label} artifact schema is invalid: {error}"]

    gate_failures, _gate_log = _evaluate_gates(before, after)
    return gate_failures


def build_gate_report(before: dict, after: dict) -> dict:
    """Recomputable per-gate report: metric, both sides, threshold, verdict.

    The comparability pre-checks and every individual gate are recorded with
    the raw values each verdict was computed from, so the report can be
    regenerated from the two artifacts without trusting this run.
    """
    checks, comparability_failures = _comparability_checks(before, after)

    gate_log: list[dict] = []
    gate_failures: list[str] = []
    if not comparability_failures:
        try:
            validate_benchmark_artifact(before)
            validate_benchmark_artifact(after)
            gate_failures, gate_log = _evaluate_gates(before, after)
        except ValueError as error:
            comparability_failures.append(f"artifact schema invalid: {error}")

    return {
        "baseline_revision": (before.get("provenance") or {})
        .get("source", {})
        .get("git_revision"),
        "baseline_role": before.get("artifact_role"),
        "candidate_revision": (after.get("provenance") or {})
        .get("source", {})
        .get("git_revision"),
        "candidate_fingerprint": (after.get("provenance") or {})
        .get("source", {})
        .get("fingerprint"),
        "comparability": checks,
        "comparability_failures": comparability_failures,
        "failures": comparability_failures + gate_failures,
        "gates": gate_log,
        "verdict": "FAIL" if (comparability_failures or gate_failures) else "PASS",
    }


def _read_only_contiguous(values, dtype=None) -> np.ndarray:
    result = np.ascontiguousarray(values, dtype=dtype)
    result.setflags(write=False)
    return result


def _palette() -> list[str]:
    """Build the fixed 50-color palette (never a per-point Python list)."""
    return [
        f"#{(37 * index + 47) % 256:02x}{(83 * index + 89) % 256:02x}"
        f"{(149 * index + 131) % 256:02x}"
        for index in range(50)
    ]


def _build_marker_columns(point_count: int):
    """Build the one shared synthetic workload both pipelines consume.

    Rows are data-space degrees (RA/Dec) shaped like a real dense star field:
    quantized sizes, a small palette, and few alpha levels, the way real star
    styling bins. This fixed fixture distribution is not a product bucket
    limit: the ordered chunk planner can split workloads with more than 256
    styles. The matched external control projects these exact source rows
    through the native Miller/layout frame; historical primary fixtures use
    a different analytic projection shortcut and are not this RSS control.
    """
    rng = np.random.default_rng(_SEED)
    color_cycle = np.arange(point_count, dtype=np.intp) % 5
    size_cycle = rng.integers(0, 8, point_count)
    alpha_cycle = rng.integers(0, 4, point_count)
    palette = np.asarray(_palette()[:5], dtype="<U7")
    sizes = np.linspace(0.2, 1.5, 8)
    alphas = np.linspace(0.4, 1.0, 4)
    return {
        "x": _read_only_contiguous(rng.uniform(0.0, 360.0, point_count), np.float64),
        "y": _read_only_contiguous(rng.uniform(-89.0, 89.0, point_count), np.float64),
        "sizes": _read_only_contiguous(sizes[size_cycle], np.float64),
        "colors": _read_only_contiguous(palette[color_cycle], "<U7"),
        "alphas": _read_only_contiguous(alphas[alpha_cycle], np.float64),
    }


def _build_marker_metadata(point_count: int):
    """Per-row identity payload matching the shape real star catalogs emit.

    Without identity fields the compiled layer is interaction NONE: no pick
    trace, no spatial-pick entries, and every hover/click gate would measure
    a workload that was never interactive at all.  The fields mirror
    ``BasePlot._object_metadata`` (type/object_id plus a numeric field) so
    the same pick surfaces and hover columns the catalog path exercises are
    measured here too.  Built once per worker before any timed stage — like
    the coordinate columns, it is workload definition, not product cost.
    """
    return [
        {
            "type": "star",
            "object_id": f"syn:{index}",
            "magnitude": 4.5 + (index % 100) * 0.05,
        }
        for index in range(point_count)
    ]


_MILLER_Y_MAX = 1.25 * math.log(math.tan(math.pi / 4.0 + 0.4 * math.radians(89.0)))


def _miller_project(x_deg: np.ndarray, y_deg: np.ndarray):
    """Map data-space degrees through Miller cylindrical math.

    The product path feeds ``canvas.markers`` degrees and projects them with
    the plot's Miller projection; the legacy DrawingCommand path consumes
    already-projected display coordinates.  Applying the same transform here
    keeps both sides on the same logical workload rather than inventing a
    second distribution (the review's matched-fixture requirement).
    """
    x = np.radians(x_deg - 180.0)
    phi = np.radians(np.clip(y_deg, -89.0, 89.0))
    y = 1.25 * np.log(np.tan(math.pi / 4.0 + 0.4 * phi))
    return x, y


def _build_scatter_command(point_count: int):
    from starplot.interactive.commands import DrawingCommand

    columns = _build_marker_columns(point_count)
    x_rad, y_rad = _miller_project(columns["x"], columns["y"])
    return DrawingCommand(
        kind="scatter",
        data={
            "x": _read_only_contiguous(x_rad, np.float64),
            "y": _read_only_contiguous(y_rad, np.float64),
            "sizes": columns["sizes"],
            "colors": columns["colors"],
            "alphas": columns["alphas"],
        },
        style={
            "symbol": "circle",
            "edge_color": "none",
            "edge_width": 0,
        },
        metadata=_build_marker_metadata(point_count),
        zorder=0,
        gid="stars",
        clip_id="plot",
    )


def _renderer_inputs(point_count: int) -> tuple[object, dict, dict]:
    from starplot.interactive.commands import ClipGeometry

    command = _build_scatter_command(point_count)
    projection_info = {
        "x_min": -math.pi,
        "x_max": math.pi,
        "y_min": -_MILLER_Y_MAX,
        "y_max": _MILLER_Y_MAX,
        # Match the geometry contract recorded from a 2:1 Matplotlib map:
        # ten vertical pixels and twenty horizontal pixels surround a
        # 960-by-480 scale-anchored axes inside the 1000-by-500 fixture.
        "axes_bbox": (0.02, 0.02, 0.96, 0.96),
        "plot_kind": "map",
        "clip_geometries": {
            # The Miller map's world boundary is a rectangle; the shared
            # columns are Miller-projected so the clip matches the frame.
            "plot": ClipGeometry(
                kind="polygon",
                points=(
                    (-math.pi, -_MILLER_Y_MAX),
                    (math.pi, -_MILLER_Y_MAX),
                    (math.pi, _MILLER_Y_MAX),
                    (-math.pi, _MILLER_Y_MAX),
                ),
            ),
        },
    }
    style_info = {
        "background_color": "#000000",
        "figure_background_color": "#000000",
        "show_legend": False,
        "resolution": 4096,
        "dpi": 100.0,
        "source_axes_width": 4096.0,
    }
    return command, projection_info, style_info


@contextmanager
def _representative_recorded_plot_cases():
    """Return small real recordings for every public interactive plot family.

    The high-volume benchmark below deliberately keeps its synthetic map
    command: it is the stable workload for payload and browser regression
    gates.  These cases prevent that one workload from silently becoming the
    only exercised plot path.  Each case uses the public Starplot plot API to
    record real scene layers before Scene compilation.
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from ibis import _ as ibis_col

    from starplot import Miller, Observer
    from starplot.interactive import (
        InteractiveGalaxyPlot,
        InteractiveHorizonPlot,
        InteractiveMapPlot,
        InteractiveOpticPlot,
        InteractiveZenithPlot,
    )
    from starplot.models import Refractor

    observer = Observer(
        dt=datetime(2023, 7, 13, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
        lat=33.363484,
        lon=-116.836394,
    )

    map_plot = InteractiveMapPlot(
        projection=Miller(),
        ra_min=60,
        ra_max=120,
        dec_min=-10,
        dec_max=30,
        resolution=512,
    )
    map_plot.stars(where=[ibis_col.magnitude < 5])

    horizon_plot = InteractiveHorizonPlot(
        altitude=(0, 60),
        azimuth=(325, 440),
        observer=observer,
        resolution=512,
    )
    horizon_plot.stars(where=[ibis_col.magnitude < 5])

    zenith_plot = InteractiveZenithPlot(observer=observer, resolution=512)
    zenith_plot.horizon(labels=[])

    optic_plot = InteractiveOpticPlot(
        ra=90.0,
        dec=10.0,
        observer=observer,
        optic=Refractor(
            focal_length=430,
            eyepiece_focal_length=11,
            eyepiece_fov=82,
        ),
        resolution=512,
        raise_on_below_horizon=False,
    )
    optic_plot.info()

    galaxy_plot = InteractiveGalaxyPlot(resolution=512)
    galaxy_plot.stars(where=[ibis_col.magnitude < 5])

    yield (
        ("map", map_plot),
        ("horizon", horizon_plot),
        ("zenith", zenith_plot),
        ("optic", optic_plot),
        ("galaxy", galaxy_plot),
    )


def run_recorded_plot_type_coverage() -> dict[str, object]:
    """Exercise real recording, compilation, and export for all plot types.

    The native-display product path renders through export_scene_html; the
    bounded Plotly Figure subset legitimately refuses these scenes, so
    coverage measures compile plus a real external-mode export instead.
    """
    from starplot.interactive.web_export import (
        DataMode,
        LibraryMode,
        export_scene_html,
    )

    cases: dict[str, dict[str, object]] = {}
    with _representative_recorded_plot_cases() as recorded_cases:
        for name, plot in recorded_cases:
            compilation_started = time.perf_counter()
            scene = plot.compile_scene()
            compilation_seconds = time.perf_counter() - compilation_started
            if not scene.layers:
                raise RuntimeError(f"{name} coverage case compiled no Scene layers")

            export_started = time.perf_counter()
            with tempfile.TemporaryDirectory(prefix="starplot-coverage-") as directory:
                exported = export_scene_html(
                    scene,
                    Path(directory) / "scene.html",
                    data_mode=DataMode.EXTERNAL,
                    library_mode=LibraryMode.DIRECTORY,
                )
                export_seconds = time.perf_counter() - export_started
                # Size must be read while the temporary bundle still exists.
                external_html_bytes = exported.html_path.stat().st_size
                arrow_payload_bytes = sum(
                    len(payload) for payload in exported.layer_bytes.values()
                )
            rendered_primitives = len((scene.native_display or {}).get("nodes", ()))
            if not rendered_primitives:
                raise RuntimeError(f"{name} coverage case compiled no native nodes")

            cases[name] = {
                "plot_kind": scene.projection_info.get("plot_kind") or name,
                "recorded_command_count": len(scene.layers),
                "recorded_command_kinds": sorted(
                    {layer.kind.value for layer in scene.layers}
                ),
                "scene_layer_count": len(scene.layers),
                "rendered_primitive_count": rendered_primitives,
                "external_html_bytes": external_html_bytes,
                "arrow_payload_bytes": arrow_payload_bytes,
                "scene_compile_seconds": compilation_seconds,
                "scene_export_seconds": export_seconds,
            }
    return {"semantics": _PLOT_TYPE_COVERAGE_SEMANTICS, "plot_types": cases}


def _peak_rss_mb() -> float:
    if resource is None:
        return 0.0
    peak = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    divisor = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
    return peak / divisor


def _delivery_contract(
    point_count: int, *, native: bool, delivery: str = "external"
) -> dict:
    return {
        "route": "native-recorded-canvas" if native else "scene-compiler",
        "point_count": point_count,
        "seed": _SEED,
        "identity_fields": ["magnitude", "object_id", "type"],
        "projection": "Miller",
        "style_distribution": "5-colors/8-sizes/4-alphas",
        "viewport": "native-4096-axes" if native else "compiler-1000x500",
        "delivery": delivery,
        "lifecycle": ["input", "record", "compile", "export"]
        if native
        else ["input", "compile", "export"],
    }


def _run_external_control_worker(point_count: int) -> dict:
    """Compiler -> external export ONLY, in its own fresh process.

    No Figure, JSON serialization, provider cache, duplicate Arrow encoding
    or inline export. Projection/layout matches the native source frame, with
    an exact row/style/viewport footprint proof retained after the RSS boundary.
    """
    from starplot.interactive.scene_compiler import SceneCompiler
    from starplot.interactive.web_export import DataMode, LibraryMode, export_scene_html

    command, projection, style, width, height = _matched_external_inputs(point_count)
    started = time.perf_counter()
    scene = SceneCompiler().compile([command], projection, style, width, height, False)
    compile_seconds = time.perf_counter() - started
    stages = {"compile": _peak_rss_mb()}
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="starplot-external-control-") as directory:
        exported = export_scene_html(
            scene,
            Path(directory) / "scene.html",
            data_mode=DataMode.EXTERNAL,
            library_mode=LibraryMode.DIRECTORY,
        )
        export_seconds = time.perf_counter() - started
        arrow_bytes = sum(len(payload) for payload in exported.layer_bytes.values())
        html_bytes = exported.html_path.stat().st_size
    stages["export"] = _peak_rss_mb()
    return {
        "delivery_mode": "external",
        "measurement_contract": _matched_rss_contract(point_count),
        "implementation_route": "direct-scene-compiler-external",
        "logical_footprint": _logical_footprint(scene),
        "peak_rss_mb": stages["export"],
        "stage_peak_rss_mb": stages,
        "scene_compile_seconds": compile_seconds,
        "scene_export_seconds": export_seconds,
        "scene_total_seconds": compile_seconds + export_seconds,
        "arrow_payload_bytes": arrow_bytes,
        "external_html_bytes": html_bytes,
        "scene_hash": exported.scene_hash,
        "point_count": point_count,
    }


def _synthetic_native_plot(point_count: int, *, record: bool = True):
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.styles.elements import MarkerStyle

    plot = InteractiveMapPlot(
        projection=Miller(),
        ra_min=0,
        ra_max=360,
        dec_min=-90,
        dec_max=90,
        resolution=4096,
    )
    if record:
        columns = _build_marker_columns(point_count)
        plot.canvas.markers(
            columns["x"],
            columns["y"],
            MarkerStyle(symbol="circle", stroke=None),
            gid="stars",
            sizes=columns["sizes"],
            colors=columns["colors"],
            opacity_values=columns["alphas"],
            metadata=_build_marker_metadata(point_count),
        )
    return plot


def _matched_external_inputs(point_count: int):
    """Direct compiler input in the actual native Miller/layout pixel frame.

    Use the source projection and layout, not a compiled native scene. This
    includes Starplot's RA orientation, pole bounds, coordinate rounding and
    y inversion; the old analytic shortcut was mirrored and used +/-89 bounds.
    No native marker recording/scene compilation, Figure or provider occurs.
    """
    from starplot.interactive.commands import DrawingCommand

    canvas = _synthetic_native_plot(point_count, record=False).canvas
    composition = canvas.layout.compose(canvas.style, canvas.scale)
    axes = composition.placements["axes"]
    columns = _build_marker_columns(point_count)
    local_x, local_y = canvas._to_display(columns["x"], columns["y"])
    projection = {
        "x_min": axes.x,
        "x_max": axes.x + axes.width,
        "y_min": composition.height - axes.y - axes.height,
        "y_max": composition.height - axes.y,
        "axes_bbox": (
            axes.x / composition.width,
            (composition.height - axes.y - axes.height) / composition.height,
            axes.width / composition.width,
            axes.height / composition.height,
        ),
    }
    command = DrawingCommand(
        kind="scatter",
        gid="stars",
        clip_id=None,
        data={
            "x": local_x + axes.x,
            "y": composition.height - axes.y - local_y,
            "sizes": columns["sizes"],
            "colors": columns["colors"],
            "alphas": columns["alphas"],
        },
        style={
            "source_units": "svg_pixels",
            "symbol": "circle",
            "edge_color": "none",
            "edge_width": 0,
        },
        metadata=_build_marker_metadata(point_count),
    )
    return (
        command,
        projection,
        {"source_axes_width": axes.width},
        composition.width,
        composition.height,
    )


def _matched_rss_contract(point_count: int) -> dict:
    return {
        **_delivery_contract(point_count, native=True),
        "route": "matched-Miller-native-layout-external",
        # RSS spans process input/projection/recording through completed export
        # on both routes; stage timings remain separately named diagnostics.
        "lifecycle": [
            "source_input",
            "geometry_preparation",
            "compile",
            "external_export",
        ],
    }


def _consistent_logical_footprint(samples: list[dict]) -> dict | None:
    proofs = [sample.get("logical_footprint") for sample in samples]
    if not proofs or not isinstance(proofs[0], dict) or not proofs[0].get("sha256"):
        return None
    return proofs[0] if all(proof == proofs[0] for proof in proofs) else None


def _logical_footprint(scene) -> dict:
    """Retain exact row/style/viewport proof independently of RSS numbers."""
    from starplot.interactive.scene import final_scene_coordinates

    layer = next(layer for layer in scene.layers if "object_id" in layer.data.columns)
    x, y = final_scene_coordinates(layer)
    digest = hashlib.sha256()
    for values in (
        x,
        y,
        layer.data["size"],
        layer.data["opacity"],
        layer.data["object_id"],
        layer.data["magnitude"],
        layer.data["type"],
    ):
        digest.update(np.asarray(values).tobytes())
    colors = np.asarray(layer.palette)[layer.data["color_index"]]
    digest.update(colors.tobytes())
    return {
        "sha256": "sha256:" + digest.hexdigest(),
        "point_count": layer.data.row_count,
        "viewport": {
            "reference_width": scene.viewport["reference_width"],
            "reference_height": scene.viewport["reference_height"],
            "data_bounds": dict(scene.viewport["data_bounds"]),
            "target_axes_width": scene.viewport["target_axes_width"],
        },
        "x_range": [float(np.min(x)), float(np.max(x))],
        "y_range": [float(np.min(y)), float(np.max(y))],
    }


def _run_python_worker(point_count: int) -> dict:
    """Run one isolated Scene compilation and Plotly construction sample."""
    from starplot.interactive.arrow_transport import encode_layer_stream
    from starplot.interactive.plotly_adapter import PlotlySceneAdapter
    from starplot.interactive.scene import ViewportRequest
    from starplot.interactive.scene_compiler import SceneCompiler
    from starplot.interactive.scene_manifest import parse_scene_manifest
    from starplot.interactive.scene_provider import SceneProvider
    from starplot.interactive.web_export import LibraryMode, export_scene_html

    command, projection_info, style_info = _renderer_inputs(point_count)

    stage_peak_rss_mb: dict[str, float] = {}
    preparation_started = time.perf_counter()
    scene = SceneCompiler().compile(
        [command],
        projection_info,
        style_info,
        1000,
        500,
        False,
    )
    preparation_seconds = time.perf_counter() - preparation_started
    stage_peak_rss_mb["compile"] = _peak_rss_mb()

    construction_started = time.perf_counter()
    figure = PlotlySceneAdapter().render(scene)
    plotly_seconds = time.perf_counter() - construction_started
    stage_peak_rss_mb["figure"] = _peak_rss_mb()
    arrow_payload_bytes = sum(len(encode_layer_stream(layer)) for layer in scene.layers)
    export_started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="starplot-scene-benchmark-") as directory:
        output = Path(directory) / "scene.html"
        exported = export_scene_html(scene, output, library_mode=LibraryMode.DIRECTORY)
        external_html_bytes = output.stat().st_size
        export_seconds = time.perf_counter() - export_started
        stage_peak_rss_mb["export"] = _peak_rss_mb()
        provider_started = time.perf_counter()
        provider = SceneProvider(
            parse_scene_manifest(exported.manifest_bytes),
            exported.manifest_bytes,
            exported.layer_bytes,
        )
        request = ViewportRequest(
            x_min=-math.pi / 2,
            x_max=math.pi / 2,
            y_min=-math.pi / 4,
            y_max=math.pi / 4,
            pixel_width=1000,
            pixel_height=500,
            lod=1,
        )
        provider.layer(scene.layers[0].id, request)  # populate the dynamic cache
        viewport_warm_ms = []
        for _ in range(5):
            started = time.perf_counter()
            provider.layer(scene.layers[0].id, request).body_bytes()
            viewport_warm_ms.append((time.perf_counter() - started) * 1000.0)
        provider_seconds = time.perf_counter() - provider_started
        stage_peak_rss_mb["provider"] = _peak_rss_mb()
    serialize_started = time.perf_counter()
    payload_bytes = len(figure.to_json().encode("utf-8"))
    serialize_seconds = time.perf_counter() - serialize_started
    stage_peak_rss_mb["serialize"] = _peak_rss_mb()
    # Combined legacy diagnostic only: Figure, provider cache and JSON are
    # included in this high-water mark. It is not comparable to native
    # compile/external-export RSS; the isolated matched control is that gate's
    # denominator. Keep this boundary for historical diagnostic continuity.
    peak_rss_mb = stage_peak_rss_mb["serialize"]
    return {
        # Task 13 will migrate the persisted artifact schema. Keep these old
        # aggregate key names until then so pre-Arrow result readers survive.
        "legacy_renderer_preparation_seconds": preparation_seconds,
        "legacy_renderer_total_seconds": preparation_seconds + plotly_seconds,
        # Delivery lifecycle total: every stage this process performed, so the
        # reported total covers the same work the peak RSS boundary does.
        "legacy_delivery_total_seconds": (
            preparation_seconds
            + plotly_seconds
            + export_seconds
            + provider_seconds
            + serialize_seconds
        ),
        "payload_bytes": payload_bytes,
        "arrow_payload_bytes": arrow_payload_bytes,
        "external_html_bytes": external_html_bytes,
        "peak_rss_mb": peak_rss_mb,
        "plotly_construction_seconds": plotly_seconds,
        "point_count": point_count,
        "stage_peak_rss_mb": stage_peak_rss_mb,
        "viewport_warm_ms": viewport_warm_ms,
    }


def _run_python_repeat(point_count: int, timeout_seconds: float) -> dict:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--python-worker",
        "--points",
        str(point_count),
    ]
    env = os.environ.copy()
    src_path = str(_REPOSITORY_ROOT / "src")
    existing_pythonpath = env.get("PYTHONPATH", "")
    if existing_pythonpath:
        env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pythonpath}"
    else:
        env["PYTHONPATH"] = src_path
    try:
        completed = subprocess.run(
            command,
            cwd=_REPOSITORY_ROOT,
            capture_output=True,
            check=True,
            text=True,
            timeout=timeout_seconds,
            env=env,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"Python benchmark repeat timed out after {timeout_seconds} seconds"
        ) from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "no worker output").strip()
        raise RuntimeError(f"Python benchmark repeat failed: {detail}") from error
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"Python benchmark worker returned invalid JSON: {completed.stdout!r}"
        ) from error


def _run_native_worker(point_count: int, delivery: str = "external") -> dict:
    """Time the native-display product path: record -> compile -> export.

    Drives a real InteractiveMapPlot canvas so the measured pipeline is the
    shipped one (typed marker batches, native leaf scene, Arrow transport,
    HTML assembly) rather than the legacy SceneCompiler shortcut.

    ``delivery`` selects the single delivery mode this process exports.  Each
    mode runs in its own subprocess so peak RSS covers exactly the lifecycle
    the reported ``scene_total_seconds`` sums — an inline export must never
    inflate the external-mode peak while escaping the external-mode total.
    """
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.interactive.web_export import (
        DataMode,
        LibraryMode,
        export_scene_html,
    )
    from starplot.styles.elements import MarkerStyle

    if delivery not in ("external", "inline"):
        raise ValueError(f"delivery must be external or inline, got {delivery!r}")

    plot = InteractiveMapPlot(
        projection=Miller(),
        ra_min=0,
        ra_max=360,
        dec_min=-90,
        dec_max=90,
        resolution=4096,
    )
    columns = _build_marker_columns(point_count)
    metadata = _build_marker_metadata(point_count)

    stage_peak_rss_mb: dict[str, float] = {}
    record_started = time.perf_counter()
    plot.canvas.markers(
        columns["x"],
        columns["y"],
        MarkerStyle(symbol="circle", stroke=None),
        gid="stars",
        sizes=columns["sizes"],
        colors=columns["colors"],
        opacity_values=columns["alphas"],
        metadata=metadata,
    )
    record_seconds = time.perf_counter() - record_started
    stage_peak_rss_mb["record"] = _peak_rss_mb()

    compile_started = time.perf_counter()
    scene = plot.compile_scene()
    compile_seconds = time.perf_counter() - compile_started
    stage_peak_rss_mb["compile"] = _peak_rss_mb()

    export_started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="starplot-native-bench-") as directory:
        directory = Path(directory)
        if delivery == "external":
            exported = export_scene_html(
                scene,
                directory / "scene.html",
                data_mode=DataMode.EXTERNAL,
                library_mode=LibraryMode.DIRECTORY,
            )
            export_seconds = time.perf_counter() - export_started
            external_html_bytes = exported.html_path.stat().st_size
            arrow_payload_bytes = sum(
                len(payload) for payload in exported.layer_bytes.values()
            )
            bundle_total_bytes = sum(
                path.stat().st_size for path in directory.rglob("*") if path.is_file()
            )
            inline_html_bytes = None
        else:
            inline = export_scene_html(
                scene,
                directory / "inline.html",
                data_mode=DataMode.INLINE,
                library_mode=LibraryMode.INLINE,
            )
            export_seconds = time.perf_counter() - export_started
            inline_html_bytes = inline.html_path.stat().st_size
            external_html_bytes = None
            arrow_payload_bytes = None
            bundle_total_bytes = None
    stage_peak_rss_mb["export"] = _peak_rss_mb()
    result = {
        "delivery_mode": delivery,
        "measurement_contract": _matched_rss_contract(point_count)
        if delivery == "external"
        else _delivery_contract(point_count, native=True, delivery=delivery),
        "implementation_route": "recorded-canvas-native-external"
        if delivery == "external"
        else "recorded-canvas-native-inline",
        "logical_footprint": _logical_footprint(scene),
        "peak_rss_mb": stage_peak_rss_mb["export"],
        "point_count": point_count,
        "scene_compile_seconds": compile_seconds,
        "scene_export_seconds": export_seconds,
        "scene_record_seconds": record_seconds,
        "scene_total_seconds": record_seconds + compile_seconds + export_seconds,
        "stage_peak_rss_mb": stage_peak_rss_mb,
    }
    # Per-mode payload fields are absent on the other mode so the artifact
    # records "not this lifecycle" instead of a fabricated zero.
    if external_html_bytes is not None:
        result["external_html_bytes"] = external_html_bytes
        result["arrow_payload_bytes"] = arrow_payload_bytes
        result["bundle_total_bytes"] = bundle_total_bytes
    if inline_html_bytes is not None:
        result["inline_html_bytes"] = inline_html_bytes
    return result


def _legacy_plotly_script(scene_html: str, fixture: str) -> str:
    """Use the export's exact pinned Plotly library with the old load order."""
    match = re.search(
        r'<script src="[^"]*plotly[^"]*"[^>]* integrity="[^"]+"[^>]*></script>',
        scene_html,
    )
    if match is None:
        raise RuntimeError(f"{fixture} fixture is missing its pinned Plotly library")
    # The directory exporter defers its classic scripts and starts rendering
    # after DOMContentLoaded. A Figure's inline Plotly.newPlot still executes
    # while parsing the body, so its pinned library must load synchronously,
    # exactly as before the directory startup optimization.
    return match.group(0).replace(" defer></script>", "></script>")


def _run_catalog_worker(catalog_output: Path | None = None) -> dict:
    """Time the real dense-catalog workload through the product path.

    The synthetic marker workload proves the pipeline scales; this sample
    measures the shipped dense example's actual data volume — BIG_SKY stars
    filtered to magnitude < 11, labels off, with the example's opacity split
    (the same workload as ``examples/map_milky_way_stars.py``, ~1M rows) —
    through record, compile, and external Arrow export.
    """
    from ibis import _ as ibis_col

    from starplot import Miller
    from starplot.data.catalogs import BIG_SKY
    from starplot.interactive import InteractiveMapPlot

    plot = InteractiveMapPlot(
        projection=Miller(),
        ra_min=0,
        ra_max=360,
        dec_min=-90,
        dec_max=90,
        resolution=4096,
    )
    stage_peak_rss_mb: dict[str, float] = {}
    record_started = time.perf_counter()
    plot.stars(
        where=[ibis_col.magnitude < 11],
        where_labels=False,
        opacity_fn=lambda s: 0.9 if s.magnitude < 9 else 0.6,
        catalog=BIG_SKY,
        style__marker__stroke="#fff",
    )
    record_seconds = time.perf_counter() - record_started
    stage_peak_rss_mb["record"] = _peak_rss_mb()

    compile_started = time.perf_counter()
    scene = plot.compile_scene()
    compile_seconds = time.perf_counter() - compile_started
    stage_peak_rss_mb["compile"] = _peak_rss_mb()

    export_started = time.perf_counter()
    try:
        result = _export_catalog_fixture(
            scene, record_seconds, compile_seconds, export_started, catalog_output
        )
    except NotImplementedError as error:
        # Order-exact dense paint may legitimately exceed the bounded DOM
        # budget on a stroked/translucent catalog scene.  Report the refusal
        # instead of dying so the artifact records "comparison unavailable"
        # rather than pretending the workload was measured.
        stage_peak_rss_mb["export"] = _peak_rss_mb()
        return {
            "arrow_payload_bytes": 0,
            "catalog": "BIG_SKY",
            "error": str(error),
            "external_html_bytes": 0,
            "peak_rss_mb": stage_peak_rss_mb["export"],
            "row_count": sum(int(layer.data.row_count) for layer in scene.layers),
            "scene_compile_seconds": compile_seconds,
            "scene_export_seconds": time.perf_counter() - export_started,
            "scene_hash": "unsupported",
            "scene_record_seconds": record_seconds,
            "scene_total_seconds": record_seconds
            + compile_seconds
            + (time.perf_counter() - export_started),
            "stage_peak_rss_mb": stage_peak_rss_mb,
            "status": "unsupported",
        }
    # The product lifecycle boundary: peak RSS stops at the end of export so
    # it covers exactly the stages scene_total_seconds sums.  The paired
    # baseline figure render is ancillary evidence work, reported separately.
    result["stage_peak_rss_mb"] = stage_peak_rss_mb
    if catalog_output is not None:
        # Oracle persistence is evidence work after the measured product
        # lifecycle. Never inflate export RSS/time with the extra fixture.
        _write_source_oracle(scene, Path(catalog_output), _source_batches(plot.canvas))
    return result


def _export_catalog_fixture(
    scene, record_seconds, compile_seconds, export_started, catalog_output
):
    from starplot.interactive.web_export import (
        DataMode,
        LibraryMode,
        export_scene_html,
    )

    paired_render_peak_rss_mb = None
    if catalog_output is not None:
        directory = Path(catalog_output)
        directory.mkdir(parents=True, exist_ok=True)
        exported = export_scene_html(
            scene,
            directory / "scene.html",
            data_mode=DataMode.EXTERNAL,
            library_mode=LibraryMode.DIRECTORY,
        )
        export_seconds = time.perf_counter() - export_started
        external_html_bytes = exported.html_path.stat().st_size
        arrow_payload_bytes = sum(
            len(payload) for payload in exported.layer_bytes.values()
        )
        scene_hash = exported.scene_hash
        # Lifecycle boundary: product peak RSS is sampled here so the paired
        # baseline render below cannot inflate the gated memory figure.
        export_peak_rss_mb = _peak_rss_mb()
        # Paired baseline for the real catalog workload: the same compiled
        # Scene rendered by the legacy Plotly adapter, sharing the export's
        # pinned Plotly library - a like-for-like browser control.  The
        # native-display scene exceeds the Figure subset whenever an
        # unclipped primitive or leaf-plane batch exists, so the baseline
        # is best-effort and its refusal is recorded for the gate rather
        # than reported as an export failure.
        from starplot.interactive.plotly_adapter import PlotlySceneAdapter

        scene_html = exported.html_path.read_text(encoding="utf-8")
        legacy_script = _legacy_plotly_script(scene_html, "catalog")
        legacy_status = {"status": "measured"}
        try:
            figure_html = (
                PlotlySceneAdapter()
                .render(scene)
                .to_html(include_plotlyjs=False, full_html=True)
            )
            if "</head>" not in figure_html:
                raise RuntimeError("catalog legacy fixture has no HTML head")
        except NotImplementedError as error:
            legacy_status = {"status": "unsupported", "error": str(error)}
        else:
            (directory / "legacy.html").write_text(
                figure_html.replace("</head>", f"{legacy_script}</head>", 1),
                encoding="utf-8",
            )
        (directory / "legacy_status.json").write_text(
            json.dumps(legacy_status), encoding="utf-8"
        )
        paired_render_peak_rss_mb = _peak_rss_mb()
    else:
        with tempfile.TemporaryDirectory(prefix="starplot-catalog-bench-") as directory:
            exported = export_scene_html(
                scene,
                Path(directory) / "scene.html",
                data_mode=DataMode.EXTERNAL,
                library_mode=LibraryMode.DIRECTORY,
            )
            export_seconds = time.perf_counter() - export_started
            external_html_bytes = exported.html_path.stat().st_size
            arrow_payload_bytes = sum(
                len(payload) for payload in exported.layer_bytes.values()
            )
        scene_hash = exported.scene_hash
        export_peak_rss_mb = _peak_rss_mb()
    return {
        "arrow_payload_bytes": arrow_payload_bytes,
        "catalog": "BIG_SKY",
        "external_html_bytes": external_html_bytes,
        "paired_render_peak_rss_mb": paired_render_peak_rss_mb,
        "peak_rss_mb": export_peak_rss_mb,
        "row_count": sum(int(layer.data.row_count) for layer in scene.layers),
        "scene_compile_seconds": compile_seconds,
        "scene_export_seconds": export_seconds,
        "scene_hash": scene_hash,
        "scene_record_seconds": record_seconds,
        "scene_total_seconds": record_seconds + compile_seconds + export_seconds,
        "status": "measured",
    }


def _run_native_fixture_worker(point_count: int, output_directory: Path) -> dict:
    """Export the native-path browser fixture in a disposable process."""
    from starplot import Miller
    from starplot.interactive import InteractiveMapPlot
    from starplot.interactive.plotly_adapter import PlotlySceneAdapter
    from starplot.interactive.web_export import (
        DataMode,
        LibraryMode,
        export_scene_html,
    )
    from starplot.styles.elements import MarkerStyle

    plot = InteractiveMapPlot(
        projection=Miller(),
        ra_min=0,
        ra_max=360,
        dec_min=-90,
        dec_max=90,
        resolution=4096,
    )
    columns = _build_marker_columns(point_count)
    plot.canvas.markers(
        columns["x"],
        columns["y"],
        MarkerStyle(symbol="circle", stroke=None),
        gid="stars",
        sizes=columns["sizes"],
        colors=columns["colors"],
        opacity_values=columns["alphas"],
        metadata=_build_marker_metadata(point_count),
    )
    scene = plot.compile_scene()
    exported = export_scene_html(
        scene,
        output_directory / "native.html",
        data_mode=DataMode.EXTERNAL,
        library_mode=LibraryMode.DIRECTORY,
    )
    # Paired baseline for this route: the SAME compiled native scene rendered
    # by the Figure adapter, served with the export's pinned Plotly library.
    # Identical scene hash, viewport geometry and style distribution — unlike
    # the primary fixture's legacy page, which is a different 1000x500 scene.
    # When the scene exceeds the Figure subset the refusal is recorded as the
    # honest comparison boundary instead of substituting another workload.
    scene_html = exported.html_path.read_text(encoding="utf-8")
    legacy_script = _legacy_plotly_script(scene_html, "native")
    legacy_status = {"status": "measured"}
    try:
        figure_html = (
            PlotlySceneAdapter()
            .render(scene)
            .to_html(include_plotlyjs=False, full_html=True)
        )
        if "</head>" not in figure_html:
            raise RuntimeError("native legacy fixture has no HTML head")
    except NotImplementedError as error:
        legacy_status = {"status": "unsupported", "error": str(error)}
    else:
        (output_directory / "legacy.html").write_text(
            figure_html.replace("</head>", f"{legacy_script}</head>", 1),
            encoding="utf-8",
        )
    (output_directory / "legacy_status.json").write_text(
        json.dumps(legacy_status), encoding="utf-8"
    )
    _write_source_oracle(scene, output_directory, _source_batches(plot.canvas))
    return {
        "arrow_payload_bytes": sum(
            len(payload) for payload in exported.layer_bytes.values()
        ),
        "legacy_status": legacy_status,
        "scene_hash": exported.scene_hash,
    }


def _subprocess_env() -> dict:
    env = os.environ.copy()
    src_path = str(_REPOSITORY_ROOT / "src")
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{src_path}{os.pathsep}{existing_pythonpath}"
        if existing_pythonpath
        else src_path
    )
    return env


def _run_subprocess_json(
    command: list[str], timeout_seconds: float, label: str
) -> dict:
    try:
        completed = subprocess.run(
            command,
            cwd=_REPOSITORY_ROOT,
            capture_output=True,
            check=True,
            text=True,
            timeout=timeout_seconds,
            env=_subprocess_env(),
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"{label} timed out after {timeout_seconds} seconds"
        ) from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "no worker output").strip()
        raise RuntimeError(f"{label} failed: {detail}") from error
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"{label} returned invalid JSON: {completed.stdout!r}"
        ) from error


def _run_native_repeat(
    point_count: int, timeout_seconds: float, delivery: str = "external"
) -> dict:
    return _run_subprocess_json(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--native-worker",
            "--delivery",
            delivery,
            "--points",
            str(point_count),
        ],
        timeout_seconds,
        f"Native benchmark {delivery} repeat",
    )


def _run_catalog_sample(
    timeout_seconds: float, catalog_output: Path | None = None
) -> dict:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--catalog-worker",
    ]
    if catalog_output is not None:
        command += ["--catalog-output", str(catalog_output)]
    return _run_subprocess_json(
        command,
        timeout_seconds,
        "Catalog benchmark sample",
    )


def _run_catalog_samples(
    repeats: int, timeout_seconds: float, fixture_directory: Path
) -> list[dict]:
    """Repeat the real catalog workload in isolated subprocesses.

    The last repeat persists its export bundle into ``fixture_directory``
    so the same catalog scene can feed browser and interaction
    measurements - every repeat still reports the full staged timings.
    """
    measured: list[dict] = []
    for iteration in range(1, repeats + 1):
        output = fixture_directory if iteration == repeats else None
        result = _run_catalog_sample(timeout_seconds, output)
        measured.append(result)
        print(
            f"Catalog repeat {iteration}/{repeats}: complete "
            f"({result['scene_total_seconds']:.3f} s, "
            f"{result['row_count']} rows, "
            f"{result['peak_rss_mb']:.3f} MiB peak RSS)",
            flush=True,
        )
    return measured


def _run_catalog_browser(fixture_directory: Path, repeats: int) -> dict:
    """Measure the real catalog page (native + paired legacy) plus
    stratified interaction latency over the supported HTTP server."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"status": "playwright_not_installed"}

    scene_html = fixture_directory / "scene.html"
    legacy_html = fixture_directory / "legacy.html"
    if not scene_html.exists():
        return {
            "status": "fixture_missing",
            "error": f"{scene_html} not produced",
        }
    # The paired Figure-subset baseline is best-effort: the catalog scene
    # can exceed the proven viewport subset, and legacy_status.json then
    # carries the adapter's refusal instead of a page.  The native page
    # is still measured on its own.
    legacy_reason = None
    if not legacy_html.exists():
        status_path = fixture_directory / "legacy_status.json"
        try:
            legacy_reason = json.loads(status_path.read_text()).get("error")
        except (OSError, json.JSONDecodeError):
            legacy_reason = "legacy baseline was not produced"

    import http.server
    import threading
    from functools import partial as _partial

    class _CatalogServer(http.server.ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = _CatalogServer(
        ("127.0.0.1", 0),
        _partial(
            http.server.SimpleHTTPRequestHandler, directory=str(fixture_directory)
        ),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    native_url = f"http://127.0.0.1:{port}/scene.html"
    legacy_url = f"http://127.0.0.1:{port}/legacy.html"

    native_warm: list[float] = []
    legacy_warm: list[float] = []
    native_cold: list[float] = []
    legacy_cold: list[float] = []
    heap: list[float] = []
    interaction_samples: list[dict] = []
    cold_pages = [("native catalog", native_url, native_cold)]
    warm_pages = [("native catalog", native_url, native_warm)]
    if legacy_reason is None:
        cold_pages.append(("legacy catalog", legacy_url, legacy_cold))
        warm_pages.append(("legacy catalog", legacy_url, legacy_warm))
    try:
        with sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                version = browser.version
                for cold_index in range(_BROWSER_COLD_SAMPLES):
                    for name, url, series in cold_pages:
                        context = browser.new_context(
                            viewport={"width": 1000, "height": 500}
                        )
                        try:
                            page = context.new_page()
                            try:
                                sample = _measure_browser_page(
                                    page, url, _BROWSER_TIMEOUT_MS
                                )
                            finally:
                                page.close()
                            series.append(sample["elapsed_ms"])
                            print(
                                f"Browser {name} cold "
                                f"{cold_index + 1}/{_BROWSER_COLD_SAMPLES}: "
                                f"{sample['elapsed_ms']:.3f} ms",
                                flush=True,
                            )
                        finally:
                            context.close()
                context = browser.new_context(viewport={"width": 1000, "height": 500})
                try:
                    for iteration in range(1, repeats + 1):
                        for name, url, series in warm_pages:
                            page = context.new_page()
                            try:
                                sample = _measure_browser_page(
                                    page, url, _BROWSER_TIMEOUT_MS
                                )
                            finally:
                                page.close()
                            series.append(sample["elapsed_ms"])
                            if name == "native catalog" and isinstance(
                                sample.get("js_heap_bytes"), (int, float)
                            ):
                                heap.append(float(sample["js_heap_bytes"]))
                    for iteration in range(1, repeats + 1):
                        page = context.new_page()
                        try:
                            interaction_samples.append(
                                _measure_interaction(
                                    page,
                                    native_url,
                                    _BROWSER_TIMEOUT_MS,
                                    _load_source_oracle(fixture_directory),
                                )
                            )
                        finally:
                            page.close()
                        print(
                            f"Catalog interaction {iteration}/{repeats}: "
                            f"grid warm "
                            f"{interaction_samples[-1]['grid_warm_ms']} ms",
                            flush=True,
                        )
                finally:
                    context.close()
            finally:
                browser.close()
    except Exception as error:  # noqa: BLE001 - measurement failure must not kill the run
        return {
            "status": "measurement_failed",
            "error": f"{type(error).__name__}: {error}",
        }
    finally:
        server.shutdown()
        server.server_close()

    return {
        "cold_start_ms": native_cold[0],
        "cold_start_median_ms": percentile(native_cold, 50),
        "cold_start_p95_ms": percentile(native_cold, 95),
        "complete_render_median_ms": percentile(native_warm, 50),
        "complete_render_p95_ms": percentile(native_warm, 95),
        "engine": "chromium",
        "engine_version": version,
        "interaction": _summarize_interaction(interaction_samples),
        "js_heap_median_bytes": percentile(heap, 50) if heap else None,
        "legacy_same_scene": (
            {
                "complete_render_median_ms": percentile(legacy_warm, 50),
                "complete_render_p95_ms": percentile(legacy_warm, 95),
                "cold_start_ms": legacy_cold[0],
                "cold_start_median_ms": percentile(legacy_cold, 50),
                "cold_start_p95_ms": percentile(legacy_cold, 95),
                "raw_cold_repeats_ms": list(legacy_cold),
                "raw_warm_repeats_ms": list(legacy_warm),
            }
            if legacy_reason is None
            else {"status": "unsupported", "error": legacy_reason}
        ),
        "raw_cold_repeats_ms": list(native_cold),
        "raw_warm_repeats_ms": list(native_warm),
        "raw_interaction_samples": interaction_samples,
        "source_kind": "native-catalog-external-arrow-http",
        "status": "measured",
    }


def _export_native_browser_fixture(
    point_count: int,
    output_directory: Path,
    timeout_seconds: float = _DEFAULT_REPEAT_TIMEOUT_SECONDS,
) -> dict:
    return _run_subprocess_json(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--native-fixture-worker",
            "--browser-fixture-output",
            str(output_directory),
            "--points",
            str(point_count),
        ],
        timeout_seconds,
        "Native browser fixture export",
    )


def _run_browser_fixture_worker(point_count: int, output_directory: Path) -> dict:
    """Export the paired browser fixtures in a disposable Python process."""
    from starplot.interactive.plotly_adapter import PlotlySceneAdapter
    from starplot.interactive.scene_compiler import SceneCompiler
    from starplot.interactive.web_export import (
        DataMode,
        LibraryMode,
        export_scene_html,
    )

    command, projection_info, style_info = _renderer_inputs(point_count)
    scene = SceneCompiler().compile(
        [command], projection_info, style_info, 1000, 500, False
    )
    exported = export_scene_html(
        scene,
        output_directory / "scene.html",
        data_mode=DataMode.EXTERNAL,
        library_mode=LibraryMode.DIRECTORY,
    )
    # This legacy page uses the exact same Scene and local Plotly library as
    # the Arrow page. It is only a like-for-like browser baseline, never a
    # public delivery mode.
    scene_html = exported.html_path.read_text(encoding="utf-8")
    legacy_script = _legacy_plotly_script(scene_html, "external")
    figure_html = (
        PlotlySceneAdapter()
        .render(scene)
        .to_html(
            include_plotlyjs=False,
            full_html=True,
        )
    )
    if "</head>" not in figure_html:
        raise RuntimeError("legacy Plotly fixture has no HTML head")
    (output_directory / "legacy.html").write_text(
        figure_html.replace("</head>", f"{legacy_script}</head>", 1),
        encoding="utf-8",
    )
    return {
        "arrow_payload_bytes": sum(
            len(value) for value in exported.layer_bytes.values()
        ),
        "scene_hash": exported.scene_hash,
    }


def _export_browser_fixture(
    point_count: int,
    output_directory: Path,
    timeout_seconds: float = _DEFAULT_REPEAT_TIMEOUT_SECONDS,
) -> dict:
    """Run fixture compilation/export to completion outside this process."""
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--browser-fixture-worker",
        "--browser-fixture-output",
        str(output_directory),
        "--points",
        str(point_count),
    ]
    env = os.environ.copy()
    src_path = str(_REPOSITORY_ROOT / "src")
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{src_path}{os.pathsep}{existing_pythonpath}"
        if existing_pythonpath
        else src_path
    )
    try:
        completed = subprocess.run(
            command,
            cwd=_REPOSITORY_ROOT,
            capture_output=True,
            check=True,
            text=True,
            timeout=timeout_seconds,
            env=env,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"Browser fixture worker timed out after {timeout_seconds} seconds"
        ) from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "no worker output").strip()
        raise RuntimeError(f"Browser fixture worker failed: {detail}") from error
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"Browser fixture worker returned invalid JSON: {completed.stdout!r}"
        ) from error


def _package_version(distribution: str) -> str:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _host_fingerprint() -> str:
    """Hash stable host traits without recording a private hostname."""
    traits = {
        "cpu": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "machine": platform.machine(),
        "node": platform.node(),
        "os": platform.platform(),
    }
    encoded = json.dumps(traits, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


def _environment(browser_result: dict) -> dict[str, object]:
    from starplot import __version__ as source_starplot_version

    browser = " ".join(
        value
        for value in (
            str(browser_result.get("engine", "unavailable")),
            str(browser_result.get("engine_version", "unknown")),
        )
        if value
    )
    return {
        "browser": browser,
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "cpu": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "host_fingerprint": _host_fingerprint(),
        "machine": platform.machine(),
        "numpy": np.__version__,
        "os": platform.platform(),
        "playwright": _package_version("playwright"),
        "plotly": _package_version("plotly"),
        "pyarrow": _package_version("pyarrow"),
        "python": platform.python_version(),
        "shapely": _package_version("shapely"),
        "starplot": source_starplot_version,
    }


def _system_chrome_executable() -> Path | None:
    candidates = (
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
    )
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def _launch_browser(playwright):
    """Launch bundled Chromium, falling back to an already-installed browser."""
    try:
        return playwright.chromium.launch(headless=True)
    except Exception:
        executable = _system_chrome_executable()
        if executable is None:
            raise
        return playwright.chromium.launch(
            executable_path=str(executable),
            headless=True,
        )


def _measure_browser_page(page, uri: str, timeout_ms: int) -> dict:
    """Measure in-page navigation through the product's final-paint contract.

    The returned value is a dict tied to the page's own clock and navigation
    timing: ``elapsed_ms`` is the product render-paint completion,
    ``completion_signal`` records whether the Starplot product promise or the
    Plotly fallback produced the sample, and ``navigation_timings`` holds the
    ``PerformanceNavigationTiming`` entries available at completion.
    """
    page.add_init_script(_PLOTLY_COMPLETION_INIT_SCRIPT)
    page.goto(uri, wait_until="load", timeout=timeout_ms)
    page.wait_for_function(
        """() => {
          const state = window.__starplotBenchmark;
          if (state === undefined || state === null) return false;
          if (state.starplotCalls > 0) {
            return state.starplotCompletedAt !== null;
          }
          return state.completionSignal === "plotly-fallback";
        }""",
        timeout=timeout_ms,
    )
    sample = page.evaluate(
        """() => {
          const state = window.__starplotBenchmark;
          return {
            completion_signal: state.completionSignal,
            elapsed_ms: state.starplotCompletedAt ?? state.completedAt,
            navigation_timings: state.navigationTimings || [],
            js_heap_bytes: (performance.memory
              ? performance.memory.usedJSHeapSize : null)
          };
        }"""
    )
    if not isinstance(sample, dict):
        raise TypeError("browser did not return a completion sample")
    completion_signal = sample.get("completion_signal")
    if completion_signal not in _BROWSER_COMPLETION_SIGNALS:
        raise RuntimeError(
            f"browser reported unknown completion signal: {completion_signal!r}"
        )
    elapsed_ms = sample.get("elapsed_ms")
    if (
        isinstance(elapsed_ms, bool)
        or not isinstance(elapsed_ms, int | float)
        or not math.isfinite(elapsed_ms)
        or elapsed_ms < 0
    ):
        raise RuntimeError("browser did not report a finite completion timestamp")
    navigation = sample.get("navigation_timings")
    if (
        not isinstance(navigation, list)
        or not navigation
        or not all(
            isinstance(entry, dict)
            and all(
                math.isfinite(entry.get(field, float("nan")))
                for field in (
                    "startTime",
                    "duration",
                    "domComplete",
                    "loadEventEnd",
                    "responseEnd",
                )
            )
            for entry in navigation
        )
    ):
        raise RuntimeError("browser did not report finite PerformanceNavigationTiming")
    first_navigation = navigation[0]
    if elapsed_ms < first_navigation.get("loadEventEnd", 0):
        raise RuntimeError(
            "product completion timestamp precedes the navigation load event"
        )
    sample["elapsed_ms"] = float(elapsed_ms)
    # Chrome exposes usedJSHeapSize; non-Chromium engines legitimately report
    # null, which aggregates as absent rather than falsy-zero.
    return sample


def _source_identity_match(expected: dict | None, event: dict | None) -> bool | None:
    if expected is None or event is None:
        return None
    if (
        type(event.get("sourceRow")) is not int
        or event.get("layerId") != expected["layerId"]
        or event.get("sourceRow") != expected["sourceRow"]
    ):
        return False
    coordinates = expected.get("transport_xy", expected)
    for coordinate in ("x", "y"):
        value = event.get(coordinate)
        if type(value) not in (int, float) or not math.isclose(
            value, coordinates[coordinate], rel_tol=0, abs_tol=1e-7
        ):
            return False
    actual = event.get("customdata")
    wanted = expected["customdata"]
    if not isinstance(actual, list) or len(actual) != len(wanted):
        return False

    def metadata_value(a, b):
        # Skytools transports the missing-value flags as a struct. Python
        # dictionary equality alone aliases integers with JSON booleans.
        if isinstance(b, dict):
            return isinstance(a, dict) and a.keys() == b.keys() and all(
                metadata_value(a[key], b[key]) for key in b
            )
        return (type(a) is bool) == (type(b) is bool) and (
            a == b
            or (
                isinstance(a, (int, float))
                and isinstance(b, (int, float))
                and math.isclose(a, b, rel_tol=1e-7, abs_tol=1e-7)
            )
        )

    return all(metadata_value(a, b) for a, b in zip(actual, wanted))


def _source_oracle_pick(
    oracle: list[dict], geometry: dict, pointer: list[float]
) -> dict | None:
    """Brute-force independent pre-transport rows; no production grid membership."""
    px, py = (pointer[i] - geometry["offset"][i] for i in (0, 1))
    for layer in reversed(oracle):
        bounds = layer.get("clip_bounds")
        if bounds:
            data_x = (px - geometry["x"][0]) / geometry["x"][1]
            data_y = (py - geometry["y"][0]) / geometry["y"][1]
            if not (
                bounds["x_min"] <= data_x <= bounds["x_max"]
                and bounds["y_min"] <= data_y <= bounds["y_max"]
            ):
                continue
        dx = geometry["x"][0] + geometry["x"][1] * layer["x"] - px
        dy = geometry["y"][0] + geometry["y"][1] * layer["y"] - py
        radius = (layer["size"] + layer["stroke_width"]) / 2 + 1
        distance = dx * dx + dy * dy
        covered = (
            (np.abs(dx) <= radius) & (np.abs(dy) <= radius)
            if layer["symbol"] == "square"
            else distance <= radius * radius
        )
        valid = covered & np.isfinite(distance) & (layer["size"] > 0)
        if not np.any(valid):
            continue
        index = int(np.argmin(np.where(valid, distance, np.inf)))
        transport = {
            axis: float(values[index])
            for axis, values in layer.get("transport_xy", {}).items()
        }
        # Verify source geometry in CSS pixels at the current zoom as well as
        # the exact expected transported coordinates in the emitted event.
        if any(
            abs(value - float(layer[axis][index])) * abs(geometry[axis][1]) > 0.05
            for axis, value in transport.items()
        ):
            raise ValueError(
                "transport quantization exceeds the source geometry budget"
            )
        return {
            "layerId": layer["layer_id"],
            "sourceRow": index,
            "x": float(layer["x"][index]),
            "y": float(layer["y"][index]),
            **({"transport_xy": transport} if transport else {}),
            "customdata": [
                layer["metadata"][field][index].item() for field in layer["fields"]
            ],
        }
    return None


def _source_oracle_geometry(page) -> dict:
    # Axis transforms are UI geometry, not identity or grid membership.
    return page.evaluate("""() => {
      const gd = document.getElementById('starplot-chart'), r = gd.getBoundingClientRect();
      const x = gd._fullLayout.xaxis, y = gd._fullLayout.yaxis;
      return {offset:[r.left+x._offset,r.top+y._offset],
              // l2p rounds to hundredths of a CSS pixel. A unit finite
              // difference amplifies that error over a 4096px source after
              // zoom; a wide baseline keeps source aiming subpixel-accurate.
              x:[x.l2p(0),(x.l2p(1000000)-x.l2p(0))/1000000],
              y:[y.l2p(0),(y.l2p(1000000)-y.l2p(0))/1000000],
              bounds:[x._length,y._length], viewport:[innerWidth,innerHeight]};
    }""")


def _wait_single_gesture(page, timeout_ms: int) -> None:
    """Separate benchmark probes without disabling product double-click.

    Plotly counts mousedowns (including the prior drag) inside its configured
    gesture window. A subsequent pick would otherwise reset the just-panned
    or zoomed axes before its event can resolve. This setup wait is outside
    every latency stopwatch and reads, rather than mutates, product state.
    """
    page.wait_for_function(
        """() => {
            const gd = document.getElementById('starplot-chart');
            const delay = gd && gd._context && gd._context.doubleClickDelay;
            return typeof delay === 'number' && Number.isFinite(delay)
                && Date.now() - (gd._mouseDownTime || 0) > delay;
        }""",
        timeout=timeout_ms,
    )


def _source_oracle_aim(page, oracle: list[dict]) -> dict | None:
    if page is None:
        # Only independently recorded geometry is sampled before navigation.
        # The browser projects it at render; brute-force identity is verified
        # after the one trusted event, never in the pre-warm critical path.
        candidates = [
            [float(layer["x"][index]), float(layer["y"][index])]
            for layer in oracle
            for index in range(0, len(layer["x"]), max(1, len(layer["x"]) // 2000))
            if math.isfinite(float(layer["x"][index]))
            and math.isfinite(float(layer["y"][index]))
        ]
        return {"candidates": candidates} if candidates else None
    geometry = _source_oracle_geometry(page)
    for layer in oracle:
        for index in range(0, len(layer["x"]), max(1, len(layer["x"]) // 2000)):
            client = [
                round(
                    geometry["offset"][axis]
                    + geometry[name][0]
                    + geometry[name][1] * float(layer[name][index])
                )
                for axis, name in enumerate(("x", "y"))
            ]
            if all(
                20 < client[i] < geometry["viewport"][i] - 20
                and 20 < client[i] - geometry["offset"][i] < geometry["bounds"][i] - 20
                for i in (0, 1)
            ):
                expected = _source_oracle_pick(oracle, geometry, client)
                if expected:
                    return {**expected, "client": client}
    return None


def _write_source_oracle(
    scene, directory: Path, source_batches: list[tuple[str, tuple]]
) -> None:
    """Persist original caller metadata with pre-Arrow geometry, never JS output.

    Layer bindings are checked before transport against original recorded row
    identities. Ambiguous/missing bindings refuse evidence generation.
    """
    from starplot.interactive.scene import final_scene_coordinates

    arrays, manifest = {}, []
    for layer in scene.layers:
        if "object_id" not in layer.data.columns:
            continue
        matches = [
            rows
            for gid, rows in source_batches
            if gid == layer.group_id and len(rows) == layer.data.row_count
        ]
        if len(matches) != 1:
            raise ValueError(f"independent source binding unavailable for {layer.id}")
        source = matches[0]
        if any(
            str(row.get("object_id", "")) != str(actual)
            for row, actual in zip(source, layer.data["object_id"])
        ):
            raise ValueError(f"source identity changed before transport for {layer.id}")
        prefix = f"layer{len(manifest)}_"
        x, y = final_scene_coordinates(layer)
        for name, value in (("x", x), ("y", y), ("size", layer.data["size"])):
            arrays[prefix + name] = np.asarray(value)
        for field in layer.hover_fields:
            values = [row.get(field) for row in source]
            dtype = layer.data[field].dtype
            if dtype.kind in "US":
                values = ["" if value is None else str(value) for value in values]
            else:
                values = [np.nan if value is None else value for value in values]
            arrays[prefix + "meta_" + field] = np.asarray(values, dtype=dtype)
        style = layer.style.get("native_attrs", {})
        manifest.append(
            {
                "layer_id": layer.id,
                "prefix": prefix,
                "fields": list(layer.hover_fields),
                "clip_bounds": dict(scene.viewport["data_bounds"]),
                "symbol": "circle",
                "stroke_width": 0
                if style.get("stroke", "none") == "none"
                else float(style.get("stroke-width", 1)),
            }
        )
    if not manifest:
        raise ValueError("independent source oracle contains no identity rows")
    np.savez(directory / "source-oracle.npz", **arrays)
    (directory / "source-oracle.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )


def _load_source_oracle(directory: Path) -> list[dict]:
    manifest = json.loads(
        (directory / "source-oracle.json").read_text(encoding="utf-8")
    )
    with np.load(directory / "source-oracle.npz", allow_pickle=False) as arrays:
        return [
            {
                **entry,
                **{key: arrays[entry["prefix"] + key] for key in ("x", "y", "size")},
                "metadata": {
                    field: arrays[entry["prefix"] + "meta_" + field]
                    for field in entry["fields"]
                },
            }
            for entry in manifest
        ]


def _retain_source_oracle(source: Path, destination: Path | None) -> dict:
    digest = hashlib.sha256()
    for name in ("source-oracle.json", "source-oracle.npz"):
        with (source / name).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    if destination is not None:
        destination.mkdir(parents=True, exist_ok=False)
        for name in ("source-oracle.json", "source-oracle.npz"):
            shutil.copyfile(source / name, destination / name)
    return {
        "sha256": "sha256:" + digest.hexdigest(),
        "directory": str(destination) if destination else None,
        "retained": destination is not None,
    }


def _source_batches(canvas) -> list[tuple[str, tuple]]:
    from starplot.interactive.canvas import DeferredMarkerBatch

    result = []

    def visit(element, gid):
        gid = element.id or gid
        if isinstance(element, DeferredMarkerBatch) and element.metadata:
            result.append((gid, tuple(dict(row) for row in element.metadata)))
        for child in getattr(element, "children", ()):
            visit(child, gid)

    for _, element in canvas.layout.axes.elements:
        visit(element, None)
    return result


def _fresh_event(page, kind, base):
    """Read count and payload atomically; never accept the preceding gesture."""
    return page.evaluate(
        """([kind, base]) => {
            const matches = window.__events.filter(e => e.type === kind);
            return matches.length > base ? matches.at(-1) : null;
        }""",
        [kind, base],
    )


def _measure_interaction(
    page, uri: str, timeout_ms: int, oracle: list[dict] | None = None,
    *, direct_read: bool = False,
) -> dict:
    """Stratified interaction latency for one loaded native page.

    Separates paint-only completion from identity-readiness: the spatial pick
    grid's idle build, the first hover and click pick, and zoom/pan relayouts
    are each timed independently so the grid build cannot hide inside an
    "interactive ready" claim.  All values are milliseconds on the page's
    clock (render/grid) or the driver's clock (event round-trips).
    """
    try:
        from benchmarks.interactive_early_input import measure_early_input
    except ModuleNotFoundError:
        # Direct script execution adds benchmarks/, not the repository root.
        from interactive_early_input import measure_early_input

    oracle_verifications = []

    def verify_source(observed_page, aim, event, pointer):
        pointer = pointer["client"]
        try:
            geometry = _source_oracle_geometry(observed_page)
            expected = (
                _source_oracle_pick(oracle, geometry, pointer) if oracle else None
            )
            verdict = _source_identity_match(expected, event)
            oracle_verifications.append(
                {
                    "pointer": pointer,
                    "geometry": geometry,
                    "expected": expected,
                    "actual": event,
                    "verified": verdict,
                }
            )
            return verdict
        except Exception as error:  # noqa: BLE001 - missing oracle never passes
            oracle_verifications.append(
                {
                    "pointer": pointer,
                    "actual": event,
                    "verified": None,
                    "error": str(error),
                }
            )
            return None

    early_probes = {}
    for kind in ("hover", "click"):
        early_probes[kind] = measure_early_input(
            page,
            uri,
            kind,
            timeout_ms,
            lambda _target: _source_oracle_aim(None, oracle) if oracle else None,
            verify_source,
        )

    # Warmed interaction has its own navigation; neither early gesture may
    # reuse the other's index or contaminate this readiness measurement.
    page.goto(uri, wait_until="load", timeout=timeout_ms)
    page.wait_for_function(
        "document.body.dataset.starplotRendered === 'true'",
        timeout=timeout_ms,
    )
    render_ms = float(page.evaluate("document.body.dataset.starplotRenderMs"))

    # Capture real emitted events with their resolved identity: each event
    # records the picked point's index, coordinates and customdata so the
    # benchmark can prove the click resolved the aimed-at row rather than
    # merely observing that some event fired.
    page.evaluate("""(direct) => {
        const gd = document.getElementById('starplot-chart');
        window.__events = [];
        let down = null;
        if (direct) {
            window.__press = 0;
            window.addEventListener("pointerdown", e => {
                if (e.isTrusted && e.button === 0) {
                    down = {seq: ++window.__press, at: e.timeStamp,
                            xy: [e.clientX, e.clientY], trusted: e.isTrusted};
                }
            }, true);
        }
        const capture = (kind) => (e) => {
            const p = (e && e.points && e.points.length) ? e.points[0] : null;
            window.__events.push({
                type: kind,
                grid: !!(e && e._starplotGrid),
                layerId: p && p.data && p.data.meta ? p.data.meta.starplot_layer_id : null,
                sourceRow: p && p.data && p.data.meta && p.data.meta.starplot_source_rows
                    ? p.data.meta.starplot_source_rows[p.pointIndex ?? p.pointNumber] : null,
                pointIndex: p ? (p.pointIndex ?? p.pointNumber ?? null) : null,
                x: p ? p.x : null,
                y: p ? p.y : null,
                customdata: p ? p.customdata ?? null : null,
                ...(direct && kind === 'click' ? {
                    down, origin: [e.event?.clientX, e.event?.clientY],
                    originAt: e.event?.timeStamp, emittedAt: performance.now(),
                } : {}),
            });
        };
        gd.on('plotly_hover', capture('hover'));
        gd.on('plotly_click', capture('click'));
        window.__relayouts = 0;
        gd.on('plotly_relayout', () => window.__relayouts += 1);
    }""", direct_read)

    def aim_source():
        return _source_oracle_aim(page, oracle) if oracle else None

    aim = aim_source()

    event_roundtrips = []

    def _event_roundtrip(action, kind):
        if direct_read:
            base, seq = page.evaluate(
                "k => [window.__events.filter(e => e.type === k).length, window.__press]", kind
            )
        else:
            base = page.evaluate(f"window.__events.filter(e => e.type === '{kind}').length")
        started = time.perf_counter()
        action()
        dispatched = time.perf_counter() if direct_read else None
        try:
            # A synchronous Plotly response already exists after the physical
            # input. Avoid polling it in a separate Playwright execution realm.
            event = _fresh_event(page, kind, base) if direct_read else None
            waited = event is None
            if waited:
                page.wait_for_function(
                    f"() => window.__events.filter(e => e.type === '{kind}').length > {base}",
                    timeout=15_000,
                )
                event = page.evaluate(
                    f"window.__events.filter(e => e.type === '{kind}').at(-1)"
                )
        except Exception:  # noqa: BLE001 - missing observation fails closed
            return {"ms": None, "event": None}
        total = (time.perf_counter() - started) * 1000
        if direct_read:
            event_roundtrips.append({
                "kind": kind, "dispatch_ms": (dispatched - started) * 1000,
                "waited": waited, "total_ms": total,
                "press_before": seq,
            })
            if kind == "click":
                down = event.get("down")
                if not (
                    down and down["trusted"] is True and down["seq"] == seq + 1
                    and down["xy"] == event["origin"]
                    and event["originAt"] is not None
                    and down["at"] <= event["originAt"] <= event["emittedAt"]
                ):
                    return {"ms": None, "event": None}
        return {"ms": total, "event": event}

    def _resolved_identity(aim, event, pointer):
        return verify_source(page, aim, event, {"client": pointer})

    box = page.locator("#starplot-chart .main-svg").first.bounding_box()
    hover_ms = click_ms = None
    hover_identity = click_identity = None
    early_hover_ms = early_probes["hover"]["ms"]
    early_click_ms = early_probes["click"]["ms"]
    early_hover_identity = early_probes["hover"]["identity"]
    early_click_identity = early_probes["click"]["identity"]

    # Identity-ready: the last spatial index marks when the page can answer
    # picks reliably.  Early probes may have already triggered the lazy
    # build; warmedAt is still recorded on the page's clock either way.
    # wait_for_function returns a JSHandle — compare its json_value, not the
    # handle object.  -1 means the scene has no deferred spatial index (all
    # picks resolve through eager Plotly traces), so identity is ready at
    # paint; a missing warmedAt with entries present means the deferred
    # build never finished and is recorded as missing, not zero.
    warm_value = None
    try:
        warmed = page.wait_for_function(
            """() => {
              const g = document.getElementById('starplot-chart')._starplotGridPick;
              if (!g || !g.entries || !g.entries.length) return -1;
              return g.warmedAt === undefined ? false : g.warmedAt;
            }""",
            timeout=max(timeout_ms, 120_000),
        )
        warm_value = float(warmed.json_value())
    except Exception:  # noqa: BLE001 - identity never readied is evidence
        warm_value = None
    if warm_value == -1:
        identity_ready_ms = render_ms
    else:
        identity_ready_ms = warm_value

    if aim is not None:
        px, py = aim["client"]
        # Plotly dedups plotly_hover per hovered point: leave the target so
        # the warmed hover is a fresh pick rather than a swallowed repeat.
        page.mouse.move(box["x"] + 10, box["y"] + 10)
        page.wait_for_timeout(50)
        probe = _event_roundtrip(lambda: page.mouse.move(px, py), "hover")
        hover_ms = probe["ms"]
        hover_identity = _resolved_identity(aim, probe["event"], aim["client"])
        _wait_single_gesture(page, timeout_ms)
        probe = _event_roundtrip(lambda: page.mouse.click(px, py), "click")
        click_ms = probe["ms"]
        click_identity = _resolved_identity(aim, probe["event"], aim["client"])

    # A relayout on a ~1M-row dense scene re-plans paint chunks; the wait
    # scales with the page's own render time instead of a flat 15 s.
    relayout_timeout = max(15_000, render_ms * 3)

    def _relayout_roundtrip(action):
        before = page.evaluate("window.__relayouts")
        started = time.perf_counter()
        action()
        try:
            page.wait_for_function(
                f"() => window.__relayouts > {before}",
                timeout=relayout_timeout,
            )
            # The relayout event fires before the leaf-plane sync completes;
            # one more frame bounds the settle cost.
            page.evaluate(
                "() => new Promise(r => requestAnimationFrame(() => "
                "requestAnimationFrame(r)))"
            )
            return (time.perf_counter() - started) * 1000
        except Exception:  # noqa: BLE001 - a failed probe records None, not a crash
            return None

    def _post_navigation_pick():
        """Real click at a row aimable in the post-navigation viewport.

        Re-scans for an in-window row rather than re-projecting the original
        aim: after a zoom the first row may be off-window, which would read
        as unmeasured instead of exercised.
        """
        _wait_single_gesture(page, timeout_ms)
        fresh_aim = aim_source()
        if fresh_aim is None:
            return {"ms": None, "identity": None}
        probe = _event_roundtrip(
            lambda: page.mouse.click(fresh_aim["client"][0], fresh_aim["client"][1]),
            "click",
        )
        return {
            "ms": probe["ms"],
            "identity": _resolved_identity(
                fresh_aim, probe["event"], fresh_aim["client"]
            ),
        }

    # Pan/zoom must originate inside the viewport; the fixed-size scene is
    # wider than the benchmark viewport so the svg midpoint is off-screen.
    vw = page.evaluate("window.innerWidth")
    vh = page.evaluate("window.innerHeight")
    cx, cy = (
        min(box["x"] + box["width"] / 2, vw / 2),
        min(box["y"] + box["height"] / 2, vh / 2),
    )

    def _drag():
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx + 40, cy + 15, steps=5)
        page.mouse.up()

    _wait_single_gesture(page, timeout_ms)
    pan_ms = _relayout_roundtrip(_drag)
    post_pan = _post_navigation_pick()

    def _wheel():
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, -240)

    zoom_ms = _relayout_roundtrip(_wheel)
    post_zoom = _post_navigation_pick()

    return {
        "oracle_semantics": "caller metadata + pre-Arrow coordinates; independent brute-force selection; layer/source-row checked",
        "oracle_verifications": oracle_verifications,
        **({"event_roundtrips": event_roundtrips} if direct_read else {}),
        "early_input_evidence": early_probes,
        "render_ms": render_ms,
        # Raw deferred-index signal: -1 = scene has no grid entries at all
        # (identity rides eager traces and is ready at paint), None = a grid
        # exists but never finished warming.
        "grid_warm_ms": warm_value,
        "identity_ready_ms": identity_ready_ms,
        "early_hover_ms": early_hover_ms,
        "early_hover_identity": early_hover_identity,
        "early_click_ms": early_click_ms,
        "early_click_identity": early_click_identity,
        "first_hover_ms": hover_ms,
        "first_hover_identity": hover_identity,
        "first_click_ms": click_ms,
        "first_click_identity": click_identity,
        "pan_relayout_ms": pan_ms,
        "post_pan_pick_ms": post_pan["ms"],
        "post_pan_pick_identity": post_pan["identity"],
        "zoom_relayout_ms": zoom_ms,
        "post_zoom_pick_ms": post_zoom["ms"],
        "post_zoom_pick_identity": post_zoom["identity"],
    }


@contextmanager
def _external_browser_fixture(
    point_count: int,
    timeout_seconds: float = _DEFAULT_REPEAT_TIMEOUT_SECONDS,
):
    """Serve one real external Arrow export outside measured browser repeats."""
    from starplot.cli import create_server

    with tempfile.TemporaryDirectory(prefix="starplot-arrow-browser-") as directory:
        root = Path(directory)
        metadata = _export_browser_fixture(point_count, root, timeout_seconds)
        server = create_server(root, host="127.0.0.1", port=0)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        host, port = server.server_address[:2]
        try:
            yield {
                "arrow_payload_bytes": metadata["arrow_payload_bytes"],
                "scene_hash": metadata["scene_hash"],
                "source_kind": "external-arrow-http",
                "source_url": f"http://{host}:{port}/scene.html",
                "legacy_source_kind": "direct-plotly-same-scene-http",
                "legacy_source_url": f"http://{host}:{port}/legacy.html",
            }
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)


@contextmanager
def _native_browser_fixture(
    point_count: int,
    timeout_seconds: float = _DEFAULT_REPEAT_TIMEOUT_SECONDS,
):
    """Serve one real native-display Arrow bundle over the supported server."""
    from starplot.cli import create_server

    with tempfile.TemporaryDirectory(prefix="starplot-native-browser-") as directory:
        root = Path(directory)
        metadata = _export_native_browser_fixture(point_count, root, timeout_seconds)
        server = create_server(root, host="127.0.0.1", port=0)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        host, port = server.server_address[:2]
        fixture = {
            "source_oracle_directory": root,
            "source_oracle": _load_source_oracle(root),
            "arrow_payload_bytes": metadata["arrow_payload_bytes"],
            "scene_hash": metadata["scene_hash"],
            "source_kind": "native-external-arrow-http",
            "source_url": f"http://{host}:{port}/native.html",
        }
        # The same-scene paired baseline exists only when the Figure adapter
        # could represent this scene; the worker records the refusal instead.
        if (root / "legacy.html").exists():
            fixture["legacy_source_url"] = f"http://{host}:{port}/legacy.html"
            fixture["legacy_source_kind"] = "same-scene-figure-direct"
        else:
            fixture["legacy_same_scene_status"] = metadata.get(
                "legacy_status", {"status": "unsupported"}
            )
        try:
            yield fixture
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)


def _export_recorded_plot_type_browser_fixtures(
    output_directory: Path,
) -> dict[str, dict[str, object]]:
    """Export one real external-Arrow fixture for every public plot family."""
    from starplot.interactive.web_export import (
        DataMode,
        LibraryMode,
        export_scene_html,
    )

    fixtures: dict[str, dict[str, object]] = {}
    with _representative_recorded_plot_cases() as recorded_cases:
        for name, plot in recorded_cases:
            scene = plot.compile_scene()
            exported = export_scene_html(
                scene,
                output_directory / f"{name}.html",
                data_mode=DataMode.EXTERNAL,
                library_mode=LibraryMode.DIRECTORY,
            )
            fixtures[name] = {
                "arrow_payload_bytes": sum(
                    len(payload) for payload in exported.layer_bytes.values()
                ),
                "scene_hash": exported.scene_hash,
            }
    return fixtures


@contextmanager
def _recorded_plot_type_browser_fixture():
    """Serve real external-Arrow pages for the four public plot families."""
    from starplot.cli import create_server

    with tempfile.TemporaryDirectory(
        prefix="starplot-plot-types-browser-"
    ) as directory:
        root = Path(directory)
        fixtures = _export_recorded_plot_type_browser_fixtures(root)
        server = create_server(root, host="127.0.0.1", port=0)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        host, port = server.server_address[:2]
        try:
            yield {
                name: {
                    **metadata,
                    "source_url": f"http://{host}:{port}/{name}.html",
                }
                for name, metadata in fixtures.items()
            }
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)


def run_recorded_plot_type_browser_diagnostics(repeats: int) -> dict[str, object]:
    """Measure real browser rendering for every public interactive plot family."""
    if repeats <= 0:
        raise ValueError("repeats must be positive")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "semantics": _PLOT_TYPE_BROWSER_SEMANTICS,
            "source_kind": "external-arrow-http",
            "status": "playwright_not_installed",
        }

    measurements = {name: [] for name in sorted(_SUPPORTED_INTERACTIVE_PLOT_KINDS)}
    completion_signals = {
        name: [] for name in sorted(_SUPPORTED_INTERACTIVE_PLOT_KINDS)
    }
    try:
        with (
            _recorded_plot_type_browser_fixture() as fixtures,
            sync_playwright() as playwright,
        ):
            browser = _launch_browser(playwright)
            try:
                browser_version = browser.version
                context = browser.new_context(viewport={"width": 1000, "height": 500})
                try:
                    for iteration in range(repeats + 1):
                        label = (
                            "warm-up"
                            if iteration == 0
                            else f"repeat {iteration}/{repeats}"
                        )
                        for name, fixture in fixtures.items():
                            print(
                                f"Browser {name} diagnostic {label}: starting",
                                flush=True,
                            )
                            page = context.new_page()
                            try:
                                sample = _measure_browser_page(
                                    page,
                                    str(fixture["source_url"]),
                                    _BROWSER_TIMEOUT_MS,
                                )
                            finally:
                                page.close()
                            elapsed_ms = sample["elapsed_ms"]
                            completion_signal = sample["completion_signal"]
                            if completion_signal != "starplot-product-promise":
                                raise RuntimeError(
                                    f"{name} diagnostic did not complete through the "
                                    "Starplot product promise"
                                )
                            print(
                                f"Browser {name} diagnostic {label}: complete "
                                f"({elapsed_ms:.3f} ms)",
                                flush=True,
                            )
                            if iteration:
                                measurements[name].append(elapsed_ms)
                                completion_signals[name].append(completion_signal)
                finally:
                    context.close()
            finally:
                browser.close()
    except Exception as error:  # noqa: BLE001 - measurement failure must not kill the run
        return {
            "error": f"{type(error).__name__}: {error}",
            "semantics": _PLOT_TYPE_BROWSER_SEMANTICS,
            "source_kind": "external-arrow-http",
            "status": "measurement_failed",
        }

    return {
        "engine": "chromium",
        "engine_version": browser_version,
        "plot_types": {
            name: {
                "all_completion_signals": completion_signals[name],
                "arrow_payload_bytes": int(fixtures[name]["arrow_payload_bytes"]),
                "complete_render_median_ms": percentile(values, 50),
                "complete_render_p95_ms": percentile(values, 95),
                "raw_render_repeats_ms": list(values),
                "scene_hash": fixtures[name]["scene_hash"],
            }
            for name, values in measurements.items()
        },
        "semantics": _PLOT_TYPE_BROWSER_SEMANTICS,
        "source_kind": "external-arrow-http",
        "status": "measured",
    }


def run_browser_benchmark(
    point_count: int,
    repeats: int,
    fixture_timeout_seconds: float = _DEFAULT_REPEAT_TIMEOUT_SECONDS,
) -> dict:
    """Measure a real external Arrow bundle over the supported HTTP server.

    Cold measurements use a fresh browser context for every sample, and at
    least ``_BROWSER_COLD_SAMPLES`` are collected for each series, with the
    external/legacy first-load order alternating so that any browser-level
    startup asymmetry is averaged.  Warm repeats are measured separately in a
    persistent context and never include the cold measurement.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "complete_render_median_ms": None,
            "complete_render_p95_ms": None,
            "source_kind": "external-arrow-http",
            "status": "playwright_not_installed",
        }

    measurements: list[float] = []
    legacy_measurements: list[float] = []
    cold_measurements: list[float] = []
    legacy_cold_measurements: list[float] = []
    heap_measurements: list[float] = []
    legacy_heap_measurements: list[float] = []
    all_navigation_timings: list[dict] = []
    all_completion_signals: list[str] = []

    def _collect_sample(
        page,
        item: dict,
        kind: str,
    ) -> tuple[float, dict]:
        sample = _measure_browser_page(
            page,
            item["url"],
            _BROWSER_TIMEOUT_MS,
        )
        elapsed_ms = sample["elapsed_ms"]
        all_navigation_timings.append(
            {
                "kind": kind,
                "series": item["key"],
                "completion_signal": sample["completion_signal"],
                "navigation_timings": sample["navigation_timings"],
            }
        )
        all_completion_signals.append(sample["completion_signal"])
        print(
            f"Browser {item['name']} {kind}: complete ({elapsed_ms:.3f} ms)",
            flush=True,
        )
        return elapsed_ms, sample

    try:
        with (
            _external_browser_fixture(point_count, fixture_timeout_seconds) as fixture,
            sync_playwright() as playwright,
        ):
            browser = _launch_browser(playwright)
            try:
                browser_version = browser.version
                series = [
                    {
                        "key": "external",
                        "name": "external Arrow",
                        "url": fixture["source_url"],
                    },
                    {
                        "key": "legacy",
                        "name": "legacy direct",
                        "url": fixture["legacy_source_url"],
                    },
                ]
                for cold_index in range(_BROWSER_COLD_SAMPLES):
                    label = f"cold start {cold_index + 1}/{_BROWSER_COLD_SAMPLES}"
                    ordered_series = (
                        series if cold_index % 2 == 0 else list(reversed(series))
                    )
                    for item in ordered_series:
                        print(f"Browser {item['name']} {label}: starting", flush=True)
                        context = browser.new_context(
                            viewport={"width": 1000, "height": 500}
                        )
                        try:
                            page = context.new_page()
                            try:
                                cold_ms, _cold_sample = _collect_sample(
                                    page, item, label
                                )
                            finally:
                                page.close()
                            if item["key"] == "external":
                                cold_measurements.append(cold_ms)
                            else:
                                legacy_cold_measurements.append(cold_ms)
                        finally:
                            context.close()

                contexts: list[object] = []
                try:
                    for item in series:
                        context = browser.new_context(
                            viewport={"width": 1000, "height": 500}
                        )
                        contexts.append(context)
                        item["context"] = context
                    for iteration in range(1, repeats + 1):
                        ordered_series = (
                            series if iteration % 2 == 0 else list(reversed(series))
                        )
                        for item in ordered_series:
                            label = f"warm repeat {iteration}/{repeats}"
                            print(
                                f"Browser {item['name']} {label}: starting", flush=True
                            )
                            page = item["context"].new_page()
                            try:
                                warm_ms, warm_sample = _collect_sample(
                                    page, item, label
                                )
                            finally:
                                page.close()
                            heap = warm_sample.get("js_heap_bytes")
                            if item["key"] == "external":
                                measurements.append(warm_ms)
                                if isinstance(heap, (int, float)):
                                    heap_measurements.append(float(heap))
                            else:
                                legacy_measurements.append(warm_ms)
                                if isinstance(heap, (int, float)):
                                    legacy_heap_measurements.append(float(heap))
                finally:
                    for context in reversed(contexts):
                        context.close()
            finally:
                browser.close()
    except Exception as error:  # noqa: BLE001 - measurement failure must not kill the run
        return {
            "complete_render_median_ms": None,
            "complete_render_p95_ms": None,
            "error": f"{type(error).__name__}: {error}",
            "source_kind": "external-arrow-http",
            "status": "measurement_failed",
        }

    def _series_completion_signal(signals: list[str]) -> str:
        if not signals:
            return ""
        if all(signal == signals[0] for signal in signals):
            return signals[0]
        # Mixed signals are still auditable as long as every value is known.
        return ";".join(sorted(set(signals)))

    external_navigation = [
        entry for entry in all_navigation_timings if entry["series"] == "external"
    ]
    external_signals = [entry["completion_signal"] for entry in external_navigation]
    legacy_navigation = [
        entry for entry in all_navigation_timings if entry["series"] == "legacy"
    ]
    legacy_signals = [entry["completion_signal"] for entry in legacy_navigation]

    return {
        "all_completion_signals": external_signals,
        "all_navigation_timings": external_navigation,
        "complete_render_median_ms": percentile(measurements, 50),
        "complete_render_p95_ms": percentile(measurements, 95),
        "completion_signal": _series_completion_signal(external_signals),
        "cold_start_ms": cold_measurements[0],
        "cold_start_median_ms": percentile(cold_measurements, 50),
        "cold_start_p95_ms": percentile(cold_measurements, 95),
        "engine": "chromium",
        "engine_version": browser_version,
        "js_heap_median_bytes": percentile(heap_measurements, 50)
        if heap_measurements
        else None,
        "legacy_same_scene": {
            "all_completion_signals": legacy_signals,
            "all_navigation_timings": legacy_navigation,
            "cold_start_ms": legacy_cold_measurements[0],
            "cold_start_median_ms": percentile(legacy_cold_measurements, 50),
            "cold_start_p95_ms": percentile(legacy_cold_measurements, 95),
            "complete_render_median_ms": percentile(legacy_measurements, 50),
            "complete_render_p95_ms": percentile(legacy_measurements, 95),
            "completion_signal": _series_completion_signal(legacy_signals),
            "js_heap_median_bytes": percentile(legacy_heap_measurements, 50)
            if legacy_heap_measurements
            else None,
            "raw_cold_repeats_ms": list(legacy_cold_measurements),
            "raw_warm_repeats_ms": list(legacy_measurements),
            "scene_hash": fixture["scene_hash"],
            "source_kind": fixture["legacy_source_kind"],
        },
        "raw_cold_repeats_ms": list(cold_measurements),
        "raw_warm_repeats_ms": list(measurements),
        **fixture,
        "status": "measured",
    }


def run_native_browser_benchmark(
    point_count: int,
    repeats: int,
    fixture_timeout_seconds: float = _DEFAULT_REPEAT_TIMEOUT_SECONDS,
    oracle_evidence_root: Path | None = None,
) -> dict:
    """Measure a real native-display Arrow bundle over the supported server.

    Same cold/warm discipline as ``run_browser_benchmark`` but for the
    recorded-canvas product path: a single series because a native scene has
    no like-for-like legacy direct-Plotly counterpart.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "complete_render_median_ms": None,
            "complete_render_p95_ms": None,
            "source_kind": "native-external-arrow-http",
            "status": "playwright_not_installed",
        }

    measurements: list[float] = []
    cold_measurements: list[float] = []
    all_navigation_timings: list[dict] = []
    all_completion_signals: list[str] = []
    warm_samples: list[dict] = []
    interaction_samples: list[dict] = []
    legacy_measurements: list[float] = []
    legacy_cold_measurements: list[float] = []

    try:
        with (
            _native_browser_fixture(point_count, fixture_timeout_seconds) as fixture,
            sync_playwright() as playwright,
        ):
            oracle_provenance = _retain_source_oracle(
                fixture["source_oracle_directory"], oracle_evidence_root
            )
            browser = _launch_browser(playwright)
            try:
                browser_version = browser.version
                # Contemporary browser pair: the native page and its
                # same-scene Figure baseline are measured in one browser
                # launch so a single engine version covers the comparison.
                paired_url = fixture.get("legacy_source_url")
                cold_pages = [
                    ("native Arrow", "native", fixture["source_url"], cold_measurements)
                ]
                if paired_url is not None:
                    cold_pages.append(
                        (
                            "native paired legacy",
                            "legacy",
                            paired_url,
                            legacy_cold_measurements,
                        )
                    )
                for cold_index in range(_BROWSER_COLD_SAMPLES):
                    label = f"cold start {cold_index + 1}/{_BROWSER_COLD_SAMPLES}"
                    ordered_pages = (
                        cold_pages
                        if cold_index % 2 == 0
                        else list(reversed(cold_pages))
                    )
                    for name, key, url, series in ordered_pages:
                        print(f"Browser {name} {label}: starting", flush=True)
                        context = browser.new_context(
                            viewport={"width": 1000, "height": 500}
                        )
                        try:
                            page = context.new_page()
                            try:
                                sample = _measure_browser_page(
                                    page,
                                    url,
                                    _BROWSER_TIMEOUT_MS,
                                )
                            finally:
                                page.close()
                            series.append(sample["elapsed_ms"])
                            all_completion_signals.append(sample["completion_signal"])
                            all_navigation_timings.append(
                                {
                                    "kind": label,
                                    "series": key,
                                    "completion_signal": sample["completion_signal"],
                                    "navigation_timings": sample["navigation_timings"],
                                }
                            )
                            print(
                                f"Browser {name} {label}: complete "
                                f"({sample['elapsed_ms']:.3f} ms)",
                                flush=True,
                            )
                        finally:
                            context.close()

                warm_pages = [
                    ("native Arrow", "native", fixture["source_url"], measurements)
                ]
                if paired_url is not None:
                    warm_pages.append(
                        (
                            "native paired legacy",
                            "legacy",
                            paired_url,
                            legacy_measurements,
                        )
                    )
                context = browser.new_context(viewport={"width": 1000, "height": 500})
                try:
                    for iteration in range(1, repeats + 1):
                        label = f"warm repeat {iteration}/{repeats}"
                        ordered_pages = (
                            warm_pages
                            if iteration % 2 == 0
                            else list(reversed(warm_pages))
                        )
                        for name, key, url, series in ordered_pages:
                            print(
                                f"Browser {name} {label}: starting",
                                flush=True,
                            )
                            page = context.new_page()
                            try:
                                sample = _measure_browser_page(
                                    page,
                                    url,
                                    _BROWSER_TIMEOUT_MS,
                                )
                            finally:
                                page.close()
                            series.append(sample["elapsed_ms"])
                            if key == "native":
                                warm_samples.append(sample)
                            all_completion_signals.append(sample["completion_signal"])
                            all_navigation_timings.append(
                                {
                                    "kind": label,
                                    "series": key,
                                    "completion_signal": sample["completion_signal"],
                                    "navigation_timings": sample["navigation_timings"],
                                }
                            )
                            print(
                                f"Browser {name} {label}: complete "
                                f"({sample['elapsed_ms']:.3f} ms)",
                                flush=True,
                            )
                    # Stratified interaction latency: grid idle build, first
                    # hover/click, and relayouts on a page that stays loaded.
                    for iteration in range(1, repeats + 1):
                        print(
                            f"Browser native interaction sample "
                            f"{iteration}/{repeats}: starting",
                            flush=True,
                        )
                        page = context.new_page()
                        try:
                            interaction_samples.append(
                                _measure_interaction(
                                    page,
                                    fixture["source_url"],
                                    _BROWSER_TIMEOUT_MS,
                                    fixture["source_oracle"],
                                )
                            )
                        finally:
                            page.close()
                        print(
                            "Browser native interaction sample "
                            f"{iteration}/{repeats}: complete "
                            f"(grid warm "
                            f"{interaction_samples[-1]['grid_warm_ms']} ms)",
                            flush=True,
                        )
                finally:
                    context.close()
            finally:
                browser.close()
    except Exception as error:  # noqa: BLE001 - measurement failure must not kill the run
        return {
            "complete_render_median_ms": None,
            "complete_render_p95_ms": None,
            "error": f"{type(error).__name__}: {error}",
            "source_kind": "native-external-arrow-http",
            "status": "measurement_failed",
        }

    native_signals = [
        entry["completion_signal"]
        for entry in all_navigation_timings
        if entry["series"] == "native"
    ]
    if not all(signal == "starplot-product-promise" for signal in native_signals):
        raise RuntimeError(
            "native Arrow page did not complete through the Starplot product "
            f"promise: {native_signals!r}"
        )

    heap_measurements = [
        sample["js_heap_bytes"]
        for sample in warm_samples
        if isinstance(sample.get("js_heap_bytes"), (int, float))
    ]
    paired_status = fixture.pop("legacy_same_scene_status", None)
    if paired_url is not None:
        paired_block = {
            "cold_start_ms": legacy_cold_measurements[0],
            "cold_start_median_ms": percentile(legacy_cold_measurements, 50),
            "cold_start_p95_ms": percentile(legacy_cold_measurements, 95),
            "complete_render_median_ms": percentile(legacy_measurements, 50),
            "complete_render_p95_ms": percentile(legacy_measurements, 95),
            "completion_signal": "plotly-fallback",
            "raw_cold_repeats_ms": list(legacy_cold_measurements),
            "raw_warm_repeats_ms": list(legacy_measurements),
            "scene_hash": fixture["scene_hash"],
            "source_kind": fixture["legacy_source_kind"],
        }
    else:
        paired_block = {
            **(paired_status or {"status": "unsupported"}),
            "scene_hash": fixture["scene_hash"],
        }
    return {
        "all_completion_signals": all_completion_signals,
        "all_navigation_timings": all_navigation_timings,
        "source_oracle_provenance": oracle_provenance,
        "complete_render_median_ms": percentile(measurements, 50),
        "complete_render_p95_ms": percentile(measurements, 95),
        "completion_signal": "starplot-product-promise",
        "cold_start_ms": cold_measurements[0],
        "cold_start_median_ms": percentile(cold_measurements, 50),
        "cold_start_p95_ms": percentile(cold_measurements, 95),
        "engine": "chromium",
        "engine_version": browser_version,
        "js_heap_median_bytes": percentile(heap_measurements, 50)
        if heap_measurements
        else None,
        "raw_cold_repeats_ms": list(cold_measurements),
        "raw_warm_repeats_ms": list(measurements),
        "interaction": _summarize_interaction(interaction_samples),
        "raw_interaction_samples": interaction_samples,
        "legacy_same_scene": paired_block,
        **{
            key: value
            for key, value in fixture.items()
            if key not in {"source_oracle", "source_oracle_directory"}
        },
        "status": "measured",
    }


def _summarize_interaction(samples: list[dict]) -> dict:
    """Median/p95 per stratified interaction metric, keeping raw samples.

    Identity flags are pass/fail evidence, not latencies: they aggregate as
    ``true``/``false``/``null`` counts so a partial identity-verification
    failure is visible instead of averaged away.
    """
    summary: dict[str, object] = {"samples": len(samples)}
    for key in (
        "render_ms",
        "grid_warm_ms",
        "identity_ready_ms",
        "early_hover_ms",
        "early_click_ms",
        "first_hover_ms",
        "first_click_ms",
        "pan_relayout_ms",
        "post_pan_pick_ms",
        "zoom_relayout_ms",
        "post_zoom_pick_ms",
    ):
        values = [
            float(sample[key])
            for sample in samples
            if isinstance(sample.get(key), (int, float)) and math.isfinite(sample[key])
        ]
        if values:
            summary[f"{key}_median"] = percentile(values, 50)
            summary[f"{key}_p95"] = percentile(values, 95)
            summary[f"{key}_raw"] = values
        else:
            summary[f"{key}_median"] = None
            summary[f"{key}_p95"] = None
            summary[f"{key}_raw"] = []
    for key in (
        "early_hover_identity",
        "early_click_identity",
        "first_hover_identity",
        "first_click_identity",
        "post_pan_pick_identity",
        "post_zoom_pick_identity",
    ):
        outcomes = [sample.get(key) for sample in samples]
        summary[f"{key}_pass"] = sum(1 for outcome in outcomes if outcome is True)
        summary[f"{key}_fail"] = sum(1 for outcome in outcomes if outcome is False)
        summary[f"{key}_unmeasured"] = sum(1 for outcome in outcomes if outcome is None)
    return summary


def _run_native_samples(
    point_count: int,
    repeats: int,
    repeat_timeout_seconds: float,
    delivery: str,
) -> list[dict]:
    print(f"Native {delivery} warm-up: starting", flush=True)
    warmup = _run_native_repeat(point_count, repeat_timeout_seconds, delivery)
    print(
        f"Native {delivery} warm-up: complete "
        f"({warmup['scene_total_seconds']:.3f} s, "
        f"{warmup['peak_rss_mb']:.3f} MiB peak RSS)",
        flush=True,
    )
    measured: list[dict] = []
    for iteration in range(1, repeats + 1):
        print(f"Native {delivery} repeat {iteration}/{repeats}: starting", flush=True)
        result = _run_native_repeat(point_count, repeat_timeout_seconds, delivery)
        measured.append(result)
        print(
            f"Native {delivery} repeat {iteration}/{repeats}: complete "
            f"({result['scene_total_seconds']:.3f} s, "
            f"{result['peak_rss_mb']:.3f} MiB peak RSS)",
            flush=True,
        )
    return measured


def _native_delivery_block(measured: list[dict]) -> dict:
    """Aggregates for one isolated delivery-mode process series.

    ``peak_rss_mb`` and every ``scene_*`` summary cover the identical
    lifecycle the subprocess ran, so the mode's memory bound is paired with
    the mode's own total — never another mode's export work.
    """
    return {
        "measurement_contract": measured[0]["measurement_contract"],
        "logical_footprint": _consistent_logical_footprint(measured),
        "peak_rss_mb": max(float(item["peak_rss_mb"]) for item in measured),
        "raw_repetitions": measured,
        "scene_compile": _summarize_worker_results(measured, "scene_compile_seconds"),
        "scene_export": _summarize_worker_results(measured, "scene_export_seconds"),
        "scene_record": _summarize_worker_results(measured, "scene_record_seconds"),
        "scene_total": _summarize_worker_results(measured, "scene_total_seconds"),
        "stage_peak_rss_mb": {
            stage: max(float(item["stage_peak_rss_mb"][stage]) for item in measured)
            for stage in ("record", "compile", "export")
        },
    }


def _external_control_block(measured: list[dict]) -> dict:
    """Keep the isolated control's exact, repeat-validated Arrow denominator."""
    payload_sizes = _raw_ints(measured, "arrow_payload_bytes", "external_control")
    if len(payload_sizes) != 1:
        raise ValueError("external control Arrow payload sizes differ across repeats")
    return {
        "measurement_contract": measured[0]["measurement_contract"],
        "logical_footprint": _consistent_logical_footprint(measured),
        "arrow_payload_bytes": payload_sizes.pop(),
        "peak_rss_mb": max(item["peak_rss_mb"] for item in measured),
        "raw_repetitions": measured,
        "scene_total": _summarize_worker_results(measured, "scene_total_seconds"),
    }


def _native_pipeline_result(
    point_count: int,
    repeats: int,
    repeat_timeout_seconds: float,
    oracle_evidence_root: Path | None = None,
) -> dict:
    """Assemble the recorded-canvas product path's measured block."""
    browser = run_native_browser_benchmark(
        point_count,
        repeats,
        fixture_timeout_seconds=repeat_timeout_seconds,
        oracle_evidence_root=oracle_evidence_root,
    )
    external = _run_native_samples(
        point_count, repeats, repeat_timeout_seconds, delivery="external"
    )
    inline = _run_native_samples(
        point_count, repeats, repeat_timeout_seconds, delivery="inline"
    )
    external_block = _native_delivery_block(external)
    inline_block = _native_delivery_block(inline)
    inline_block["inline_html_bytes"] = int(inline[0]["inline_html_bytes"])
    return {
        "arrow_payload_bytes": int(external[0]["arrow_payload_bytes"]),
        "browser": browser,
        "bundle_total_bytes": int(external[0]["bundle_total_bytes"]),
        "delivery_modes": {
            "external": external_block,
            "inline": inline_block,
        },
        "external_html_bytes": int(external[0]["external_html_bytes"]),
        "inline_html_bytes": int(inline[0]["inline_html_bytes"]),
        "peak_rss_mb": external_block["peak_rss_mb"],
        "measurement_contract": external_block["measurement_contract"],
        "logical_footprint": external_block["logical_footprint"],
        "point_count": point_count,
        "scene_compile": external_block["scene_compile"],
        "scene_export": external_block["scene_export"],
        "scene_record": external_block["scene_record"],
        "scene_total": external_block["scene_total"],
        "stage_peak_rss_mb": external_block["stage_peak_rss_mb"],
        "raw_repetitions": external,
    }


def _summarize_worker_results(results: list[dict], key: str) -> dict[str, float]:
    return summarize([float(result[key]) for result in results])


def _condense_matrix_entry(result: dict) -> dict:
    """Extract the matched-workload comparison numbers for one matrix size.

    Keeps the raw repetitions, p95s and cold samples at every scale so the
    small-size evidence is not lost to condensation - only per-entry
    navigation-timing logs are dropped.
    """
    native = result.get("native_pipeline", {})
    native_browser = native.get("browser", {}) if isinstance(native, dict) else {}
    paired = result.get("browser", {}).get("legacy_same_scene", {})
    native_raw = native.get("raw_repetitions") or []
    return {
        "arrow_payload_bytes": result.get("arrow_payload_bytes"),
        "browser_render_median_ms": native_browser.get("complete_render_median_ms"),
        "browser_render_p95_ms": native_browser.get("complete_render_p95_ms"),
        "browser_render_raw_ms": native_browser.get("raw_warm_repeats_ms"),
        "cold_start_median_ms": native_browser.get("cold_start_median_ms"),
        "cold_start_p95_ms": native_browser.get("cold_start_p95_ms"),
        "cold_start_raw_ms": native_browser.get("raw_cold_repeats_ms"),
        "external_html_bytes": result.get("external_html_bytes"),
        "interaction": native_browser.get("interaction"),
        "js_heap_median_bytes": native_browser.get("js_heap_median_bytes"),
        "legacy_total_median_seconds": result.get("legacy_renderer_total", {}).get(
            "median_seconds"
        ),
        "legacy_total_raw_seconds": [
            rep.get("legacy_renderer_total_seconds")
            for rep in result.get("raw_repetitions") or []
        ],
        "native_arrow_payload_bytes": native.get("arrow_payload_bytes"),
        "native_delivery_modes": {
            mode: {
                "peak_rss_mb": block.get("peak_rss_mb"),
                "scene_total_median_seconds": (block.get("scene_total") or {}).get(
                    "median_seconds"
                ),
                "stage_peak_rss_mb": block.get("stage_peak_rss_mb"),
            }
            for mode, block in (native.get("delivery_modes") or {}).items()
        },
        "native_peak_rss_mb": native.get("peak_rss_mb"),
        "native_peak_rss_raw_mb": [rep.get("peak_rss_mb") for rep in native_raw],
        "native_total_median_seconds": native.get("scene_total", {}).get(
            "median_seconds"
        ),
        "native_total_raw_seconds": [
            rep.get("scene_total_seconds") for rep in native_raw
        ],
        "paired_browser_render_median_ms": paired.get("complete_render_median_ms"),
        "paired_browser_render_raw_ms": paired.get("raw_warm_repeats_ms"),
        "native_paired_browser_render_median_ms": (
            native_browser.get("legacy_same_scene") or {}
        ).get("complete_render_median_ms"),
        "peak_rss_mb": result.get("peak_rss_mb"),
        "peak_rss_raw_mb": [
            rep.get("peak_rss_mb") for rep in result.get("raw_repetitions") or []
        ],
        "point_count": result.get("point_count"),
        "repeats": len(native_raw) or len(result.get("raw_repetitions") or []),
    }


def _run_python_samples(
    point_count: int,
    repeats: int,
    repeat_timeout_seconds: float,
    *,
    label: str,
) -> list[dict]:
    print(f"{label} warm-up: starting", flush=True)
    warmup = _run_python_repeat(point_count, repeat_timeout_seconds)
    print(
        f"{label} warm-up: complete "
        f"({warmup['legacy_renderer_total_seconds']:.3f} s, "
        f"{warmup['peak_rss_mb']:.3f} MiB peak RSS)",
        flush=True,
    )
    measured: list[dict] = []
    for iteration in range(1, repeats + 1):
        print(f"{label} repeat {iteration}/{repeats}: starting", flush=True)
        result = _run_python_repeat(point_count, repeat_timeout_seconds)
        measured.append(result)
        print(
            f"{label} repeat {iteration}/{repeats}: complete "
            f"({result['legacy_renderer_total_seconds']:.3f} s, "
            f"{result['peak_rss_mb']:.3f} MiB peak RSS)",
            flush=True,
        )
    return measured


def run_python_benchmark(
    point_count: int,
    repeats: int,
    repeat_timeout_seconds: float = _DEFAULT_REPEAT_TIMEOUT_SECONDS,
    ordinary_points: int | None = None,
    evidence_directory: Path | None = None,
) -> dict:
    if point_count <= 0:
        raise ValueError("point_count must be positive")
    if repeats <= 0:
        raise ValueError("repeats must be positive")
    if repeat_timeout_seconds <= 0:
        raise ValueError("repeat_timeout_seconds must be positive")

    # Browser timings are extremely sensitive to CPU thermal pressure.  Measure
    # both browser workloads before the repeated dense Python/RSS workload so a
    # single artifact does not heat the host before timing Chromium.
    browser = run_browser_benchmark(
        point_count,
        repeats,
        fixture_timeout_seconds=repeat_timeout_seconds,
    )
    plot_type_browser = run_recorded_plot_type_browser_diagnostics(repeats)
    # The recorded-canvas product path is measured before the dense synthetic
    # repeats for the same thermal-pressure reason as the legacy browser run.
    native_pipeline = _native_pipeline_result(
        point_count,
        repeats,
        repeat_timeout_seconds,
        oracle_evidence_root=evidence_directory / "native"
        if evidence_directory
        else None,
    )

    measured = _run_python_samples(
        point_count, repeats, repeat_timeout_seconds, label="Python"
    )
    control_raw = []
    for _ in range(repeats + 1):
        control_raw.append(
            _run_subprocess_json(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--external-control-worker",
                    "--points",
                    str(point_count),
                ],
                repeat_timeout_seconds,
                "Isolated external control",
            )
        )
    control_raw = control_raw[1:]  # isolated warm-up, not a measured repetition
    external_control = _external_control_block(control_raw)

    # Real dense-catalog workload: the shipped milky-way example (BIG_SKY
    # stars to magnitude < 11) repeated in isolated subprocesses, with the
    # final repeat persisting its export for paired browser measurement.
    print("Catalog workload (BIG_SKY magnitude<11): starting", flush=True)
    with tempfile.TemporaryDirectory(prefix="starplot-catalog-fixture-") as fixture_dir:
        catalog_repeats = _run_catalog_samples(
            repeats,
            _DEFAULT_CATALOG_TIMEOUT_SECONDS,
            Path(fixture_dir),
        )
        catalog_statuses = {item.get("status", "measured") for item in catalog_repeats}
        if len(catalog_statuses) != 1:
            raise RuntimeError(
                f"catalog repeat statuses differ: {sorted(catalog_statuses)}"
            )
        catalog_status = catalog_statuses.pop()
        if catalog_status == "unsupported":
            # The scene compiled but export refused over the bounded DOM
            # budget — browser measurement cannot exist for a fixture that
            # was honestly refused.  Record the refusal instead.
            catalog_browser = {
                "status": "unsupported",
                "error": catalog_repeats[-1]["error"],
            }
        else:
            catalog_browser = _run_catalog_browser(Path(fixture_dir), repeats)
            catalog_browser["source_oracle_provenance"] = _retain_source_oracle(
                Path(fixture_dir),
                evidence_directory / "catalog" if evidence_directory else None,
            )
    row_counts = {int(item["row_count"]) for item in catalog_repeats}
    if len(row_counts) != 1:
        raise RuntimeError(f"catalog repeat row counts differ: {sorted(row_counts)}")
    native_catalog = {
        "arrow_payload_bytes": int(catalog_repeats[-1]["arrow_payload_bytes"]),
        "browser": catalog_browser,
        "catalog": "BIG_SKY",
        "external_html_bytes": int(catalog_repeats[-1]["external_html_bytes"]),
        "peak_rss_mb": max(float(item["peak_rss_mb"]) for item in catalog_repeats),
        "raw_repetitions": catalog_repeats,
        "row_count": next(iter(row_counts)),
        "scene_compile": _summarize_worker_results(
            catalog_repeats, "scene_compile_seconds"
        ),
        "scene_export": _summarize_worker_results(
            catalog_repeats, "scene_export_seconds"
        ),
        "scene_record": _summarize_worker_results(
            catalog_repeats, "scene_record_seconds"
        ),
        "scene_total": _summarize_worker_results(
            catalog_repeats, "scene_total_seconds"
        ),
        "status": catalog_status,
    }
    native_catalog["scene_hash"] = catalog_repeats[-1]["scene_hash"]
    if catalog_status == "unsupported":
        native_catalog["error"] = catalog_repeats[-1]["error"]
        print(
            f"Catalog workload: unsupported at export "
            f"({native_catalog['row_count']} rows — "
            f"{native_catalog['error']})",
            flush=True,
        )
    else:
        print(
            f"Catalog workload: complete "
            f"({native_catalog['scene_total']['median_seconds']:.3f} s median, "
            f"{native_catalog['row_count']} rows, "
            f"{native_catalog['peak_rss_mb']:.3f} MiB peak RSS)",
            flush=True,
        )

    payload_sizes = {int(result["payload_bytes"]) for result in measured}
    if len(payload_sizes) != 1:
        raise RuntimeError(
            f"Python repeat payload sizes differ: {sorted(payload_sizes)}"
        )
    for metric in ("arrow_payload_bytes", "external_html_bytes"):
        values = {int(result[metric]) for result in measured}
        if len(values) != 1:
            raise RuntimeError(
                f"Python repeat {metric} values differ: {sorted(values)}"
            )

    preparation = _summarize_worker_results(
        measured, "legacy_renderer_preparation_seconds"
    )
    plotly_construction = _summarize_worker_results(
        measured, "plotly_construction_seconds"
    )
    legacy_total = _summarize_worker_results(measured, "legacy_renderer_total_seconds")
    scene_compile = {**preparation, "semantics": _SCENE_COMPILE_SEMANTICS}

    ordinary_chart = None
    if ordinary_points is not None:
        if ordinary_points <= 0:
            raise ValueError("ordinary_points must be positive")
        ordinary = _run_python_samples(
            ordinary_points, repeats, repeat_timeout_seconds, label="Ordinary chart"
        )
        ordinary_chart = {
            **_summarize_worker_results(ordinary, "legacy_renderer_total_seconds"),
            "point_count": ordinary_points,
            "raw_repetitions": ordinary,
        }

    plot_type_coverage = run_recorded_plot_type_coverage()
    plot_type_coverage["browser"] = plot_type_browser
    result = {
        "external_control": external_control,
        "measurement_contracts": {
            name: {
                **_delivery_contract(
                    point_count if name != "ordinary_chart" else ordinary_points,
                    native=False,
                ),
                "lifecycle": [
                    "compile",
                    "figure",
                    "external_export",
                    "provider_cache",
                    "figure_json",
                ],
            }
            for name in ("scene_compile", "peak_rss", "ordinary_chart")
        },
        "arrow_payload_bytes": int(measured[0]["arrow_payload_bytes"]),
        "artifact_role": "candidate",
        "browser": browser,
        "environment": _environment(browser),
        "external_html_bytes": int(measured[0]["external_html_bytes"]),
        "legacy_renderer_preparation": preparation,
        "legacy_renderer_total": legacy_total,
        "native_catalog": native_catalog,
        "native_pipeline": native_pipeline,
        "payload_bytes": payload_sizes.pop(),
        "peak_rss_mb": max(float(item["peak_rss_mb"]) for item in measured),
        "plotly_construction": plotly_construction,
        "plot_type_coverage": plot_type_coverage,
        "point_count": point_count,
        "provenance": {
            "source": _current_source_provenance(),
            "workload": _workload_provenance(point_count, ordinary_points, repeats),
        },
        "scene_compile": scene_compile,
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "raw_repetitions": measured,
        "viewport_warm": {
            "median_ms": percentile(
                [value for item in measured for value in item["viewport_warm_ms"]], 50
            ),
            "p95_ms": percentile(
                [value for item in measured for value in item["viewport_warm_ms"]], 95
            ),
        },
    }
    if ordinary_chart is not None:
        result["ordinary_chart"] = ordinary_chart
    validate_benchmark_artifact(result)
    return result


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--points", type=int, default=974_153)
    parser.add_argument(
        "--point-matrix",
        type=str,
        default=None,
        help=(
            "comma-separated extra point counts; runs the full benchmark at "
            "each size and records a condensed size_matrix evidence block"
        ),
    )
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--ordinary-points", type=int)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--enforce", action="store_true")
    parser.add_argument("--repeat-timeout-seconds", type=float, default=300.0)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--python-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--external-control-worker", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--browser-fixture-worker", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument("--browser-fixture-output", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--native-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--delivery",
        choices=("external", "inline"),
        default="external",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--catalog-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--catalog-output", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--native-fixture-worker", action="store_true", help=argparse.SUPPRESS
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if args.external_control_worker:
        print(json.dumps(_run_external_control_worker(args.points), sort_keys=True))
        return
    if args.python_worker:
        print(json.dumps(_run_python_worker(args.points), sort_keys=True))
        return
    if args.browser_fixture_worker:
        if args.browser_fixture_output is None:
            raise SystemExit("--browser-fixture-output is required")
        print(
            json.dumps(
                _run_browser_fixture_worker(args.points, args.browser_fixture_output),
                sort_keys=True,
            )
        )
        return
    if args.native_worker:
        print(
            json.dumps(
                _run_native_worker(args.points, delivery=args.delivery),
                sort_keys=True,
            )
        )
        return
    if args.catalog_worker:
        print(json.dumps(_run_catalog_worker(args.catalog_output), sort_keys=True))
        return
    if args.native_fixture_worker:
        if args.browser_fixture_output is None:
            raise SystemExit("--browser-fixture-output is required")
        print(
            json.dumps(
                _run_native_fixture_worker(args.points, args.browser_fixture_output),
                sort_keys=True,
            )
        )
        return
    if args.output is None:
        raise SystemExit("--output is required")
    result = run_python_benchmark(
        args.points,
        args.repeats,
        repeat_timeout_seconds=args.repeat_timeout_seconds,
        ordinary_points=args.ordinary_points,
        evidence_directory=args.output.parent
        / (args.output.stem + ".sources")
        / str(args.points),
    )
    if args.point_matrix:
        matrix = {str(result["point_count"]): _condense_matrix_entry(result)}
        for raw_size in args.point_matrix.split(","):
            raw_size = raw_size.strip()
            if not raw_size:
                continue
            size = int(raw_size)
            if size == result["point_count"] or str(size) in matrix:
                continue
            print(f"Size-matrix run at {size} points: starting", flush=True)
            sub = run_python_benchmark(
                size,
                args.repeats,
                repeat_timeout_seconds=args.repeat_timeout_seconds,
                evidence_directory=args.output.parent
                / (args.output.stem + ".sources")
                / str(size),
            )
            matrix[str(size)] = _condense_matrix_entry(sub)
            print(f"Size-matrix run at {size} points: complete", flush=True)
        result["size_matrix"] = {
            "semantics": (
                "Condensed matched-workload summaries at each measured point "
                "count; every entry comes from a full run_python_benchmark "
                "at that size on the same host and source revision."
            ),
            "sizes": matrix,
        }
    if args.baseline is not None:
        before = json.loads(args.baseline.read_text(encoding="utf-8"))
        result["gate_report"] = build_gate_report(before, result)
    validate_benchmark_artifact(result)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if args.baseline is not None:
        gate_report = result["gate_report"]
        # Sidecar recomputable report: same content as the artifact block so
        # a reviewer can regenerate verdicts from the two artifacts alone.
        gate_path = args.output.with_suffix(".gates.json")
        gate_path.write_text(
            json.dumps(gate_report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"Gate report: {gate_path}", file=sys.stderr)
        failures = gate_report["failures"]
        if failures:
            print("Performance gate failures:", file=sys.stderr)
            print("\n".join(f"- {failure}" for failure in failures), file=sys.stderr)
            if args.enforce:
                raise SystemExit(1)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
