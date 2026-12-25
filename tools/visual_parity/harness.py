"""P4 visual-parity harness — version-controlled successor of
.superpowers/sdd/p4-evidence/p4-harness.py.

For each example stem:

1. copies examples/<stem>.py, rewrites the export target to .svg, runs it
   with the stock plot class -> native reference SVG
2. runs examples/interactive/<stem>_interactive.py -> interactive HTML
3. renders the HTML in headless Chromium at the figure CSS size:
   screenshots at initial/panned/zoomed/reset/resized, console log,
   leaf/trace counts, and business-identity hover/click probes whose
   expected source row and payload are recorded per navigation state
4. rasterizes the native SVG (cairosvg + same-engine Chrome wrapper) and
   pixel-diffs against the browser screenshot

Usage:
    python tools/visual_parity/harness.py <stem> [<stem> ...]
        [--evidence-root DIR] [--dpr 1] [--no-browser] [--no-svgref]
        [--contract=legacy-v1|source-transformed-v1]
        [--reuse-native-from=PRIOR_CASE_DIR] [--source-revision=LEGACY_LAUNCH_SHA]

The opt-in source-transformed-v1 contract binds unchanged original native
exports to unchanged paired inline HTML. It is generation-only B1 evidence;
actual-read provenance and physical transformed-reference validation stay pending.

Every artifact lands under <evidence-root>/<stem>/ with provenance bound
to the git revision the evidence was generated against.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import http.server
import json
import math
import os
import re
import subprocess
import sys
import threading
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, is_dataclass
from functools import partial
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
PORT = 8891
GENERATOR_RANDOM_SEED = 0

sys.path.insert(0, str(Path(__file__).resolve().parent))
# transformed_browser imports `tools.visual_parity.*` by package path, which
# needs the repo root on sys.path when this file runs as a script.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from input_data_provenance import compare_input_records
from judge import evidence_status, judge, merge_verdict, scene_expectation
from source_svg_reference import (
    SourceCapture,
    capture_native_exports,
    discover_examples,
    load_native_captures,
)


def run_script(
    script: Path,
    cwd: Path,
    log: Path,
    *,
    env: dict | None = None,
    import_root: Path | None = None,
    record_inputs_to: Path | None = None,
):
    inherit = env is not None
    if record_inputs_to is not None and not inherit:
        raise ValueError("record_inputs_to requires an inherited environment")
    env = (
        dict(env)
        if inherit
        else {
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "PYTHONPATH": str(ROOT / "src"),
            "STARPLOT_DATA_PATH": str(ROOT),
            "HOME": str(Path.home()),
            "PYTHONHASHSEED": str(GENERATOR_RANDOM_SEED),
        }
    )
    # Seed only disposable generator processes, not product defaults or example
    # source. runpy preserves future imports, __main__ and script argv semantics.
    if record_inputs_to is not None:
        target = Path(record_inputs_to)
        if not target.is_absolute():
            target = Path(cwd) / target
        bootstrap = (
            "import sys\nsys.modules['readline'] = None\n"
            "import random, runpy\nimport numpy as np\n"
            f"random.seed({GENERATOR_RANDOM_SEED})\n"
            f"np.random.seed({GENERATOR_RANDOM_SEED})\n"
            "sys.argv = sys.argv[1:]\n"
            + (f"sys.path.insert(0, {str(import_root)!r})\n" if import_root else "")
            + "from tools.visual_parity.input_data_provenance import record_input_data\n"
            f"with record_input_data({str(target)!r}, role='candidate', "
            f"script=sys.argv[0], seed={GENERATOR_RANDOM_SEED}):\n"
            "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
    else:
        bootstrap = (
            ("import sys; sys.modules['readline'] = None; " if inherit else "")
            + "import random, runpy, sys; import numpy as np; "
            f"random.seed({GENERATOR_RANDOM_SEED}); "
            f"np.random.seed({GENERATOR_RANDOM_SEED}); "
            "sys.argv = sys.argv[1:]; "
            + (f"sys.path.insert(0, {str(import_root)!r}); " if import_root else "")
            + "runpy.run_path(sys.argv[0], run_name='__main__')"
        )
    proc = subprocess.run(
        [PY, "-c", bootstrap, str(script)],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        timeout=900,
    )
    log.write_text(proc.stdout + "\n---STDERR---\n" + proc.stderr)
    return proc.returncode


def _sha_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _product_git(*args):
    project = Path(__file__).resolve().parents[2]
    return subprocess.check_output(["git", *args], cwd=project, text=True).strip()


def _product_trees(revision):
    return {
        path: _product_git("rev-parse", f"{revision}:{path}")
        for path in ("src", "examples")
    }


def product_source_provenance() -> dict:
    """Bind product bytes independently of evidence-only/docs commits."""
    revision = _product_git("rev-parse", "HEAD")
    dirty = _product_git(
        "status", "--porcelain=v1", "--untracked-files=all", "--", "src", "examples"
    )
    return {"revision": revision, "trees": _product_trees(revision), "product_dirty": bool(dirty)}


def _plain(value):
    """JSON-shaped dataclass values, including frozen source snapshot mappings."""
    if is_dataclass(value):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


@dataclass(frozen=True)
class OutputBinding:
    capture: SourceCapture
    html_path: str
    html_sha256: str
    source_snapshot_sha256: str


def bind_outputs(
    captures: tuple[SourceCapture, ...], candidate_dir: Path
) -> tuple[OutputBinding, ...]:
    """Bind the complete runtime export sequence, never a first-sorted file.

    A binding proves artifact association only. It does not establish actual
    astronomy/font input consumption or physical browser/reference correctness.
    """
    if not captures:
        raise ValueError("empty source capture set")
    candidate_dir = Path(candidate_dir).resolve(strict=True)
    if not candidate_dir.is_dir():
        raise ValueError("candidate output directory is not a directory")
    source = captures[0].source
    if len(captures) != len(source.outputs):
        raise ValueError("incomplete or duplicate source capture set")
    native_dir = Path(captures[0].svg_path).parent.resolve(strict=True)
    snapshot = native_dir / "source-capture.json"
    provenance = json.loads((native_dir / "source-provenance.json").read_text())
    snapshot_sha = _sha_file(snapshot)
    if (
        provenance.get("snapshot_sha256") != snapshot_sha
        or provenance.get("source") != _plain(source)
        or provenance.get("seed") != GENERATOR_RANDOM_SEED
    ):
        raise ValueError("source snapshot/provenance mismatch")
    rows = json.loads(snapshot.read_text())
    if len(rows) != len(captures):
        raise ValueError("source snapshot count mismatch")
    bindings, expected, resolved = [], set(), set()
    for index, (capture, row) in enumerate(zip(captures, rows, strict=True)):
        snapshot_fields = {f.name for f in fields(capture)} - {
            "source",
            "seed",
            "svg_bytes",
        }
        if set(row) != snapshot_fields:
            raise ValueError("incomplete source snapshot row")
        if (
            capture.ordinal != index
            or capture.source != source
            or capture.seed != GENERATOR_RANDOM_SEED
            or Path(capture.svg_path).parent.resolve() != native_dir
        ):
            raise ValueError("source capture identity/seed mismatch")
        for key, value in row.items():
            actual = getattr(capture, key)
            if key == "svg_path":
                actual = Path(actual).name
            if _plain(actual) != value:
                raise ValueError(f"source snapshot field mismatch: {key}")
        svg = Path(capture.svg_path)
        if (
            not svg.resolve(strict=True).is_relative_to(native_dir)
            or _sha_file(svg) != capture.svg_sha256
            or hashlib.sha256(capture.svg_bytes).hexdigest() != capture.svg_sha256
        ):
            raise ValueError("source SVG hash/containment mismatch")
        filename = Path(capture.runtime_filename)
        if filename.is_absolute() or ".." in filename.parts or not filename.name:
            raise ValueError("source output must be a safe relative path")
        relative = filename.with_suffix(".html")
        html = candidate_dir / relative
        if relative in expected:
            raise ValueError("duplicate HTML output mapping")
        expected.add(relative)
        if not html.is_file():
            raise ValueError(f"missing HTML output: {relative}")
        target = html.resolve(strict=True)
        if not target.is_relative_to(candidate_dir) or target in resolved:
            raise ValueError("HTML output containment/unique mapping failure")
        resolved.add(target)
        if not html.read_bytes().strip():
            raise ValueError(f"empty HTML output: {relative}")
        bindings.append(
            OutputBinding(capture, str(html), _sha_file(html), snapshot_sha)
        )
    generated = {
        p.relative_to(candidate_dir)
        for p in candidate_dir.rglob("*")
        if p.suffix.lower() == ".html"
    }
    if generated != expected:
        raise ValueError(
            f"unexpected generated HTML: {sorted(map(str, generated - expected))}"
        )
    return tuple(bindings)


_BROWSER_POLICIES = {
    "h4-real-v1": {
        "identity_selector": "bounded_stratified_selector",
        "crop_box_provider": "derived_crop_boxes",
        "resize_target": (3600, 3000),
        "opposite_resize_target": (3000, 3600),
    },
    "h5-family-v1": {
        "identity_selector": "bounded_stratified_selector",
        "crop_box_provider": "derived_crop_boxes",
        "resize_target_fn": "derived_resize_targets",
        "dprs_fn": "h5_dprs",
        "offline_gate": True,
        "delivery": True,
        "dpr2_representatives": "H5_DPR2_REPRESENTATIVES",
    },
    # v2 adds the nearest-datum ambiguity selector (binary-star sibling rows
    # ~0.4px apart flip between SVG topmost and Plotly nearest hover).
    "h5-family-v2": {
        "identity_selector": "bounded_stratified_selector_v2",
        "crop_box_provider": "derived_crop_boxes",
        "resize_target_fn": "derived_resize_targets",
        "dprs_fn": "h5_dprs",
        "offline_gate": True,
        "delivery": True,
        "dpr2_representatives": "H5_DPR2_REPRESENTATIVES",
    },
}
_BROWSER_POLICIES["h5-family-v3"] = {
    **_BROWSER_POLICIES["h5-family-v2"],
    "identity_selector": "bounded_stratified_selector_v3",
}
_BROWSER_POLICIES["h5-celestial-path-v1"] = {
    **_BROWSER_POLICIES["h5-family-v2"],
    "identity_selector": "celestial_path_selector",
}


def bind_delivery_reference_points(capture, cells, targets):
    """Carry independently measured inline reference hits into delivery probes."""
    import browser_policies

    from tools.visual_parity.delivery_probe import (
        _GROUND_EXAMPLE,
        _GROUND_NEGATIVE_TARGETS,
        _validate_ground_reference,
    )

    initial = next(
        (
            cell
            for cell in cells
            if tuple(cell["key"][1:]) == (capture.ordinal, "inline", 1, "initial")
        ),
        None,
    )
    if initial is None:
        return targets
    visible = {
        probe["source_route"]: probe["expected_css"]
        for probe in initial["identity"]
        if probe["observed_event"]["type"] == "hover"
    }
    example = initial["key"][0]
    negative_by_route = {}
    for field, (_, route) in _GROUND_NEGATIVE_TARGETS.items():
        if field not in initial:
            continue
        if example != _GROUND_EXAMPLE:
            raise ValueError("ground proof belongs only to Horizon Gradient")
        negative_by_route[str(route)] = (field, initial[field])
    bound = []
    for target in targets:
        route = target["source_route"]
        if route in negative_by_route:
            if route in visible:
                raise ValueError(f"conflicting positive and negative source proof: {route}")
            field, proof = negative_by_route.pop(route)
            _validate_ground_reference(example, target, field, proof)
            bound.append({
                **target,
                "reference_source_point": browser_policies.source_point_from_reference(
                    capture, initial, proof["point"]
                ),
                "ground_negative_reference": {"field": field, "proof": proof},
            })
        elif route in visible:
            bound.append({
                **target,
                "reference_source_point": browser_policies.source_point_from_reference(
                    capture, initial, visible[route]
                ),
            })
        else:
            # A missing proof is not permission to treat a pinned hidden
            # target as an ordinary positive center probe (or to drop it).
            if example == _GROUND_EXAMPLE and route in {
                str(route) for _, route in _GROUND_NEGATIVE_TARGETS.values()
            }:
                raise ValueError(f"missing independent ground source proof: {route}")
            bound.append(target)
    if negative_by_route:
        raise ValueError("pinned ground targets were dropped from delivery selection")
    return bound


def _reuse_product_origin(generation, current, source_revision):
    """Only committed changes confined to the interactive package are reusable."""
    if current["product_dirty"]:
        raise ValueError("native reuse requires clean committed product source")
    if "product_source_start" in generation or "product_source_end" in generation:
        start = generation.get("product_source_start", {})
        end = generation.get("product_source_end", {})
        if (
            generation.get("product_source_clean_stable") is not True
            or start.get("product_dirty") is not False
            or end.get("product_dirty") is not False
            or start.get("trees") != end.get("trees")
            or start.get("trees") != _product_trees(start["revision"])
            or end.get("trees") != _product_trees(end["revision"])
        ):
            raise ValueError("original native generation lacks clean stable product trees")
        if source_revision is not None:
            raise ValueError("source-revision is only permitted for legacy generation")
        recorded = end
    elif source_revision is not None:
        if not re.fullmatch(r"[0-9a-f]{7,40}", source_revision):
            raise ValueError("legacy source-revision must be a Git commit SHA")
        revision = _product_git("rev-parse", "--verify", "--end-of-options", f"{source_revision}^{{commit}}")
        recorded = {
            "revision": revision,
            "trees": _product_trees(revision),
            "legacy_revision_supplied": True,
        }
    else:
        raise ValueError("legacy native generation requires an explicit source-revision")
    if current["trees"] != _product_trees(current["revision"]):
        raise ValueError("current product tree receipt does not match its revision")
    changed = list(filter(None, _product_git(
        "diff", "--name-only", "--no-renames", "-z",
        recorded["revision"], current["revision"], "--", "src", "examples",
    ).split("\0")))
    if (
        recorded["trees"]["examples"] != current["trees"]["examples"]
        or any(not path.startswith("src/starplot/interactive/") for path in changed)
        or (recorded["trees"] != current["trees"] and not changed)
    ):
        raise ValueError("native reuse refused: noninteractive product or example source changed")
    return recorded, changed


def _verify_reader_identity(manifest, role, script, digest, seed):
    if (
        manifest.get("role") != role
        or type(manifest.get("seed")) is not int
        or manifest["seed"] != seed
        or manifest.get("script") != {"path": str(script.resolve()), "sha256": digest}
    ):
        raise ValueError(f"{role} input record is not bound to the expected source and seed")


def _prepare_native_reuse(prior, case, current, source_revision):
    """Validate an immutable original capture; never rerun or write into it."""
    generation_path = prior / "generation.json"
    generation_bytes = generation_path.read_bytes()
    generation = json.loads(generation_bytes)
    generation_sha = hashlib.sha256(generation_bytes).hexdigest()
    seed = GENERATOR_RANDOM_SEED
    if (
        generation.get("contract") != "source-transformed-v1"
        or generation.get("native_reuse") is not None
        or generation.get("generator_rc") != {"native": 0, "interactive": 0}
        or generation.get("source_files_unchanged") is not True
        or generation.get("generation_error")
        or generation.get("source") != _plain(case)
        or type(generation.get("generator_random_seed")) is not int
        or generation["generator_random_seed"] != seed
    ):
        raise ValueError("original native generation/source binding does not verify")
    recorded, changed = _reuse_product_origin(generation, current, source_revision)
    native, candidate = prior / "native", prior / "candidate"
    if any(
        p.is_symlink() or not p.resolve(strict=True).is_relative_to(prior)
        for p in (native, candidate, generation_path)
    ):
        raise ValueError("original native evidence must be contained and not reused")
    native_manifest = native / "source-input-data.json"
    candidate_manifest = candidate / "candidate-input-data.json"
    if any(p.is_symlink() or not p.resolve(strict=True).is_relative_to(prior)
            for p in (native_manifest, candidate_manifest,
                      native / "source-capture.json", native / "source-provenance.json")):
        raise ValueError("original native manifest or snapshot is not contained")
    proof = generation["actual_read_provenance"]
    source_sha = _sha_file(native_manifest)
    candidate_sha = _sha_file(candidate_manifest)
    if (
        proof.get("status") != "OBSERVED_READER_INPUTS_V1:PASS"
        or proof.get("source_manifest_sha256") != source_sha
        or proof.get("candidate_manifest_sha256") != candidate_sha
        or compare_input_records(native_manifest, candidate_manifest)["status"] != "PASS"
    ):
        raise ValueError("original reader-input evidence does not verify")
    source_inputs = json.loads(native_manifest.read_text())
    _verify_reader_identity(
        source_inputs, "source", ROOT / case.original, case.original_sha256, seed
    )
    _verify_reader_identity(
        json.loads(candidate_manifest.read_text()), "candidate",
        ROOT / case.interactive, case.interactive_sha256, seed
    )
    captures = load_native_captures(ROOT / case.original, native, seed)
    snapshot_sha = _sha_file(native / "source-capture.json")
    expected_html = set()
    for capture, saved in zip(captures, generation["bindings"], strict=True):
        filename = Path(capture.runtime_filename)
        relative = filename.with_suffix(".html")
        if filename.is_absolute() or ".." in filename.parts or relative in expected_html:
            raise ValueError("original native output path is unsafe or duplicate")
        expected_html.add(relative)
        html = candidate / relative
        if (
            not html.resolve(strict=True).is_relative_to(candidate)
            or Path(saved["html_path"]).resolve(strict=True) != html.resolve()
            or Path(saved["source_svg"]).resolve(strict=True) != Path(capture.svg_path)
            or saved["ordinal"] != capture.ordinal
            or saved["receiver_ordinal"] != capture.receiver_ordinal
            or saved["receiver_names"] != list(capture.receiver_names)
            or saved["runtime_filename"] != capture.runtime_filename
            or saved["source_svg_sha256"] != capture.svg_sha256
            or saved["source_snapshot_sha256"] != snapshot_sha
            or saved["html_sha256"] != _sha_file(html)
        ):
            raise ValueError("original native output binding mismatch")
    if expected_html != {
        p.relative_to(candidate) for p in candidate.rglob("*")
        if p.suffix.lower() == ".html"
    }:
        raise ValueError("original candidate output inventory differs")
    if _sha_file(generation_path) != generation_sha:
        raise ValueError("original generation changed during validation")
    return captures, {
        "original_evidence": str(prior),
        "native_directory": str(native),
        "generation_sha256": generation_sha,
        "source_provenance_sha256": _sha_file(native / "source-provenance.json"),
        "source_snapshot_sha256": snapshot_sha,
        "source_manifest_sha256": source_sha,
        "prior_candidate_manifest_sha256": candidate_sha,
        "source_svg_sha256": [capture.svg_sha256 for capture in captures],
        "original_product": recorded,
        "current_product": current,
        "changed_interactive_paths": changed,
        "seed": seed,
        "original_source_data_locator": source_inputs.get("settings_context", {}).get("STARPLOT_DATA_PATH"),
        "mode": "reused-read-only-native-capture",
    }


def _compare_reused_inputs(source_manifest, candidate_manifest, case, proof):
    if _sha_file(source_manifest) != proof["source_manifest_sha256"]:
        raise ValueError("original source input manifest changed during reuse")
    source = json.loads(source_manifest.read_text())
    candidate = json.loads(candidate_manifest.read_text())
    _verify_reader_identity(
        candidate, "candidate", ROOT / case.interactive,
        case.interactive_sha256, proof["seed"],
    )
    comparison = compare_input_records(source, candidate)
    # A past native render is only a reference in the same execution context.
    # Prior source and new candidate work directories necessarily differ; the
    # observer's ambient search list records those paths separately.
    for key in ("settings_context", "runtime"):
        if source.get(key) != candidate.get(key):
            comparison["differences"].append(f"reused native {key} differs")
    def ambient(manifest):
        return [{key: value for key, value in row.items() if key != "searched"}
                for row in manifest.get("ambient_context", [])]
    if ambient(source) != ambient(candidate):
        comparison["differences"].append("reused native ambient context differs")
    if comparison["differences"] and comparison["status"] == "PASS":
        comparison["status"] = "FAIL"
    return comparison


def _run_transformed_example(
    stem: str,
    evidence_root: Path,
    *,
    transport: str,
    browser: bool,
    browser_policy: str | None = None,
    reuse_native_from: Path | None = None,
    source_revision: str | None = None,
) -> dict:
    """B1 generation + provenance; optional browser matrix; C/D remain missing."""
    if transport != "inline":
        raise ValueError("source-transformed-v1 implements inline generation only")
    if browser_policy is not None and browser_policy not in _BROWSER_POLICIES:
        raise ValueError(f"unknown browser policy: {browser_policy}")
    inventory = discover_examples(ROOT)
    case = next(
        (c for c in inventory.cases if c.original == f"examples/{stem}.py"), None
    )
    if case is None:
        raise ValueError(f"no exact inventoried original: {stem}")
    configured = os.environ.get("STARPLOT_DATA_PATH")
    locator = Path(configured if configured is not None else ROOT).resolve()
    if not locator.is_dir() or not os.access(locator, os.R_OK | os.X_OK):
        raise ValueError(f"invalid Starplot data locator: {locator}")
    evidence = (Path(evidence_root) / f"{stem}-source-transformed-v1").resolve()
    prior = Path(reuse_native_from).resolve(strict=True) if reuse_native_from is not None else None
    if source_revision is not None and prior is None:
        raise ValueError("source-revision requires native reuse")
    if prior is not None and (evidence.is_relative_to(prior) or prior.is_relative_to(evidence)):
        raise ValueError("native reuse output must be separate from immutable evidence")
    evidence.mkdir(parents=True, exist_ok=False)
    original, paired = ROOT / case.original, ROOT / case.interactive
    record = {
        "contract": "source-transformed-v1",
        "source": asdict(case),
        "inventory": asdict(inventory),
        "fingerprint_scope": "exact inventoried source files, not actual consumed input bytes",
        "generator_random_seed": GENERATOR_RANDOM_SEED,
        "generator_rc": {"native": None, "interactive": None},
        "generator_logs": {
            "native": str(evidence / "native/capture.log"),
            "interactive": str(evidence / "candidate/interactive.log"),
        },
        "environment": {
            "configured_data_locator": configured,
            "bound_data_locator": str(locator),
            "source_data_locator": str(locator),
            "candidate_data_locator": str(locator),
            "starplot_settings": {
                k: v for k, v in os.environ.items() if k.startswith("STARPLOT_")
            },
        },
        "actual_read_provenance": None,
        "browser": "NOT_RUN",
        "browser_requested": browser,
        "scope_complete": False,
        "missing_obligations": ["B2", "C", "D"],
        "bindings": [],
        "product_source_start": product_source_provenance(),
    }
    touched = ("STARPLOT_DATA_PATH", "PYTHONHASHSEED")
    previous = {key: os.environ.get(key) for key in touched}
    try:
        os.environ["STARPLOT_DATA_PATH"] = str(locator)
        os.environ["PYTHONHASHSEED"] = str(GENERATOR_RANDOM_SEED)
        if prior is None:
            captures = capture_native_exports(
                original,
                evidence / "native",
                seed=GENERATOR_RANDOM_SEED,
                record_inputs=True,
            )
            record["generator_rc"]["native"] = 0
        else:
            captures, reuse = _prepare_native_reuse(
                prior, case, record["product_source_start"], source_revision
            )
            # Preserve downstream native/ lookups without copying gigabytes or
            # pretending the original generator ran in this receipt.
            (evidence / "native").symlink_to(prior / "native", target_is_directory=True)
            record["native_reuse"] = reuse
            record["environment"]["source_data_locator"] = reuse["original_source_data_locator"]
        candidate = evidence / "candidate"
        candidate.mkdir(exist_ok=False)
        env = os.environ.copy()
        # ROOT may be a temporary inventory fixture; imports must still use this
        # harness's actual product checkout, as the native helper already does.
        project = Path(__file__).resolve().parents[2]
        env["PYTHONPATH"] = os.pathsep.join(
            (str(project), str(project / "src"), env.get("PYTHONPATH", ""))
        )
        rc = run_script(
            paired,
            candidate,
            candidate / "interactive.log",
            env=env,
            import_root=paired.parent,
            record_inputs_to=candidate / "candidate-input-data.json",
        )
        record["generator_rc"]["interactive"] = rc
        if rc:
            raise RuntimeError(f"interactive generator failed: {rc}")
        bindings = bind_outputs(captures, candidate)
        after_candidate = product_source_provenance() if prior is not None else None
        if prior is not None and (
            any(b.source_snapshot_sha256 != reuse["source_snapshot_sha256"] for b in bindings)
            or _sha_file(prior / "generation.json") != reuse["generation_sha256"]
            or _sha_file(prior / "native/source-provenance.json") != reuse["source_provenance_sha256"]
            or after_candidate["product_dirty"]
            or after_candidate["trees"] != record["product_source_start"]["trees"]
        ):
            raise ValueError("native reuse source or product changed during generation")
        record["bindings"] = [
            {
                "ordinal": b.capture.ordinal,
                "receiver_ordinal": b.capture.receiver_ordinal,
                "receiver_names": b.capture.receiver_names,
                "runtime_filename": b.capture.runtime_filename,
                "source_svg": b.capture.svg_path,
                "source_svg_sha256": b.capture.svg_sha256,
                "source_snapshot_sha256": b.source_snapshot_sha256,
                "html_path": b.html_path,
                "html_sha256": b.html_sha256,
            }
            for b in bindings
        ]
    except Exception as exc:  # noqa: BLE001
        record["generation_error"] = f"{type(exc).__name__}: {exc}"
        if record["generator_rc"]["native"] is None and "native_reuse" not in record:
            record["native_failure_rc_status"] = (
                "native reuse refused before candidate generation" if prior is not None
                else "not exposed by capture_native_exports"
            )
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        record["source_files_unchanged"] = all(
            path.is_file() and _sha_file(path) == expected
            for path, expected in (
                (original, case.original_sha256),
                (paired, case.interactive_sha256),
            )
        )
        if not record["source_files_unchanged"]:
            record["generation_error"] = "source inputs mutated during generation"
    provenance = {"status": "OBSERVED_READER_INPUTS_V1:BLOCKED"}
    if record.get("generation_error"):
        provenance["reason"] = record["generation_error"]
    else:
        try:
            source_manifest = evidence / "native" / "source-input-data.json"
            candidate_manifest = candidate / "candidate-input-data.json"
            comparison = (
                _compare_reused_inputs(source_manifest, candidate_manifest, case, reuse)
                if prior is not None else compare_input_records(source_manifest, candidate_manifest)
            )
            provenance = {
                "status": f"OBSERVED_READER_INPUTS_V1:{comparison['status']}",
                "source_manifest_sha256": _sha_file(source_manifest),
                "candidate_manifest_sha256": _sha_file(candidate_manifest),
                "comparison": comparison,
            }
        except Exception as exc:  # noqa: BLE001
            provenance["reason"] = f"{type(exc).__name__}: {exc}"
    record["actual_read_provenance"] = provenance
    browser_result = None
    if (
        browser
        and not record.get("generation_error")
        and provenance["status"].endswith(":PASS")
        and record["source_files_unchanged"]
    ):
        policy = _BROWSER_POLICIES.get(browser_policy, {})
        try:
            import browser_policies
            import transformed_browser

            if policy.get("resize_target_fn"):
                rt, ort = getattr(
                    browser_policies, policy["resize_target_fn"]
                )(captures[0])
            else:
                rt = policy.get("resize_target", (680, 520))
                ort = policy.get("opposite_resize_target", (520, 680))
            dprs = (
                getattr(browser_policies, policy["dprs_fn"])(stem)
                if policy.get("dprs_fn")
                else (1, 2)
            )
            matrix = transformed_browser.run_matrix(
                captures,
                bindings,
                evidence / "browser",
                resize_target=rt,
                opposite_resize_target=ort,
                dprs=dprs,
                offline_gate=bool(policy.get("offline_gate")),
                identity_selector=getattr(
                    browser_policies, policy["identity_selector"], None
                )
                if policy.get("identity_selector")
                else None,
                crop_box_provider=getattr(
                    browser_policies, policy["crop_box_provider"], None
                )
                if policy.get("crop_box_provider")
                else None,
            )
            vp = (
                max(1100, math.ceil(captures[0].width) + 240, rt[0] + 240),
                max(1000, math.ceil(captures[0].height) + 240, rt[1] + 240),
            )
            unmodified_reset = transformed_browser.verify_unmodified_doubleclick_reset(
                Path(bindings[0].html_path),
                viewport=vp,
                offline_gate=bool(policy.get("offline_gate")),
            )
            browser_result = {
                "status": matrix["status"]["status"],
                "evidence_status": matrix["status"],
                "browser_version": matrix["browser_version"],
                "policy": browser_policy or "default-all-targets",
                "evidence": str(evidence / "browser" / "browser-evidence.json"),
                "unmodified_doubleclick_reset": unmodified_reset,
            }
            if unmodified_reset.get("external_requests"):
                browser_result["status"] = "UNVERIFIED"
            if policy.get("delivery") and stem in getattr(
                browser_policies,
                policy.get("dpr2_representatives", ""),
                (),
            ):
                import delivery_probe

                delivery_dir = evidence / "delivery"
                export = delivery_probe.run_delivery_export(
                    paired,
                    delivery_dir,
                    env=env,
                    log=delivery_dir / "delivery-export.log",
                    expected_scene_hashes=delivery_probe.inline_scene_hashes(bindings),
                    seed=GENERATOR_RANDOM_SEED,
                )
                deliv_targets = list(
                    getattr(browser_policies, policy["identity_selector"])(
                        captures[0],
                        transformed_browser._extract_source_targets(captures[0]),
                    )
                ) if policy.get("identity_selector") else []
                deliv_targets = bind_delivery_reference_points(
                    captures[0], matrix["records"]["cells"], deliv_targets
                )
                delivery_evidence = {}
                if export["runner_rc"] == 0 and export["html"]:
                    delivery_evidence = delivery_probe.verify_delivery_initial(
                        delivery_dir / export["html"][0],
                        captures[0],
                        deliv_targets,
                        delivery_dir,
                        viewport=vp,
                    )
                else:
                    delivery_evidence = {
                        "status": "FAIL",
                        "errors": ["delivery export did not produce html/scene bundle"],
                    }
                browser_result["delivery"] = {
                    "export": export,
                    "evidence": delivery_evidence,
                }
                if (
                    export["runner_rc"] != 0
                    or export.get("delivery_error")
                    or not export.get("same_scene")
                    or delivery_evidence.get("status") == "FAIL"
                    or delivery_evidence.get("errors")
                    or delivery_evidence.get("external_requests")
                ):
                    # Delivery evidence failure degrades the run's automated
                    # status like a missing obligation class: fail-closed.
                    browser_result["status"] = "UNVERIFIED"
        except Exception as exc:  # noqa: BLE001
            browser_result = {
                "status": "FAIL",
                "policy": browser_policy or "default-all-targets",
                "error": f"{type(exc).__name__}: {exc}",
            }
    record["product_source_end"] = product_source_provenance()
    start, end = record["product_source_start"], record["product_source_end"]
    record["product_source_clean_stable"] = (
        not start["product_dirty"]
        and not end["product_dirty"]
        and start["trees"] == end["trees"]
    )
    reuse_error = None
    if prior is not None:
        if not record["product_source_clean_stable"]:
            reuse_error = "native reuse product source changed or was dirty"
        elif "native_reuse" in record:
            try:
                if (
                    (evidence / "native").resolve(strict=True) != prior / "native"
                    or _sha_file(prior / "generation.json") != reuse["generation_sha256"]
                    or _sha_file(prior / "native/source-provenance.json") != reuse["source_provenance_sha256"]
                    or _sha_file(prior / "native/source-input-data.json") != reuse["source_manifest_sha256"]
                    or _sha_file(prior / "native/source-capture.json") != reuse["source_snapshot_sha256"]
                    or any(_sha_file(Path(capture.svg_path)) != capture.svg_sha256 for capture in captures)
                ):
                    raise ValueError("original native evidence changed")
                reuse["verified_at_end"] = True
            except (OSError, ValueError) as exc:
                reuse_error = f"native reuse evidence no longer verifies: {exc}"
                reuse["verified_at_end"] = False
    if reuse_error:
        record["generation_error"] = reuse_error
        provenance["status"] = "OBSERVED_READER_INPUTS_V1:BLOCKED"
        provenance["reason"] = record["generation_error"]
        if isinstance(browser_result, dict) and browser_result["status"] != "FAIL":
            browser_result["status"] = "UNVERIFIED"
    record["browser"] = browser_result if browser_result is not None else "NOT_RUN"
    record["missing_obligations"] = (
        ["B2", "C", "D"] if provenance["status"].endswith(":BLOCKED") else ["C", "D"]
    )
    if isinstance(browser_result, dict) and browser_result["status"] != "FAIL":
        reason = (
            f"reader-input provenance {provenance['status']}; "
            f"browser matrix {browser_result['status']} "
            f"(policy={browser_result['policy']}, "
            f"chrome={browser_result['browser_version']}); "
            "product acceptance awaits human review"
        )
    elif isinstance(browser_result, dict):
        reason = (
            f"reader-input provenance {provenance['status']}; "
            f"browser matrix failed: {browser_result['error']}"
        )
    else:
        reason = record.get(
            "generation_error",
            f"reader-input provenance {provenance['status']}; "
            "physical/reference runner pending",
        )
    verdict = {
        "verdict": "UNVERIFIED",
        "scope_complete": False,
        "missing_obligations": list(record["missing_obligations"]),
        "reason": reason,
    }
    record["verdict"] = verdict
    record_path = evidence / "generation.json"
    record_path.write_text(json.dumps(record, indent=2))
    (evidence / "verdict.json").write_text(json.dumps(verdict, indent=2))
    return {"stem": stem, "verdict": verdict, "record_path": str(record_path)}


def _legacy_source(example: Path) -> str:
    # Legacy generators run from the evidence directory. Keep the overlay's
    # input relative to its original script while exports stay under evidence.
    return example.read_text().replace("Path(__file__)", f"Path({str(example.resolve())!r})")


def make_svg_source(example: Path, out: Path):
    """Copy of the original that exports SVG *and* keeps the raster export.

    Rewriting ``.export("x.png")`` to SVG alone breaks examples whose tail
    post-processes the raster file (e.g. ``Image.open("x.png")`` in
    map_milky_way_stars): the SVG lands but the script still exits non-zero,
    which would make a clean reference look like a generator failure.  Emit
    both targets so the reference SVG exists *and* the script completes.
    """
    text = _legacy_source(example)
    text = re.sub(
        r'(\w+)\.export\("([^"]+)\.(png|jpg)"\)',
        r'\1.export("\2.svg"); \1.export("\2.\3")',
        text,
    )
    out.write_text(text)


def make_interactive_source(example: Path, out: Path, transport: str):
    """Copy of the interactive example with only the export transport swapped.

    ``transport`` is ``inline`` (as written), ``external`` (Arrow beside the
    HTML + directory-vendored libs, served over HTTP), or ``remote`` (manifest
    + Arrow under a served asset root).  Geometry, data and style calls are
    untouched - this swaps how the same scene reaches the browser, nothing
    else.
    """
    text = _legacy_source(example)
    if transport == "inline":
        out.write_text(text)
        return
    if transport == "external":
        text = re.sub(r'data_mode\s*=\s*"[^"]+"', 'data_mode="external"', text)
        text = re.sub(r'library_mode\s*=\s*"[^"]+"', 'library_mode="directory"', text)
    elif transport == "remote":
        # Remote pages fetch their manifest + Arrow from a URL, so emit the
        # scene bundle once via an external export, then overwrite the HTML
        # with a remote page whose data_url points at that bundle over the
        # harness's loopback HTTP server.  Inline libs keep the page offline.
        m = re.search(r'(?<![\w.])([A-Za-z_]\w*)\.export_html\("([^"]+)"[^)]*\)', text)
        assert m, "no export_html call found"
        receiver, html_name = m.groups()
        scene_name = Path(html_name).with_suffix(".scene").name
        replacement = (
            f'{receiver}.export_html("{html_name}", data_mode="external",'
            f' library_mode="directory")\n'
            f'{receiver}.export_html("{html_name}", data_mode="remote",'
            f' data_url="http://127.0.0.1:{PORT}/{scene_name}/manifest.json",'
            f' library_mode="inline")'
        )
        text = text[: m.start()] + replacement + text[m.end() :]
    else:
        raise ValueError(f"unknown transport {transport!r}")
    out.write_text(text)


class _Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(directory: Path, port: int):
    handler = partial(http.server.SimpleHTTPRequestHandler, directory=directory)
    server = _Server(("127.0.0.1", port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def rasterize(svg: Path, png: Path, width: float, height: float):
    import cairosvg

    cairosvg.svg2png(
        url=str(svg),
        write_to=str(png),
        output_width=int(width + 0.5),
        output_height=int(height + 0.5),
    )


def diff_images(a: Path, b: Path, diff_out: Path, background="#ffffff"):
    from PIL import Image, ImageChops

    def flatten(im: Image.Image) -> Image.Image:
        if im.mode in ("RGBA", "LA"):
            bg = Image.new("RGBA", im.size, background)
            im = Image.alpha_composite(bg, im.convert("RGBA"))
        return im.convert("RGB")

    ia = flatten(Image.open(a))
    ib = flatten(Image.open(b))
    if ia.size != ib.size:
        # <=2px deltas are clip-rounding noise; crop to the common box.
        if abs(ia.width - ib.width) <= 2 and abs(ia.height - ib.height) <= 2:
            w, hh = min(ia.width, ib.width), min(ia.height, ib.height)
            ia, ib = ia.crop((0, 0, w, hh)), ib.crop((0, 0, w, hh))
        else:
            return {"size_mismatch": [ia.size, ib.size]}
    diff = np.asarray(ImageChops.difference(ia, ib), dtype=np.int16)
    maxc = diff.max(axis=2)
    stats = {
        "max_channel_diff": int(maxc.max()),
        "mean_diff": float(maxc.mean()),
        "pct_pixels_gt10": float((maxc > 10).mean() * 100),
        "pct_pixels_gt30": float((maxc > 30).mean() * 100),
        "pct_pixels_gt80": float((maxc > 80).mean() * 100),
    }
    Image.fromarray(np.clip(maxc * 4, 0, 255).astype(np.uint8)).save(diff_out)
    return stats


def semantic_crops(
    ref_png: Path, browser_png: Path, diff_png: Path, out_dir: Path
) -> list[dict]:
    """Full-resolution semantic crops for human visual review.

    When the whole-image diff is non-trivial, downscaled review hides the
    actual failure mode (size quantization, coverage, antialiasing,
    compositing).  Splits the frame into quadrants plus the densest
    256x256 diff hotspot and writes ``ref``/``browser``/``diff`` triples
    at native resolution so the reviewer reads pixels, not thumbnails.
    """
    from PIL import Image

    ref = Image.open(ref_png).convert("RGB")
    browser = Image.open(browser_png).convert("RGB")
    if ref.size != browser.size:
        # Same clip-rounding rule as diff_images: crop to the common box.
        if (
            abs(ref.width - browser.width) <= 2
            and abs(ref.height - browser.height) <= 2
        ):
            w0, h0 = min(ref.width, browser.width), min(ref.height, browser.height)
            ref, browser = ref.crop((0, 0, w0, h0)), browser.crop((0, 0, w0, h0))
        else:
            return []
    diff = Image.open(diff_png).convert("L").crop((0, 0, ref.width, ref.height))
    w, h = ref.size
    regions = {
        "nw": (0, 0, w // 2, h // 2),
        "ne": (w // 2, 0, w, h // 2),
        "sw": (0, h // 2, w // 2, h),
        "se": (w // 2, h // 2, w, h),
    }
    # Densest 256x256 hotspot: where the diff concentrates is where the
    # semantic question (coverage vs paint vs AA) gets answered.
    arr = np.asarray(diff, dtype=np.int16)
    cw, ch = min(256, w), min(256, h)
    if cw > 8 and ch > 8:
        grid_y, grid_x = np.mgrid[
            0 : h - ch + 1 : max(1, ch // 4), 0 : w - cw + 1 : max(1, cw // 4)
        ]
        best, best_score = (0, 0), -1.0
        for gy, gx in zip(grid_y.ravel(), grid_x.ravel()):
            score = float(arr[gy : gy + ch, gx : gx + cw].mean())
            if score > best_score:
                best, best_score = (gy, gx), score
        regions["hotspot"] = (best[1], best[0], best[1] + cw, best[0] + ch)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, box in regions.items():
        box = tuple(int(v) for v in box)
        ref.crop(box).save(out_dir / f"crop-{name}-ref.png")
        browser.crop(box).save(out_dir / f"crop-{name}-browser.png")
        diff.crop(box).save(out_dir / f"crop-{name}-diff.png")
        written.append({"region": name, "box": list(box)})
    return written


def provenance(*, transport: str, dpr: int, browser_version: str | None) -> dict:
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, check=False, text=True
        ).stdout.strip()

    return {
        "git_revision": git("rev-parse", "HEAD"),
        "tracked_dirty": bool(git("status", "--porcelain", "-uno")),
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "harness": str(Path(__file__).resolve().relative_to(ROOT)),
        "generator_random_seed": GENERATOR_RANDOM_SEED,
        "transport": transport,
        "dpr": dpr,
        "browser_version": browser_version,
        "python": sys.version.split()[0],
    }


def _source_manifest(evidence: Path, html_name: str) -> dict:
    """Resolve only the original inline or exact harness-owned sibling source.

    The export-shell locator must agree with the expected sibling bundle; no
    runtime metadata, directory search, or arbitrary remote fetch is authority.
    """
    from starplot.interactive.scene_manifest import parse_scene_manifest

    html = (evidence / html_name).read_text()
    inline = re.findall(
        r'<script[^>]*id="starplot-manifest"[^>]*>(.*?)</script>', html, re.DOTALL
    )
    locations = re.findall(
        r'const source=new StarplotScene\.(StaticSceneSource|RemoteSceneSource)'
        r'\(\{baseUrl:("(?:[^"\\]|\\.)*")', html
    )
    if inline:
        if len(inline) != 1 or locations:
            raise ValueError("ambiguous original manifest authority")
        raw = base64.b64decode(inline[0], validate=True)
    else:
        if len(locations) != 1:
            raise ValueError("absent or ambiguous original manifest locator")
        kind, encoded_url = locations[0]
        bundle = Path(html_name).with_suffix(".scene")
        expected = (f"{bundle.name}/" if kind == "StaticSceneSource" else
                    f"http://127.0.0.1:{PORT}/{bundle.name}/manifest.json")
        if json.loads(encoded_url) != expected:
            raise ValueError("original manifest locator does not match exact sibling bundle")
        raw = (evidence / bundle / "manifest.json").read_bytes()
    # Validate the canonical Scene checksum as well as the per-layer checksums
    # checked by _source_path_objects. Keep the original ordered wire metadata.
    parse_scene_manifest(raw)
    return json.loads(raw)


def _source_path_objects(evidence: Path, html_name: str, manifest: dict) -> list:
    """Read polygon authority from original export bytes, never runtime picks.

    Deliberately bounded to single-ring filled polygons with a unique native
    node and explicit polygon clip. Unsupported geometry fails closed.
    """
    import hashlib

    import pyarrow as pa

    html = (evidence / html_name).read_text()
    nodes = manifest.get("extensions", {}).get("native_display", {}).get("nodes", [])
    clips = {c["id"]: c for c in manifest.get("clips", [])}
    objects = []
    for index, layer in enumerate(manifest.get("layers", [])):
        if layer["kind"] != "polygon" or layer.get("interaction", "none") == "none":
            continue
        matching = [n for n in nodes if n.get("layer") == layer["id"]]
        if len(matching) != 1 or matching[0]["kind"] != "polygon":
            raise ValueError(f"ambiguous polygon node: {layer['id']}")
        clip = clips.get(layer.get("clip_id"))
        if not clip or clip["kind"] != "polygon":
            raise ValueError(f"unsupported polygon clip: {layer['id']}")
        inline = re.search(
            rf'<script[^>]*id="starplot-layer-{index}"[^>]*>(.*?)</script>', html, re.DOTALL
        )
        if inline:
            raw = base64.b64decode(inline[1])
        else:
            bundle = evidence / Path(html_name).with_suffix(".scene")
            raw = (bundle / layer["data_source"]["uri"]).read_bytes()
        if "sha256:" + hashlib.sha256(raw).hexdigest() != layer["content_hash"]:
            raise ValueError(f"polygon source hash mismatch: {layer['id']}")
        columns = pa.ipc.open_stream(raw).read_all().to_pydict()
        fields = layer.get("hover_fields", [])
        if "object_id" not in fields or any(not columns.get(f) for f in fields):
            raise ValueError(f"polygon source metadata absent: {layer['id']}")
        payload = [columns[f][0] for f in fields]
        if any(any(v != columns[f][0] for v in columns[f]) for f in fields):
            raise ValueError(f"mixed polygon source metadata: {layer['id']}")
        if not isinstance(payload[fields.index("object_id")], str) or not payload[fields.index("object_id")]:
            raise ValueError(f"invalid polygon source object id: {layer['id']}")
        if set(columns["polygon_id"]) != {0} or set(columns["ring_id"]) != {0}:
            raise ValueError(f"unsupported compound polygon: {layer['id']}")
        xy = []
        for axis in ("x", "y"):
            encoding = layer["coordinate_encoding"][axis]
            values = columns[axis]
            if encoding["kind"] == "relative-f32":
                values = [v * encoding["scale"] + encoding["origin"] for v in values]
            elif encoding["kind"] != "absolute-f64":
                raise ValueError(f"unsupported polygon encoding: {layer['id']}")
            xy.append(values)
        objects.append({
            "layer": layer["id"], "node": matching[0]["id"], "fields": fields,
            "payload": payload, "rings": [list(map(list, zip(*xy)))],
            "clip": clip["points"], "source_hash": layer["content_hash"],
            "polygon_id": 0,
        })
    return objects


_PATH_HELPERS_JS = """
    const ringContains = (ring, x, y) => {
        let inside = false;
        for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
            const a = ring[i], b = ring[j];
            if ((a[1] > y) !== (b[1] > y)
                && x < (b[0]-a[0])*(y-a[1])/(b[1]-a[1])+a[0]) inside = !inside;
        }
        return inside;
    };
    const sourceHit = (obj, screen) => {
        const ring = obj.rings[0].map(p => [xa._offset+xa.l2p(p[0]), ya._offset+ya.l2p(p[1])]);
        const clip = obj.clip.map(p => [xa._offset+xa.l2p(p[0]), ya._offset+ya.l2p(p[1])]);
        return ringContains(ring, ...screen) && ringContains(clip, ...screen);
    };
    const observedFill = (entry, screen) => {
        const path = entry.pathElement || (entry.leaf && entry.leaf.pathElement);
        const matrix = path && path.getScreenCTM();
        if (!path || !path.isConnected || !matrix || !path.isPointInFill) return false;
        const origin = gd.querySelector('.main-svg') || gd;
        const box = origin.getBoundingClientRect();
        const local = new DOMPoint(box.x+screen[0], box.y+screen[1]).matrixTransform(matrix.inverse());
        const style = getComputedStyle(path);
        return style.fill !== 'none' && Number(style.fillOpacity) > 0
            && Number(style.opacity) > 0 && path.isPointInFill(local);
    };
    const isolatedPath = (obj, screen) => {
        if (!sourceHit(obj, screen)) return false;
        if (sourcePaths.filter(other => sourceHit(other, screen)).length !== 1) return false;
        for (const entry of (gd._starplotGridPick?.entries || [])) {
            if (entry.kind === 'path' || !entry.x) continue;
            for (let i=0; i<entry.x.length; i++) {
                const x=xa._offset+xa.l2p(entry.x[i]), y=ya._offset+ya.l2p(entry.y[i]);
                if (Math.hypot(x-screen[0],y-screen[1]) <= (entry.size[i]+entry.lineWidth)/2+4) return false;
            }
        }
        return true;
    };
"""


# Page-side helpers shared by every probe.  The resolver maps a real
# Plotly event point back to a source row: pick traces index customdata by
# pointIndex; grid picks resolve through _gridPickRow semantics
# (entry.rows ? entry.rows[i] : i) against the retained field columns.
_PROBE_JS = """(sourcePaths = []) => {
    const gd = document.getElementById('starplot-chart');
    const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
    const l2p = (x, y) => [xa._offset + xa.l2p(x), ya._offset + ya.l2p(y)];
""" + _PATH_HELPERS_JS + """
    const pickGridRow = (entry, i) => entry.rows === null || entry.rows === undefined
        ? i : entry.rows[i];
    const payloadFor = (entry, i) => {
        const row = pickGridRow(entry, i);
        return entry.names.map((name, f) =>
            entry.fieldColumns[f] ? entry.fieldColumns[f][row] : null);
    };
    const targets = [];
    const grid = gd._starplotGridPick;
    if (grid && grid.entries && grid.entries.length) {
        for (let ei = 0; ei < grid.entries.length; ei += 1) {
            const entry = grid.entries[ei];
            if (entry.kind === 'path') {
                const matches = sourcePaths.filter(o => o.layer === entry.layerId && o.node === entry.nodeId);
                if (matches.length !== 1) continue;
                const obj = matches[0], ring = obj.rings[0];
                const xs=ring.map(p=>p[0]), ys=ring.map(p=>p[1]);
                const minX=Math.min(...xs), maxX=Math.max(...xs), minY=Math.min(...ys), maxY=Math.max(...ys);
                let found = false;
                for (let ix=1; ix<10 && !found; ix++) for (let iy=1; iy<10 && !found; iy++) {
                    const screen=l2p(minX+(maxX-minX)*ix/10,minY+(maxY-minY)*iy/10);
                    if (isolatedPath(obj,screen) && observedFill(entry,screen)) {
                        targets.push({kind:'path',entry:ei,index:-1,screen,
                            expected:obj.payload,layer:obj.layer,node:obj.node,
                            fields:obj.fields,polygon_id:obj.polygon_id,source_hash:obj.source_hash});
                        found=true;
                    }
                }
                continue;
            }
            const n = entry.x.length;
            for (let i = 0; i < n; i += Math.max(1, Math.floor(n / 40))) {
                const [sx, sy] = l2p(entry.x[i], entry.y[i]);
                if (Number.isFinite(sx) && Number.isFinite(sy)
                    && sx > xa._offset + 30 && sx < xa._offset + xa._length - 30
                    && sy > ya._offset + 30 && sy < ya._offset + ya._length - 30) {
                    targets.push({
                        kind: 'grid', entry: ei, index: i, screen: [sx, sy],
                        expected: payloadFor(entry, i),
                        radius: (entry.size[i] + entry.lineWidth) / 2,
                    });
                }
            }
        }
    }
    for (let ti = 0; ti < (gd._fullData || []).length; ti += 1) {
        const t = gd._fullData[ti];
        if (!t.meta || !t.meta.starplot_source_rows || !t.x || !t.x.length) continue;
        const n = t.x.length;
        for (let i = 0; i < n; i += Math.max(1, Math.floor(n / 40))) {
            const [sx, sy] = l2p(t.x[i], t.y[i]);
            if (Number.isFinite(sx) && Number.isFinite(sy)
                && sx > xa._offset + 30 && sx < xa._offset + xa._length - 30
                && sy > ya._offset + 30 && sy < ya._offset + ya._length - 30) {
                const cd = t.customdata ? t.customdata[i] : null;
                targets.push({
                    kind: 'trace', entry: ti, index: i, screen: [sx, sy],
                    expected: Array.isArray(cd) ? cd : [cd],
                    radius: 6,
                });
            }
        }
    }
    return targets;
}"""

# Verify a real event point against the live scene. Grid-emitted events:
# exact when the resolved payload equals the probed row's, neighbor when it
# resolves to a different real row inside its painted extent + tolerance.
# Native Plotly events (visible traces with per-row customdata): under
# hovermode 'closest' the emitted row must be the single nearest point among
# hoverable traces within hoverdistance (Plotly default 20px when unset).
_VERIFY_JS = """(probe, point, pointer, isGrid, sourcePaths = []) => {
    const gd = document.getElementById('starplot-chart');
    const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
    const eq = (a, b) => JSON.stringify(a) === JSON.stringify(b);
""" + _PATH_HELPERS_JS + """
    if (probe.kind === 'path' || point.pointIndex === -1) {
        if (!pointer.trusted || point.pointIndex !== -1 || point.curveNumber !== -1) return {match:null};
        const matches=sourcePaths.filter(o=>o.layer===point.layer && o.node===point.node);
        if (matches.length !== 1) return {match:null};
        const obj=matches[0], screen=[pointer.x,pointer.y];
        const entries=(gd._starplotGridPick?.entries || []).filter(e=>e.kind==='path' && e.layerId===obj.layer && e.nodeId===obj.node);
        if (entries.length!==1 || probe.layer!==obj.layer || probe.node!==obj.node
            || !eq(probe.expected,obj.payload) || !eq(point.customdata,obj.payload)
            || !isolatedPath(obj,screen) || !observedFill(entries[0],screen)) return {match:null};
        return {match:'exact',source_layer:obj.layer,source_node:obj.node,
            source_polygon:obj.polygon_id,source_hash:obj.source_hash, trusted:true};
    }
    if (!isGrid) {
        const hd = gd._fullLayout.hoverdistance == null
            ? 20 : gd._fullLayout.hoverdistance;
        const pcd = Array.isArray(point.customdata)
            ? point.customdata : [point.customdata];
        // A real source row within Plotly's hover reach is a legitimate
        // pick; 'closest' may break ties between overlapping rows by
        // marker size or draw order, so demanding strict nearest would
        // false-fail co-located business objects (a star marker and its
        // label anchor share one object id at ~subpixel offsets).
        let best = null;
        for (const t of (gd._fullData || [])) {
            if (t.visible === false || !t.customdata || !t.x || !t.x.length) {
                continue;
            }
            for (let i = 0; i < t.x.length; i += 1) {
                const raw = t.customdata[i];
                const cd = Array.isArray(raw) ? raw : [raw];
                if (!eq(cd, pcd)) continue;
                const px = xa._offset + xa.l2p(t.x[i]);
                const py = ya._offset + ya.l2p(t.y[i]);
                const d = Math.hypot(px - pointer.x, py - pointer.y);
                if (best === null || d < best.distance_px) {
                    best = {distance_px: d};
                }
            }
        }
        if (best && best.distance_px <= (hd < 0 ? Infinity : hd)) {
            return {match: 'native_within', distance_px: best.distance_px,
                radius_px: hd};
        }
        return {match: null};
    }
    const grid = gd._starplotGridPick;
    if (grid && grid.entries && grid.entries.length) {
        for (let ei = 0; ei < grid.entries.length; ei += 1) {
            const entry = grid.entries[ei];
            if (entry.kind === 'path') continue;
            const pickRow = (i) => entry.rows === null || entry.rows === undefined
                ? i : entry.rows[i];
            const n = entry.x.length;
            for (let i = 0; i < n; i += 1) {
                const row = pickRow(i);
                const payload = entry.names.map((name, f) =>
                    entry.fieldColumns[f] ? entry.fieldColumns[f][row] : null);
                if (!eq(payload, point.customdata)) continue;
                const px = xa._offset + xa.l2p(entry.x[i]);
                const py = ya._offset + ya.l2p(entry.y[i]);
                const d = Math.hypot(px - pointer.x, py - pointer.y);
                const radius = (entry.size[i] + entry.lineWidth) / 2;
                if (probe.kind === 'grid' && ei === probe.entry && i === probe.index) {
                    return {match: 'exact', distance_px: d, radius_px: radius};
                }
                if (d <= radius + 4) {
                    return {match: 'neighbor', distance_px: d, radius_px: radius};
                }
            }
        }
    }
    for (let ti = 0; ti < (gd._fullData || []).length; ti += 1) {
        const t = gd._fullData[ti];
        if (!t.meta || !t.meta.starplot_source_rows || !t.customdata) continue;
        for (let i = 0; i < t.customdata.length; i += 1) {
            const cd = Array.isArray(t.customdata[i]) ? t.customdata[i] : [t.customdata[i]];
            if (!eq(cd, point.customdata)) continue;
            const px = xa._offset + xa.l2p(t.x[i]);
            const py = ya._offset + ya.l2p(t.y[i]);
            const d = Math.hypot(px - pointer.x, py - pointer.y);
            if (probe.kind === 'trace' && ti === probe.entry && i === probe.index) {
                return {match: 'exact', distance_px: d, radius_px: 6};
            }
            if (d <= 10) {
                return {match: 'neighbor', distance_px: d, radius_px: 6};
            }
        }
    }
    return {match: null};
}"""


def _shot(page, path: Path, results: dict, label: str, **kwargs):
    """Screenshot with one retry; a stall is recorded as evidence, not raised.

    Headless Chrome intermittently hangs inside Page.screenshot under
    deviceScaleFactor=2 on heavy scenes; failing the whole phase would lose
    the interaction evidence already collected.
    """
    for _ in range(2):
        try:
            page.screenshot(path=str(path), **kwargs)
            return
        except Exception as exc:  # noqa: BLE001 - timeout/GPU stalls happen
            last = str(exc)
    results[f"screenshot_error_{label}"] = last


def browser_phase(evidence: Path, html_name: str, dpr: int = 1):
    from playwright.sync_api import sync_playwright

    results = {}
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001 - bundled chromium can fail many ways
            browser = pw.chromium.launch(
                executable_path=(
                    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
                ),
                headless=True,
                args=["--no-first-run"],
            )
        results["browser_version"] = browser.version
        ctx0 = browser.new_context()
        page = ctx0.new_page()
        page.goto(f"http://127.0.0.1:{PORT}/{html_name}", wait_until="networkidle")
        try:
            page.wait_for_function(
                "document.body.dataset.starplotRendered === 'true'"
                " || document.body.dataset.starplotError !== undefined",
                timeout=30_000,
            )
        except Exception as exc:  # noqa: BLE001 - timeout means no signal
            results["wait_error"] = str(exc)
        fig = page.evaluate(
            "(() => { const gd = document.getElementById('starplot-chart');"
            " const fl = gd && gd._fullLayout;"
            " return {w: fl && fl.width, h: fl && fl.height,"
            " rendered: document.body.dataset.starplotRendered === 'true',"
            " err: document.body.dataset.starplotError || null,"
            " hasChart: !!gd}; })()"
        )
        page.close()
        ctx0.close()
        if not fig.get("hasChart"):
            browser.close()
            return {"error": "no starplot-chart element", "figure": fig}
        results["figure"] = fig
        try:
            results["manifest"] = _source_manifest(evidence, html_name)
            source_paths = _source_path_objects(evidence, html_name, results["manifest"])
        except (ValueError, OSError) as exc:
            results["render_incomplete"] = f"path source oracle unavailable: {exc}"
            browser.close()
            return results
        results["source_path_objects"] = source_paths
        if not fig.get("w") or not fig.get("h"):
            # Render never completed (remote fetch failure, adapter error):
            # record the failure as evidence instead of crashing on
            # viewport construction below.
            browser.close()
            results["console_errors"] = results.get("console_errors") or []
            return results

        ctx = browser.new_context(
            viewport={"width": int(fig["w"]) + 40, "height": int(fig["h"]) + 40},
            device_scale_factor=dpr,
        )
        page = ctx.new_page()
        errors = []
        page.on(
            "console",
            lambda m: errors.append(m.text) if m.type == "error" else None,
        )
        page.goto(f"http://127.0.0.1:{PORT}/{html_name}", wait_until="networkidle")
        try:
            page.wait_for_function(
                "document.body.dataset.starplotRendered === 'true'"
                " || document.body.dataset.starplotError !== undefined",
                timeout=30_000,
            )
        except Exception as exc:  # noqa: BLE001 - probes record failure
            results["wait_error_probe"] = str(exc)
        if page.evaluate("document.body.dataset.starplotRendered !== 'true'"):
            err = page.evaluate(
                "document.body.dataset.starplotError || 'render flag never set'"
            )
            results["render_incomplete"] = err
            results["console_errors"] = errors
            browser.close()
            return results

        results["counts"] = page.evaluate("""() => {
            const el = document.getElementById('starplot-chart');
            return {
                traces: (el._fullData || []).map(t => t.type),
                leaves: document.querySelectorAll(
                    '#starplot-chart .starplot-native-leaf').length,
                pickTraces: (el._fullData || []).filter(
                    t => t.meta && t.meta.starplot_source_rows).length,
                gridEntries: el._starplotGridPick
                    ? el._starplotGridPick.entries.length : 0,
                pathEntries: (el._starplotGridPick?.entries || []).filter(e=>e.kind==='path').length,
                markerEntries: (el._starplotGridPick?.entries || []).filter(e=>e.kind!=='path').length,
            };
        }""")
        results["counts"]["pathPolygons"] = len(source_paths)
        results["counts"]["pathObjects"] = len({
            p["payload"][p["fields"].index("object_id")] for p in source_paths
        })
        fig_box = page.locator("#starplot-chart .main-svg").first.bounding_box()
        _shot(
            page,
            evidence / f"browser-initial-dpr{dpr}.png",
            results,
            "initial",
            clip=fig_box,
        )

        page.evaluate("""() => {
            const gd = document.getElementById('starplot-chart');
            window.__events = [];
            window.__physical = [];
            for (const type of ['mousemove','mousedown','mouseup','click']) {
                window.addEventListener(type, e => window.__physical.push({type,
                    trusted:e.isTrusted,clientX:e.clientX,clientY:e.clientY}), true);
            }
            gd.on('plotly_hover', e => window.__events.push({type:'hover',
                grid: !!e._starplotGrid,
                pointer: {trusted:!!e.event?.isTrusted,clientX:e.event?.clientX,clientY:e.event?.clientY},
                points: e.points.map(p => ({customdata: p.customdata,
                    pointIndex: p.pointIndex,curveNumber:p.curveNumber,
                    layer:p.fullData?.meta?.starplot_layer_id,node:p.fullData?.meta?.starplot_native_node}))}));
            gd.on('plotly_click', e => window.__events.push({type:'click',
                grid: !!e._starplotGrid,
                pointer: {trusted:!!e.event?.isTrusted,clientX:e.event?.clientX,clientY:e.event?.clientY},
                points: e.points.map(p => ({customdata: p.customdata,
                    pointIndex: p.pointIndex,curveNumber:p.curveNumber,
                    layer:p.fullData?.meta?.starplot_layer_id,node:p.fullData?.meta?.starplot_native_node}))}));
        }""")

        def probe(kind="hover", path_only=False):
            """Pick a target row, dispatch a real pointer event at its live
            screen position, and verify the emitted identity against the
            source row it claims to be."""
            targets = page.evaluate(_PROBE_JS, source_paths)
            if path_only:
                targets = [t for t in targets if t["kind"] == "path"]
            if not targets:
                return None
            # Prefer a grid target (dense identity is the risk), else first.
            target = next((t for t in targets if t["kind"] == "grid"), targets[0])
            # Leave the current object so a repeated hover produces a new
            # physical observation rather than reusing an earlier callback.
            page.mouse.move(fig_box["x"] - 5, fig_box["y"] - 5)
            if kind == "click":
                page.wait_for_timeout(350)
            physical_before = page.evaluate("window.__physical.length")
            before = page.evaluate(
                f"window.__events.filter(e => e.type === '{kind}').length"
            )
            px = fig_box["x"] + target["screen"][0]
            py = fig_box["y"] + target["screen"][1]
            if kind == "click":
                page.mouse.click(px, py)
            else:
                page.mouse.move(px, py)
            try:
                page.wait_for_function(
                    f"() => window.__events.filter(e => e.type === '{kind}')"
                    f".length > {before}",
                    timeout=12_000,
                )
            except Exception:  # noqa: BLE001,S110 - poll timeout is not a probe failure
                pass
            events = page.evaluate(f"window.__events.filter(e => e.type === '{kind}')")
            if len(events) <= before or not events[-1]["points"]:
                return {"expected": target, "actual": None}
            point = events[-1]["points"][-1]
            physical = page.evaluate(f"window.__physical.slice({physical_before})")
            required = ("mousedown", "mouseup") if kind == "click" else ("mousemove",)
            gesture = [next((p for p in reversed(physical) if p["type"] == t and p["trusted"]), None) for t in required]
            # Reconstructed Plotly event coordinates are not physical proof.
            # Without a captured gesture, retain an untrusted control point.
            origin = gesture[-1] or {}
            trusted = all(p is not None and abs(p["clientX"] - px) < 1
                          and abs(p["clientY"] - py) < 1 for p in gesture)
            pointer = {
                "x": origin.get("clientX", px) - fig_box["x"],
                "y": origin.get("clientY", py) - fig_box["y"],
                "trusted": trusted,
            }
            verification = page.evaluate(
                f"({_VERIFY_JS})({json.dumps(target)}, "
                f"{json.dumps(point)}, "
                f"{json.dumps(pointer)}, "
                f"{json.dumps(bool(events[-1].get('grid')))}, "
                f"{json.dumps(source_paths)})"
            )
            return {
                "expected": target,
                "actual": point,
                "verification": verification,
                "pointer": pointer,
                "physical_gesture": gesture,
            }

        def path_probes(state):
            if not source_paths and not results["counts"]["pathEntries"]:
                return
            probes = {kind: probe(kind, path_only=True) for kind in ("hover", "click")}
            results.setdefault("path_probes", {})[state] = probes
            if results["counts"]["pathEntries"] != len(source_paths) or any(
                not p or (p.get("verification") or {}).get("match") != "exact"
                for p in probes.values()
            ):
                results["render_incomplete"] = f"source-backed path identity failed after {state}"

        results["hover"] = probe("hover")
        results["click"] = probe("click")
        path_probes("initial")

        layout = "document.getElementById('starplot-chart')._fullLayout"
        before_x = page.evaluate(f"{layout}.xaxis.range.slice()")
        before_y = page.evaluate(f"{layout}.yaxis.range.slice()")
        w, h = fig["w"], fig["h"]
        cx, cy = w * 0.5 + 20, h * 0.5 + 20
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx + 60, cy + 20, steps=10)
        page.mouse.up()
        page.wait_for_timeout(500)
        after_x = page.evaluate(f"{layout}.xaxis.range.slice()")
        results["pan"] = {
            "before_x": before_x,
            "before_y": before_y,
            "after_x": after_x,
            "moved": before_x != after_x,
        }
        _shot(page, evidence / f"browser-panned-dpr{dpr}.png", results, "panned")

        pick = (results["counts"]["pickTraces"] or 0) + (
            results["counts"]["gridEntries"] or 0
        )
        if pick:
            results["hover_post_pan"] = probe("hover")
            results["click_post_pan"] = probe("click")
        path_probes("pan")

        page.mouse.move(cx, cy)
        page.mouse.wheel(0, -240)
        page.wait_for_timeout(500)
        zoomed_x = page.evaluate(f"{layout}.xaxis.range.slice()")
        _shot(page, evidence / f"browser-zoomed-dpr{dpr}.png", results, "zoomed")
        if pick:
            results["click_post_zoom"] = probe("click")
        path_probes("zoom")
        page.mouse.dblclick(cx, cy)
        page.wait_for_timeout(600)
        results["zoom"] = {
            "zoomed_x": zoomed_x,
            "reset_x": page.evaluate(f"{layout}.xaxis.range.slice()"),
            "reset_y": page.evaluate(f"{layout}.yaxis.range.slice()"),
            "zoomed_moved": zoomed_x != after_x,
        }
        _shot(page, evidence / f"browser-reset-dpr{dpr}.png", results, "reset")
        path_probes("reset")

        size_before = page.evaluate(f"({{w: {layout}.width, h: {layout}.height}})")
        for extra in (140, -30):
            page.set_viewport_size(
                {
                    "width": int(fig["w"]) + 40 + extra,
                    "height": int(fig["h"]) + 40 + extra,
                }
            )
            page.wait_for_timeout(450)
        size = page.evaluate(f"({{w: {layout}.width, h: {layout}.height}})")
        clip = page.evaluate(
            "!!document.querySelector('#starplot-chart .starplot-native-leaf"
            " [clip-path], #starplot-chart .starplot-native-leaf[clip-path]')"
        )
        results["resize"] = {
            "before": size_before,
            "after": size,
            "stable": size["w"] == size_before["w"] and size["h"] == size_before["h"],
            "clip_preserved": clip,
        }
        _shot(page, evidence / f"browser-resized-dpr{dpr}.png", results, "resized")

        if pick:
            results["hover_post_resize"] = probe("hover")
        path_probes("resize")

        results["console_errors"] = errors
        page.close()
        ctx.close()
        browser.close()
    return results


def _svg_text_nodes(svg_text: str) -> list[str]:
    """Normalized <text> contents from the SVG source, in document order."""
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError:
        return []
    nodes = []
    for el in root.iter():
        if el.tag.rpartition("}")[2] == "text":
            content = " ".join("".join(el.itertext()).split())
            if content:
                nodes.append(content)
    return nodes


def svgref_browser_shot(evidence: Path, svg_name: str, html_name: str, dpr: int = 1):
    """Screenshot the native SVG inside Chrome itself (same-engine reference).

    The wrapper declares UTF-8 explicitly - without it Chrome sniffs the
    concatenated document as windows-1252 and degree signs / Greek labels
    in the reference rasterize as mojibake while the source text is fine.
    Returns ``(screenshot_path, text_check)`` where ``text_check`` compares
    every <text> node's DOM textContent against the SVG source so encoding
    or font regressions in the reference page surface as evidence instead
    of silently contaminating the diff.
    """
    from playwright.sync_api import sync_playwright

    html_text = (evidence / html_name).read_text(encoding="utf-8")
    m = re.search(r"<style[^>]*>(.*?)</style>", html_text, re.DOTALL)
    font_css = m.group(1) if m else ""
    svg_text = (evidence / svg_name).read_text(encoding="utf-8")
    wrapper = evidence / "_svgref_wrapper.html"
    wrapper.write_text(
        '<!doctype html><meta charset="utf-8"><style>body{margin:0}</style><style>'
        + font_css
        + "</style>"
        + svg_text,
        encoding="utf-8",
    )
    expected_text = _svg_text_nodes(svg_text)

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001 - bundled chromium can fail many ways
            browser = pw.chromium.launch(
                executable_path=(
                    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
                ),
                headless=True,
            )
        ctx = browser.new_context(device_scale_factor=dpr)
        page = ctx.new_page()
        page.goto(
            f"http://127.0.0.1:{PORT}/_svgref_wrapper.html",
            wait_until="load",
            timeout=120000,
        )
        page.evaluate("async () => { await document.fonts.ready; }")
        size = page.evaluate("""() => {
            const s = document.querySelector('svg');
            const r = s.getBoundingClientRect();
            return {w: r.width, h: r.height};
        }""")
        rendered_text = page.evaluate(
            """() => [...document.querySelectorAll('svg text')]
                .map(t => t.textContent.split(/\\s+/).join(' ').trim())
                .filter(s => s.length)"""
        )
        page.close()
        ctx.close()
        ctx = browser.new_context(
            viewport={"width": int(size["w"]) + 8, "height": int(size["h"]) + 8},
            device_scale_factor=dpr,
        )
        page = ctx.new_page()
        page.goto(
            f"http://127.0.0.1:{PORT}/_svgref_wrapper.html",
            wait_until="load",
            timeout=120000,
        )
        page.evaluate("async () => { await document.fonts.ready; }")
        page.wait_for_timeout(400)
        box = page.locator("svg").first.bounding_box()
        out = evidence / f"svgref-browser-dpr{dpr}.png"
        page.screenshot(
            path=str(out),
            clip={
                "x": box["x"],
                "y": box["y"],
                "width": int(size["w"]),
                "height": int(size["h"]),
            },
        )
        browser.close()

    mismatched = sum(
        1
        for expected, actual in zip(expected_text, rendered_text)
        if expected != actual
    ) + abs(len(expected_text) - len(rendered_text))
    text_check = {
        "match": mismatched == 0,
        "expected": len(expected_text),
        "rendered": len(rendered_text),
        "mismatched": mismatched,
    }
    return out, text_check


def run_example(
    stem: str,
    evidence_root: Path,
    dpr: int = 1,
    browser: bool = True,
    svgref: bool = True,
    transport: str = "inline",
    *,
    contract: str = "legacy-v1",
    browser_policy: str | None = None,
    reuse_native_from: Path | None = None,
    source_revision: str | None = None,
) -> dict:
    if contract == "source-transformed-v1":
        return _run_transformed_example(
            stem,
            evidence_root,
            transport=transport,
            browser=browser,
            browser_policy=browser_policy,
            reuse_native_from=reuse_native_from,
            source_revision=source_revision,
        )
    if contract != "legacy-v1":
        raise ValueError(f"unknown evidence contract: {contract}")
    if reuse_native_from is not None or source_revision is not None:
        raise ValueError("native reuse requires source-transformed-v1")
    evidence = evidence_root / stem
    suffix = ""
    if transport != "inline":
        suffix += f"-{transport}"
    if dpr != 1:
        suffix += f"-dpr{dpr}"
    if suffix:
        evidence = evidence_root / f"{stem}{suffix}"
    evidence.mkdir(parents=True, exist_ok=True)

    src = ROOT / "examples" / f"{stem}.py"
    isrc = ROOT / "examples" / "interactive" / f"{stem}_interactive.py"
    assert src.exists(), src
    assert isrc.exists(), isrc

    svg_src = evidence / f"{stem}_svgref.py"
    make_svg_source(src, svg_src)
    rc = run_script(svg_src, evidence, evidence / "native.log")
    print(f"[{stem}] native svg rc={rc}")

    isrc_run = evidence / f"{stem}_interactive_run.py"
    make_interactive_source(isrc, isrc_run, transport)
    rc2 = run_script(isrc_run, evidence, evidence / "interactive.log")
    print(f"[{stem}] interactive rc={rc2}")

    html = evidence / f"{stem}.html"
    if not html.exists():
        cand = sorted(p for p in evidence.glob("*.html") if not p.name.startswith("_"))
        html = cand[0] if cand else None
    if html is None:
        print(f"[{stem}] NO HTML produced - see interactive.log")
        (evidence / "verdict.json").write_text(
            json.dumps({"verdict": "FAIL", "reason": "no html"}, indent=1)
        )
        return {"stem": stem, "verdict": "FAIL", "reason": "no html"}

    out = {"stem": stem}
    if browser:
        server = serve(evidence, PORT)
        try:
            results = browser_phase(evidence, html.name, dpr=dpr)
            (evidence / "browser-results.json").write_text(
                json.dumps(results, indent=1, default=str)
            )
            expectation = scene_expectation(results.get("manifest") or {})
            render_verdict = judge(results, expectation)
            print(
                f"[{stem}] checks: {render_verdict['verdict']} "
                f"{render_verdict['failures']}"
            )

            # Reference generation and diffs run BEFORE the verdict is
            # written: a missing reference or a failed diff is evidence
            # the review needs, so it must change the verdict, not be
            # appended after a PASS was already recorded.
            ref_text_check = None
            cairo_diff = None
            chrome_diff = None
            svg = evidence / f"{stem}.svg"
            if not svg.exists():
                cand = sorted(evidence.glob("*.svg"))
                svg = cand[0] if cand else None
            svg_present = svg is not None and svg.exists()
            if svg_present:
                fig = results.get("figure") or {}
                w = fig.get("w") or 0
                h = fig.get("h") or 0
                if w and h:
                    png = evidence / f"{stem}-svgref-cairo.png"
                    try:
                        # The browser screenshot is captured in device px;
                        # rasterize the reference at the same scale so the
                        # diff compares like with like under dpr>1.
                        rasterize(svg, png, int(w * dpr), int(h * dpr))
                        cairo_diff = diff_images(
                            png,
                            evidence / f"browser-initial-dpr{dpr}.png",
                            evidence / "diff-cairo.png",
                        )
                        (evidence / "diff-cairo.json").write_text(
                            json.dumps(cairo_diff, indent=1)
                        )
                    except Exception as exc:  # noqa: BLE001
                        cairo_diff = {"error": str(exc)}
                else:
                    cairo_diff = {"error": "figure size unavailable"}
                if svgref:
                    try:
                        shot, ref_text_check = svgref_browser_shot(
                            evidence, svg.name, html.name, dpr=dpr
                        )
                        (evidence / "ref-text-check.json").write_text(
                            json.dumps(ref_text_check, indent=1)
                        )
                        chrome_diff = diff_images(
                            shot,
                            evidence / f"browser-initial-dpr{dpr}.png",
                            evidence / "diff-chrome.png",
                        )
                        (evidence / "diff-chrome.json").write_text(
                            json.dumps(chrome_diff, indent=1)
                        )
                        if chrome_diff.get("pct_pixels_gt10", 0) > 5:
                            crops = semantic_crops(
                                shot,
                                evidence / f"browser-initial-dpr{dpr}.png",
                                evidence / "diff-chrome.png",
                                evidence / "crops",
                            )
                            (evidence / "crops.json").write_text(
                                json.dumps(crops, indent=1)
                            )
                    except Exception as exc:  # noqa: BLE001
                        chrome_diff = {"error": str(exc)}
            out["cairo_diff"] = cairo_diff
            out["chrome_diff"] = chrome_diff

            ev = evidence_status(
                reference_present=svg_present,
                reference_text=ref_text_check,
                diffs={
                    "cairo": cairo_diff,
                    "chrome": chrome_diff if svgref else "skipped",
                },
                generator_rc={"native": rc, "interactive": rc2},
            )
            verdict = merge_verdict(render_verdict, ev)
            verdict["expectation"] = expectation
            verdict["provenance"] = provenance(
                transport=transport,
                dpr=dpr,
                browser_version=results.get("browser_version"),
            )
            verdict["provenance"]["generator_rc"] = {
                "native": rc,
                "interactive": rc2,
            }
            (evidence / "verdict.json").write_text(
                json.dumps(verdict, indent=1, default=str)
            )
            out.update(results=results, verdict=verdict)
            print(f"[{stem}] verdict: {verdict['verdict']} {verdict['evidence']}")
        finally:
            server.shutdown()
            server.server_close()
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    opts = {a for a in sys.argv[1:] if a.startswith("--")}

    def opt(name, default):
        prefix = f"--{name}="
        for a in opts:
            if a.startswith(prefix):
                return a.split("=", 1)[1]
        return default

    # Resolve once: run_script executes inside the evidence dir itself, so
    # a relative root would be re-anchored and the scripts unreachable.
    evidence_root = Path(
        opt("evidence-root", ROOT / ".superpowers" / "sdd" / "p4-evidence-v2")
    ).resolve()
    dpr = int(opt("dpr", 1))
    transport = opt("transport", "inline")
    contract = opt("contract", "legacy-v1")
    browser_policy = opt("browser-policy", None)
    browser = "--no-browser" not in opts
    svgref = "--no-svgref" not in opts
    reuse_native_from = opt("reuse-native-from", None)
    source_revision = opt("source-revision", None)
    if reuse_native_from is not None and (len(args) != 1 or contract != "source-transformed-v1"):
        raise ValueError("native reuse requires exactly one source-transformed-v1 example")
    if source_revision is not None and reuse_native_from is None:
        raise ValueError("source-revision requires native reuse")

    summary = []
    for stem in args:
        summary.append(
            run_example(
                stem,
                evidence_root,
                dpr=dpr,
                browser=browser,
                svgref=svgref,
                transport=transport,
                contract=contract,
                browser_policy=browser_policy,
                reuse_native_from=Path(reuse_native_from) if reuse_native_from is not None else None,
                source_revision=source_revision,
            ).get("verdict")
        )
    for stem, verdict in zip(args, summary):
        v = verdict if isinstance(verdict, str) else (verdict or {}).get("verdict")
        print(f"{stem}: {v}")


if __name__ == "__main__":
    main()
