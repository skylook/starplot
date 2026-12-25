"""Pair stock browser runtimes over one immutable BIG_SKY delivery.

This is a runtime comparison, not a Figure baseline or a Python build timing.
The v021 HTML still requests native.scene; its data directory contains byte
copies of the current catalog, never the synthetic 974153 layer.
"""

import argparse
import contextlib
import json
import math
import shutil
import statistics
import tempfile
from pathlib import Path

import numpy as np
from playwright.sync_api import sync_playwright

from benchmarks import interactive_scene_pipeline as p
from benchmarks import paired_navigation_recheck as pairs

VIEWPORT = {"width": 1000, "height": 500}
ROWS = 974565
INDEX_SHA = "50eaa8e998147af84c9fc48e4e01240f8f8dd8b56569c8fd3647e3d02c71ebc7"


def checked(path, expected):
    if pairs.digest(path) != expected:
        raise ValueError(f"binding mismatch: {path}")
    return json.loads(path.read_text())


def inventory(directory):
    return {
        str(path.relative_to(directory)): pairs.digest(path)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def prepare(root, temp):
    reports = checked(root / "final-source-evidence-index-with-paired.json", INDEX_SHA)[
        "formal_C"
    ]["reports"]
    prior_name = "paired-tail-recheck-2c3d69b/receipt.json"
    fixture_name = "catalog-browser-recheck-dae614b/fixture-receipt.json"
    prior = checked(root / prior_name, reports[prior_name]["sha256"])
    catalog = checked(root / fixture_name, reports[fixture_name]["sha256"])
    old = prior["fixture_receipts"]["974153"]["v021"]
    native = Path(old["directory"])
    source = (root / fixture_name).parent / "fixture"
    scene = source / "scene.scene"
    manifest = json.loads((scene / "manifest.json").read_text())
    layers = manifest["layers"]
    if (
        catalog["catalog"] != "BIG_SKY"
        or catalog["row_count"] != ROWS
        or sum(layer["row_count"] for layer in layers) != ROWS
        or catalog["scene_hash"] != manifest["content_hash"]
        or catalog["arrow_payload_bytes"]
        != sum(layer["byte_length"] for layer in layers)
        or p._retain_source_oracle(source, None)["sha256"]
        != catalog["oracle"]["sha256"]
    ):
        raise ValueError("catalog or oracle drift")
    for layer in layers:
        path = scene / layer["data_source"]["uri"]
        if (
            path.stat().st_size != layer["byte_length"]
            or "sha256:" + pairs.digest(path) != layer["content_hash"]
        ):
            raise ValueError("catalog layer mismatch")
    files = {}
    for v, origin, stem in (("v021", native, "native"), ("v023", source, "scene")):
        target = temp / v
        target.mkdir()
        shutil.copyfile(origin / (stem + ".html"), target / "native.html")
        payload = target / (stem + ".scene")
        shutil.copytree(scene, payload, ignore=shutil.ignore_patterns("assets"))
        shutil.copytree(origin / (stem + ".scene") / "assets", payload / "assets")
        files[v] = inventory(target)
    if files["v021"]["native.html"] != old["html_sha256"]:
        raise ValueError("legacy shell drift")
    for path in scene.iterdir():
        if (
            path.is_file()
            and files["v021"]["native.scene/" + path.name]
            != files["v023"]["scene.scene/" + path.name]
        ):
            raise ValueError("different catalog transport")
    font = "assets/fonts/Inter-Regular.ttf"
    if files["v021"]["native.scene/" + font] != files["v023"]["scene.scene/" + font]:
        raise ValueError("font mismatch")
    plan = {
        "index_sha256": INDEX_SHA,
        "runtime_revisions": prior["revisions"],
        "scope": "same-byte BIG_SKY browser runtime only",
        "files": files,
        "catalog": catalog,
        "viewport": VIEWPORT,
        "driver_sha256": pairs.digest(Path(__file__)),
    }
    return plan, p._load_source_oracle(source)


def render(context, url, oracle):
    with contextlib.closing(context.new_page()) as page:
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("requestfailed", lambda r: errors.append(r.url))
        result = p._measure_browser_page(page, url, 60000)
        if result["completion_signal"] != "starplot-product-promise":
            raise ValueError("missing product completion")
        page.wait_for_function(
            """() => Number.isFinite(
            document.getElementById('starplot-chart')._starplotGridPick?.warmedAt)""",
            timeout=30000,
        )
        counts = page.evaluate("""() => {
          const gd=document.getElementById('starplot-chart');
          if(document.body.dataset.starplotRendered!=='true'||document.body.dataset.starplotError) return {};
          const counts={};
          for(const e of gd._starplotGridPick.entries) {
            if(!e.grid) throw Error('incomplete grid');
            counts[e.layerId]=(counts[e.layerId]||0)+e.rows.length;
          }
          gd.on('plotly_hover', e => {
            if(window.__catalogHit) return;
            const q=e.points[0],meta=q.data.meta;
            window.__catalogHit={layerId:meta.starplot_layer_id,
              sourceRow:meta.starplot_source_rows[q.pointIndex??q.pointNumber],
              x:q.x,y:q.y,customdata:q.customdata};
          });
          return counts;
        }""")
        wanted = {
            layer["layer_id"]: int(
                np.count_nonzero(
                    (layer["size"] > 0)
                    & np.isfinite(layer["x"])
                    & np.isfinite(layer["y"])
                )
            )
            for layer in oracle
        }
        if counts != wanted:
            raise ValueError(f"catalog grid mismatch: {counts} vs {wanted}")
        expected = p._source_oracle_aim(page, oracle)
        if expected is None:
            raise ValueError("missing catalog oracle target")
        page.mouse.move(*expected["client"])
        page.wait_for_function("() => !!window.__catalogHit", timeout=15000)
        actual = page.evaluate("window.__catalogHit")
        if errors or p._source_identity_match(expected, actual) is not True:
            raise ValueError(f"catalog browser errors or identity mismatch: {errors}")
        return {**result, "counts": counts, "expected": expected, "actual": actual}


def measure(playwright, url, oracle, version):
    with contextlib.closing(p._launch_browser(playwright)) as browser:
        if browser.version != version:
            raise ValueError("browser changed")
        with contextlib.closing(browser.new_context(viewport=VIEWPORT)) as context:
            return {phase: render(context, url, oracle) for phase in ("cold", "warm")}


def adjudicate(records):
    series = {}
    stable = True
    for version in pairs.VERSIONS:
        rows = records[version]
        if [r["pair"] for r in rows] != list(range(1, 6)):
            raise ValueError("missing or duplicate pair")
        series[version] = {}
        for phase in ("cold", "warm"):
            times = []
            for row in rows:
                sample = row["sample"][phase]
                value = sample["elapsed_ms"]
                if (
                    type(value) not in (float, int)
                    or not math.isfinite(value)
                    or value <= 0
                    or sample["completion_signal"] != "starplot-product-promise"
                    or p._source_identity_match(sample["expected"], sample["actual"])
                    is not True
                ):
                    raise ValueError("incomplete catalog proof")
                stable &= all(pairs.cool(row[t]) for t in ("before", "after"))
                times.append(value)
            series[version][phase] = {
                "raw_ms": times,
                "median_ms": statistics.median(times),
                "p95_ms": p.percentile(times, 95),
            }
    ratio = series["v023"]["warm"]["median_ms"] / series["v021"]["warm"]["median_ms"]
    limit = p.PERFORMANCE_GATES["catalog_browser_render_ratio_max"]
    absolute = p.PERFORMANCE_GATES["browser_complete_render_p95_ms_max"]
    passed = ratio <= limit and all(
        stage["p95_ms"] <= absolute for stage in series["v023"].values()
    )
    return {
        "series": series,
        "warm_ratio": ratio,
        "limit": limit,
        "p95_limit_ms": absolute,
        "cool": stable,
        "verdict": "BLOCKED" if not stable else "PASS" if passed else "FAIL",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cooldown", type=int, default=0)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true")
    mode.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=args.output.parent) as temp,
        contextlib.ExitStack() as stack,
    ):
        plan, oracle = prepare(args.archive, Path(temp))
        urls = {
            v: stack.enter_context(pairs.serve(Path(temp) / v)) for v in pairs.VERSIONS
        }
        pw = stack.enter_context(sync_playwright())
        with contextlib.closing(p._launch_browser(pw)) as browser:
            plan["browser_version"] = browser.version

        def one(v):
            return measure(pw, urls[v], oracle, plan["browser_version"])

        def preflight():
            result = {}
            for v in pairs.VERSIONS:
                pairs.wait_host()
                result[v] = one(v)
            print(json.dumps({"preflight": result}, allow_nan=False), flush=True)

        if args.preflight_only:
            preflight()
            return 0
        records = pairs.run_pairs(
            args.output, plan, one, resume=args.resume, warmup=preflight,
            cooldown=args.cooldown,
        )
        metrics = adjudicate(records)
        pairs.publish(
            args.output / "receipt.json",
            {"plan": plan, "records": records, "metrics": metrics},
        )
        print(json.dumps(metrics, allow_nan=False))
        return 0 if metrics["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
