"""Replay a saved ordinary transformed browser matrix without drawing again."""

import argparse
import hashlib
import json
import math
import subprocess
from dataclasses import replace
from pathlib import Path

from tools.visual_parity import browser_policies, harness, transformed_browser
from tools.visual_parity.source_svg_reference import load_native_captures


def load_replay(
    evidence, *, source_revision=None, refresh_directory=None,
    reviewed_export_delta_sha256=None,
):
    """Reopen artifacts; optionally refresh only verified changed runtime scripts."""
    evidence = Path(evidence).resolve(strict=True)
    gen = json.loads((evidence / "generation.json").read_text())
    current = harness.product_source_provenance()
    if current["product_dirty"]:
        raise ValueError("product source is dirty")
    if gen.get("product_source_clean_stable") is True:
        recorded = gen["product_source_end"]
    elif source_revision and "product_source_start" not in gen:
        # Legacy generation without tree receipts: require an explicit
        # recorded launch SHA, and disclose its caller-supplied provenance.
        recorded = {
            "revision": source_revision,
            "trees": {
                p: subprocess.check_output(
                    ["git", "rev-parse", f"{source_revision}:{p}"],
                    cwd=harness.ROOT,
                    text=True,
                ).strip()
                for p in ("src", "examples")
            },
            "legacy_revision_supplied": True,
        }
    else:
        raise ValueError("no clean stable product source receipt")
    changed = []
    reviewed_export_delta = None
    if recorded["trees"] != current["trees"]:
        if refresh_directory is None:
            raise ValueError("saved product trees differ from current product")
        from starplot.interactive.web_export import _RUNTIME_SCRIPTS

        changed = subprocess.check_output(
            [
                "git",
                "diff",
                "--name-only",
                recorded["revision"],
                current["revision"],
                "--",
                "src",
                "examples",
            ],
            cwd=harness.ROOT,
            text=True,
        ).splitlines()
        allowed = {
            f"src/starplot/interactive/assets/{name}" for name in _RUNTIME_SCRIPTS
        }
        non_runtime = sorted(set(changed) - allowed)
        if non_runtime:
            # Narrow opt-in for the independently reviewed publication and
            # local-serving fixes and external-only export defaults. Native geometry, source readers, fonts,
            # manifests and all example changes remain outside this exception.
            export_boundary = {
                "src/starplot/cli.py",
                "src/starplot/interactive/web_export.py",
                "src/starplot/interactive/plots.py",
            }
            if not reviewed_export_delta_sha256 or not set(non_runtime) <= export_boundary:
                raise ValueError("saved product differs beyond inline runtime scripts")
            delta = subprocess.check_output(
                ["git", "diff", "--binary", "--no-ext-diff", "--no-textconv",
                 recorded["revision"], current["revision"], "--", *non_runtime],
                cwd=harness.ROOT,
            )
            actual = hashlib.sha256(delta).hexdigest()
            if not delta or actual != reviewed_export_delta_sha256:
                raise ValueError("reviewed export delta does not match actual Git diff")
            reviewed_export_delta = {"paths": non_runtime, "sha256": actual}
        if not changed:
            raise ValueError("saved product differs beyond inline runtime scripts")
        changed = sorted(set(changed) & allowed)
    if not gen["source_files_unchanged"]:
        raise ValueError("example sources changed during original generation")
    prior = gen["actual_read_provenance"]
    native_manifest = evidence / "native/source-input-data.json"
    candidate_manifest = evidence / "candidate/candidate-input-data.json"
    if (
        prior["status"] != "OBSERVED_READER_INPUTS_V1:PASS"
        or prior["source_manifest_sha256"] != harness._sha_file(native_manifest)
        or prior["candidate_manifest_sha256"] != harness._sha_file(candidate_manifest)
        or harness.compare_input_records(native_manifest, candidate_manifest)["status"]
        != "PASS"
    ):
        raise ValueError("original reader-input evidence does not verify")
    captures = load_native_captures(
        harness.ROOT / gen["source"]["original"],
        evidence / "native",
        gen["generator_random_seed"],
    )
    bindings = harness.bind_outputs(captures, evidence / "candidate")
    for binding, saved in zip(bindings, gen["bindings"], strict=True):
        if (
            binding.html_sha256 != saved["html_sha256"]
            or binding.source_snapshot_sha256 != saved["source_snapshot_sha256"]
            or binding.capture.svg_sha256 != saved["source_svg_sha256"]
        ):
            raise ValueError("saved output binding mismatch")
    from starplot.interactive.web_export import (
        _ASSETS,
        _RUNTIME_SCRIPTS,
        _escape_inline_script,
    )

    for binding in bindings:
        html = Path(binding.html_path).read_bytes()
        for script in _RUNTIME_SCRIPTS:
            asset = f"src/starplot/interactive/assets/{script}"
            if asset in changed:
                old = subprocess.check_output(
                    ["git", "show", f"{recorded['revision']}:{asset}"], cwd=harness.ROOT
                ).decode("utf-8")
                expected = _escape_inline_script(old).encode()
            else:
                expected = _escape_inline_script(
                    (_ASSETS / script).read_text(encoding="utf-8")
                ).encode()
            if html.count(expected) != 1:
                raise ValueError(
                    f"saved inline runtime differs from recorded product: {script}"
                )
    refreshed = []
    if changed:
        from tools.visual_parity.dense_catalog_browser import refresh_runtime

        directory = Path(refresh_directory)
        directory.mkdir(parents=True, exist_ok=False)
        updated = []
        for binding in bindings:
            destination = directory / Path(binding.html_path).relative_to(
                evidence / "candidate"
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            receipt = refresh_runtime(
                binding.html_path, destination, binding.html_sha256
            )
            updated.append(
                replace(
                    binding,
                    html_path=str(destination),
                    html_sha256=receipt["current_sha256"],
                )
            )
            refreshed.append(receipt)
        bindings = tuple(updated)
    return (
        captures,
        bindings,
        {
            "generation_sha256": harness._sha_file(evidence / "generation.json"),
            "original_product": recorded,
            "current_product": current,
            "source_input_sha256": prior["source_manifest_sha256"],
            "candidate_input_sha256": prior["candidate_manifest_sha256"],
            "changed_product_runtime_scripts": changed,
            "reviewed_export_delta": reviewed_export_delta,
            "runtime_refresh": refreshed,
        },
    )


def replay(
    evidence, output, policy_name, *, source_revision=None, refresh_runtime_only=False,
    reviewed_export_delta_sha256=None,
):
    evidence, output = Path(evidence).resolve(), Path(output).resolve()
    if output.is_relative_to(evidence):
        raise ValueError("replay must not overwrite original evidence")
    output.mkdir(parents=True, exist_ok=False)
    captures, bindings, provenance = load_replay(
        evidence,
        source_revision=source_revision,
        refresh_directory=output / "refreshed-candidate"
        if refresh_runtime_only
        else None,
        reviewed_export_delta_sha256=reviewed_export_delta_sha256,
    )
    policy = harness._BROWSER_POLICIES[policy_name]
    stem = Path(captures[0].source.original).stem
    rt, ort = getattr(browser_policies, policy["resize_target_fn"])(captures[0])
    record = {
        "policy": policy_name,
        "provenance": provenance,
        "matrix_status": None,
        "browser_evidence_sha256": None,
        "unmodified_doubleclick_reset": None,
        "visual_review": "pending independent review",
        "scope_complete": False,
        "stage": "matrix-running",
    }
    provisional = output / "replay-progress.json"
    transformed_browser.write_checkpoint(provisional, record)
    matrix = transformed_browser.run_matrix(
        captures,
        bindings,
        output / "browser",
        resize_target=rt,
        opposite_resize_target=ort,
        dprs=getattr(browser_policies, policy["dprs_fn"])(stem),
        offline_gate=bool(policy["offline_gate"]),
        identity_selector=getattr(browser_policies, policy["identity_selector"]),
        crop_box_provider=getattr(browser_policies, policy["crop_box_provider"]),
        checkpoint_provenance=provenance,
    )
    record.update(
        matrix_status=matrix["status"],
        browser_evidence_sha256=harness._sha_file(output / "browser/browser-evidence.json"),
        stage="reset-running",
    )
    transformed_browser.write_checkpoint(provisional, record)
    vp = (
        max(1100, math.ceil(captures[0].width) + 240, rt[0] + 240),
        max(1000, math.ceil(captures[0].height) + 240, rt[1] + 240),
    )
    reset = transformed_browser.verify_unmodified_doubleclick_reset(
        Path(bindings[0].html_path),
        viewport=vp,
        offline_gate=bool(policy["offline_gate"]),
        checkpoint_directory=output / "reset-checkpoints",
    )
    record.update(unmodified_doubleclick_reset=reset, stage="observations-written")
    transformed_browser.write_checkpoint(output / "replay.json", record)
    transformed_browser.write_checkpoint(provisional, record)
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--policy",
        default="h5-family-v3",
        choices=[
            p
            for p, spec in harness._BROWSER_POLICIES.items()
            if spec.get("resize_target_fn")
        ],
    )
    parser.add_argument("--source-revision")
    parser.add_argument("--refresh-runtime-only", action="store_true")
    parser.add_argument(
        "--reviewed-export-delta-sha256",
        help="Exact independently reviewed Git diff digest for CLI/export publication fixes only",
    )
    args = parser.parse_args()
    result = replay(
        args.evidence,
        args.output,
        args.policy,
        source_revision=args.source_revision,
        refresh_runtime_only=args.refresh_runtime_only,
        reviewed_export_delta_sha256=args.reviewed_export_delta_sha256,
    )
    print(result["matrix_status"]["status"], flush=True)
