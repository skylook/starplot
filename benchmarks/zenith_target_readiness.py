"""Collect separate target-layer evidence for the two unresolved Zenith gestures."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

from benchmarks import interactive_scene_pipeline as pipeline
from benchmarks.interactive_early_input import measure_early_input
from benchmarks.representative_family_workloads import (
    _aim_family,
    family_identity_match,
    normalize_family_event,
)
from starplot.cli import create_server

CASES = {"sample-02": "hover", "sample-03": "click"}


def fingerprint(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def fixture_fingerprints(directory):
    paths = [directory / "browser-source-targets.json", directory / "browser.json"]
    paths.extend(p for p in (directory / "delivery").rglob("*") if p.is_file())
    return {str(p.relative_to(directory)): fingerprint(p) for p in sorted(paths)}


def measure(browser, directory, kind):
    before = fixture_fingerprints(directory)
    targets = json.loads((directory / "browser-source-targets.json").read_text())["targets"]
    prior = json.loads((directory / "browser.json").read_text())
    historical = prior["early_input"][kind]
    if historical["identity"] is True or historical.get(
        "ready_before_handler_evidence", {}
    ).get("identity") is True:
        raise ValueError("historical gesture is not an unresolved Zenith case")
    verification = {}

    def verify(page, _aim, event, pointer):
        geometry = pipeline._source_oracle_geometry(page)
        expected = _aim_family(geometry, targets, pointer["client"])
        verification.update(geometry=geometry, expected=expected)
        normalize_family_event(expected, event)
        return family_identity_match(expected, event)

    server = create_server(directory / "delivery", host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        context = browser.new_context(
            viewport=prior["viewport"], device_scale_factor=1, service_workers="block"
        )
        try:
            new = measure_early_input(
                context.new_page(),
                f"http://127.0.0.1:{server.server_address[1]}/scene.html",
                kind,
                30_000,
                lambda _page: {"candidates": [[t["x"], t["y"]] for t in targets]},
                verify,
                target_layer_readiness=True,
            )
        finally:
            context.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    if before != fixture_fingerprints(directory):
        raise ValueError("fixture changed during real-browser measurement")
    return {
        "fixture": str(directory.resolve()),
        "kind": kind,
        "historical": historical,
        "source_verification": verification,
        "observed": new,
        "fixture_sha256": before,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zenith", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists; do not replace a retained run")
    with sync_playwright() as playwright:
        browser = pipeline._launch_browser(playwright)
        try:
            result = {
                "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                "product_tree": subprocess.check_output(["git", "rev-parse", "HEAD:src"], text=True).strip(),
                "driver_sha256": fingerprint(Path(__file__)),
                "capture_sha256": fingerprint(Path(__file__).with_name("interactive_early_input.py")),
                "browser": browser.version,
                "observations": [
                    measure(browser, args.zenith / sample, kind)
                    for sample, kind in CASES.items()
                ],
            }
        finally:
            browser.close()
    with args.output.open("x") as file:
        json.dump(result, file, indent=2, allow_nan=False)
    return 0 if all(
        (evidence := row["observed"].get("target_layer_evidence", {})).get("status") == "measured"
        and evidence.get("identity") is True
        for row in result["observations"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
