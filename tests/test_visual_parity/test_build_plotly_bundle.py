"""Unit tests for the Plotly.js custom bundle reproducibility script."""

import base64
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import tools.build_plotly_bundle as build

PROVENANCE_TEMPLATE = """\
Starplot Plotly.js custom bundle provenance
===========================================

Source package: plotly.js@3.3.1 from the npm registry
Source npm shasum: {shasum}
Source tarball SHA-256: {tarball_sha256}
Build dependency lock: tools/plotly_bundle_locks/plotly.js-3.3.1-package-lock.json
Build dependency lock SHA-256: {lock_sha256}
Build Node.js version: v26.5.0
Build npm version: 11.17.0
Build command: npm run custom-bundle -- --out starplot --traces {traces}
Build kind: official non-strict custom bundle
Included traces: {traces}
Output filename: plotly-starplot-3.3.1.min.js
Output bytes: {bytes}
Output SHA-256: {sha256}
Output SHA-384 SRI: {sri}

The bundle is generated, not hand-edited. Rebuild it only from the exact
source version above, review the trace list, and update all hashes together.
Plotly.js is distributed under the MIT license in PLOTLY_LICENSE.txt.
"""


def _make_tarball(content: bytes, filename: str = "plotly.js-3.3.1.tgz") -> tuple[Path, str, str]:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo(name="package/bundle.js")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    tarball_bytes = buffer.getvalue()
    shasum = hashlib.sha1(tarball_bytes).hexdigest()
    sha256 = hashlib.sha256(tarball_bytes).hexdigest()
    return tarball_bytes, shasum, sha256


def _bundle_content() -> bytes:
    return (
        b"/**\n* plotly.js (starplot - minified) v3.3.1\n"
        b"* Licensed under the MIT license\n*/\n"
        b"/* starplot custom plotly bundle */"
    )


def _write_license(directory: Path) -> None:
    (directory / "PLOTLY_LICENSE.txt").write_text(
        "MIT License\n\nCopyright (c) Plotly Technologies Inc.\n",
        encoding="utf-8",
    )


def _bundle_hashes(content: bytes) -> tuple[str, str]:
    sha256 = hashlib.sha256(content).hexdigest()
    sri = build._sri_sha384_bytes(content)
    return sha256, sri


def _write_provenance(
    path: Path,
    tarball_bytes: bytes,
    bundle_bytes: bytes,
    traces: str,
    *,
    lock_bytes: bytes = b'{"lockfileVersion": 3}\n',
) -> None:
    shasum = hashlib.sha1(tarball_bytes).hexdigest()
    tarball_sha256 = hashlib.sha256(tarball_bytes).hexdigest()
    sha256, sri = _bundle_hashes(bundle_bytes)
    path.write_text(
        PROVENANCE_TEMPLATE.format(
            shasum=shasum,
            tarball_sha256=tarball_sha256,
            lock_sha256=hashlib.sha256(lock_bytes).hexdigest(),
            traces=traces,
            bytes=len(bundle_bytes),
            sha256=sha256,
            sri=sri,
        ),
        encoding="utf-8",
    )


def _fake_run_factory(
    tarball: bytes,
    bundle: bytes,
    traces: str,
):
    def fake_run(*args, cwd, **kwargs):
        cmd = list(args)
        if cmd[0] == "git":
            # Offline recipe verification is real even when npm is faked.
            return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True)
        completed = SimpleNamespace(returncode=0, stdout="", stderr="")

        if cmd[1:3] == ["pack", "plotly.js@3.3.1"]:
            dest = Path(cmd[4])
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "plotly.js-3.3.1.tgz").write_bytes(tarball)
            completed.stdout = json.dumps(
                [
                    {
                        "id": "plotly.js@3.3.1",
                        "shasum": hashlib.sha1(tarball).hexdigest(),
                        "filename": "plotly.js-3.3.1.tgz",
                    }
                ]
            )
            return completed

        if cmd[1] == "ci":
            return completed

        if cmd[1:4] == ["run", "custom-bundle", "--"]:
            package_root = cwd / "dist"
            package_root.mkdir(parents=True, exist_ok=True)
            (package_root / "plotly-starplot.min.js").write_bytes(bundle)
            return completed

        raise AssertionError(f"unexpected command: {cmd}")

    return fake_run


def test_bundle_provenance_parser():
    content = b"/* bundle */"
    tarball, shasum, tarball_sha = _make_tarball(content)
    sha, sri = _bundle_hashes(content)
    provenance = Path("/tmp/fake-provenance.txt")
    _write_provenance(provenance, tarball, content, "scatter,scattergl,heatmap,table")

    parsed = build._bundle_provenance(provenance)

    assert parsed["source_npm_shasum"] == shasum
    assert parsed["source_tarball_sha256"] == tarball_sha
    assert parsed["included_traces"] == "scatter,scattergl,heatmap,table"
    assert parsed["output_sha256"] == sha
    assert parsed["output_sri"] == sri


def test_bundle_contract_rejects_unpinned_trace_order(tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(
        provenance_path, tarball, bundle, "heatmap,scatter,scattergl,table"
    )

    with pytest.raises(ValueError, match="Included traces"):
        build.bundle_contract(provenance_path)


def test_bundle_contract_rejects_unpinned_version(tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(
        provenance_path, tarball, bundle, "scatter,scattergl,heatmap,table"
    )
    provenance_path.write_text(
        provenance_path.read_text(encoding="utf-8").replace("3.3.1", "3.3.2"),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="plotly.js@3.3.1"):
        build.bundle_contract(provenance_path)


def test_bundle_contract_rejects_a_build_command_that_disagrees_with_traces(tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(provenance_path, tarball, bundle, "scatter,scattergl,heatmap,table")
    provenance_path.write_text(
        provenance_path.read_text(encoding="utf-8").replace(
            "--traces scatter,scattergl,heatmap,table",
            "--traces heatmap,scatter,scattergl,table",
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Build command"):
        build.bundle_contract(provenance_path)


def test_validate_build_environment_checks_the_locked_toolchain(monkeypatch, tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    lock_path = tmp_path / "tools/plotly_bundle_locks/plotly.js-3.3.1-package-lock.json"
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(
        provenance_path,
        tarball,
        bundle,
        "scatter,scattergl,heatmap,table",
        lock_bytes=lock_path.read_bytes(),
    )
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build, "_node_path", lambda: "node")

    def fake_run(*args, **_):
        versions = {"node": "v26.5.0", "npm": "11.17.0"}
        return SimpleNamespace(stdout=versions[args[0]] + "\n", stderr="")

    monkeypatch.setattr(build, "_run", fake_run)

    assert build.validate_build_environment(
        build.bundle_contract(provenance_path), npm="npm"
    ) == lock_path


def test_bundle_provenance_rejects_missing_field(tmp_path):
    path = tmp_path / "provenance.txt"
    path.write_text("Starplot Plotly.js custom bundle provenance\n", encoding="utf-8")

    with pytest.raises(ValueError, match="missing Source package"):
        build._bundle_provenance(path)


def test_sri_sha384_matches_recorded_format():
    content = b"test content"
    expected = (
        "sha384-"
        + base64.b64encode(hashlib.sha384(content).digest()).decode("ascii")
    )
    assert build._sri_sha384_bytes(content) == expected


def test_inline_css_ids_are_normalized_to_package_relative_paths(tmp_path):
    plugin = tmp_path / build._INLINE_CSS_PLUGIN
    plugin.parent.mkdir(parents=True)
    plugin.write_text(
        "const path = require('path');\n"
        f"{build._INLINE_CSS_ABSOLUTE_ID}\n",
        encoding="utf-8",
    )

    build.normalize_inline_css_ids(tmp_path)

    normalized = plugin.read_text(encoding="utf-8")
    assert build._INLINE_CSS_ABSOLUTE_ID not in normalized
    assert build._INLINE_CSS_RELATIVE_ID in normalized

    with pytest.raises(ValueError, match="expected absolute-path hash"):
        build.normalize_inline_css_ids(tmp_path)


def test_build_bundle_passes_with_matching_hashes(monkeypatch, tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(provenance_path, tarball, bundle, "scatter,scattergl,heatmap,table")

    monkeypatch.setattr(build, "_run", _fake_run_factory(tarball, bundle, "scatter,scattergl,heatmap,table"))
    monkeypatch.setattr(build, "normalize_inline_css_ids", lambda *_: None)
    lock_path = tmp_path / "package-lock.json"
    lock_path.write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    monkeypatch.setattr(build, "validate_build_environment", lambda *_, **__: lock_path)

    output = tmp_path / "plotly-starplot-3.3.1.min.js"
    build.build_bundle(
        plotly_version="3.3.1",
        output_path=output,
        provenance_path=provenance_path,
    )

    assert output.is_file()
    assert output.read_bytes() == bundle


def test_build_bundle_fails_when_output_hash_differs(monkeypatch, tmp_path):
    bundle = _bundle_content()
    bad_bundle = bundle.replace(b"custom", b"tamper")
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(provenance_path, tarball, bundle, "scatter,scattergl,heatmap,table")

    monkeypatch.setattr(build, "_run", _fake_run_factory(tarball, bad_bundle, "scatter,scattergl,heatmap,table"))
    monkeypatch.setattr(build, "normalize_inline_css_ids", lambda *_: None)
    lock_path = tmp_path / "package-lock.json"
    lock_path.write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    monkeypatch.setattr(build, "validate_build_environment", lambda *_, **__: lock_path)

    output = tmp_path / "plotly-starplot-3.3.1.min.js"
    with pytest.raises(ValueError, match="bundle SHA-256 mismatch"):
        build.build_bundle(
            plotly_version="3.3.1",
            output_path=output,
            provenance_path=provenance_path,
        )


def test_build_bundle_does_not_replace_existing_output_when_verification_fails(
    monkeypatch, tmp_path
):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(provenance_path, tarball, bundle, "scatter,scattergl,heatmap,table")
    monkeypatch.setattr(
        build,
        "_run",
        _fake_run_factory(tarball, bundle.replace(b"custom", b"tamper"), ""),
    )
    monkeypatch.setattr(build, "normalize_inline_css_ids", lambda *_: None)
    lock_path = tmp_path / "package-lock.json"
    lock_path.write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    monkeypatch.setattr(build, "validate_build_environment", lambda *_, **__: lock_path)
    output = tmp_path / "plotly-starplot-3.3.1.min.js"
    output.write_bytes(b"known-good-bundle")

    with pytest.raises(ValueError, match="bundle SHA-256 mismatch"):
        build.build_bundle(
            plotly_version="3.3.1",
            output_path=output,
            provenance_path=provenance_path,
        )

    assert output.read_bytes() == b"known-good-bundle"


def test_main_without_rebuild_verifies_existing_bundle_without_npm(monkeypatch, tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(provenance_path, tarball, bundle, "scatter,scattergl,heatmap,table")
    output = tmp_path / "plotly-starplot-3.3.1.min.js"
    output.write_bytes(bundle)
    _write_license(tmp_path)
    monkeypatch.setattr(build, "_npm_path", lambda *_: pytest.fail("npm called"))

    assert build.main(["--provenance", str(provenance_path)]) == 0


def test_main_requires_explicit_rebuild_before_calling_builder(monkeypatch, tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(provenance_path, tarball, bundle, "scatter,scattergl,heatmap,table")
    output = tmp_path / "plotly-starplot-3.3.1.min.js"
    output.write_bytes(bundle)
    _write_license(tmp_path)
    rebuilt: list[dict] = []
    monkeypatch.setattr(build, "build_bundle", lambda **kwargs: rebuilt.append(kwargs))

    build.main(["--provenance", str(provenance_path)])
    assert rebuilt == []

    build.main([
        "--provenance", str(provenance_path), "--rebuild",
        "--work-dir", "/private/tmp/starplot-plotly-test-rebuild",
    ])
    assert len(rebuilt) == 1


def test_main_cli_rebuild_derives_filename_but_uses_temporary_output(monkeypatch, tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(provenance_path, tarball, bundle, "scatter,scattergl,heatmap,table")

    built: list[dict] = []

    def fake_build_bundle(**kwargs):
        built.append(kwargs)
        return {}

    monkeypatch.setattr(build, "build_bundle", fake_build_bundle)

    build.main([
        "--provenance",
        str(provenance_path),
        "--rebuild",
        "--work-dir",
        "/private/tmp/starplot-plotly-test-output",
    ])

    assert built[0]["output_path"] == Path(
        "/private/tmp/starplot-plotly-test-output/plotly-starplot-3.3.1.min.js"
    )


def test_main_cli_rejects_unrecorded_trace_overrides(tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance_path = tmp_path / "PLOTLY_CUSTOM_BUNDLE.txt"
    _write_provenance(provenance_path, tarball, bundle, "scatter, scattergl, heatmap, table")

    with pytest.raises(SystemExit):
        build.main([
            "--provenance",
            str(provenance_path),
            "--rebuild",
            "--traces",
            "scatter,heatmap",
        ])


def test_npm_path_requires_existing_executable():
    with pytest.raises(RuntimeError, match="npm executable not found"):
        build._npm_path("/does/not/exist/npm")


def _patch_recipe(tmp_path, monkeypatch):
    """Small real git-apply fixture, exercising the same manifest contract."""
    import difflib

    monkeypatch.setattr(build, "ROOT", tmp_path)
    paths = ("src/lib/gl_format_color.js", "node_modules/regl-scatter2d/bundle.js")
    before, after = "original\n", "patched\n"
    patch = "".join("".join(difflib.unified_diff(
        before.splitlines(True), after.splitlines(True),
        fromfile=f"a/{path}", tofile=f"b/{path}",
    )) for path in paths)
    recipe_dir = tmp_path / "tools/plotly_bundle_patches"
    recipe_dir.mkdir(parents=True)
    patch_path = recipe_dir / "scalar-color-cache-v2.patch"
    patch_path.write_text(patch)
    recipe = {
        "upstream_version": "3.3.1", "patch_revision": "scalar-color-cache-v2",
        "patch_path": "tools/plotly_bundle_patches/scalar-color-cache-v2.patch",
        "patch_sha256": hashlib.sha256(patch.encode()).hexdigest(),
        "targets": [{"path": path,
                     "preimage_sha256": hashlib.sha256(before.encode()).hexdigest(),
                     "postimage_sha256": hashlib.sha256(after.encode()).hexdigest()}
                    for path in paths],
    }
    manifest = recipe_dir / "scalar-color-cache-v2.json"
    manifest.write_text(json.dumps(recipe))
    package = tmp_path / "package"
    for path in paths:
        target = package / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(before)
    provenance = {
        "source_patch_recipe": "tools/plotly_bundle_patches/scalar-color-cache-v2.json",
        "source_patch_recipe_sha256": build._sha256(manifest),
        "source_patch_sha256": build._sha256(patch_path),
    }
    return package, manifest, patch_path, recipe, provenance


def test_source_patch_applies_once_with_exact_postimages(tmp_path, monkeypatch):
    package, _, _, recipe, provenance = _patch_recipe(tmp_path, monkeypatch)
    build.apply_source_patch(package, provenance)
    for target in recipe["targets"]:
        assert build._sha256(package / target["path"]) == target["postimage_sha256"]
    with pytest.raises(ValueError, match="preimage"):
        build.apply_source_patch(package, provenance)


@pytest.mark.parametrize("fault", [
    "patch", "manifest", "missing", "preimage", "postimage", "unsafe", "symlink",
])
def test_source_patch_fails_closed(tmp_path, monkeypatch, fault):
    package, manifest, patch, recipe, provenance = _patch_recipe(tmp_path, monkeypatch)
    target = package / recipe["targets"][0]["path"]
    if fault == "patch":
        patch.write_text(patch.read_text() + "tamper\n")
    elif fault == "manifest":
        manifest.write_text(manifest.read_text() + " ")
    elif fault == "missing":
        target.unlink()
    elif fault == "preimage":
        target.write_text("wrong\n")
    elif fault == "symlink":
        outside = tmp_path / "outside"
        outside.write_text(target.read_text())
        target.unlink()
        target.symlink_to(outside)
    else:
        if fault == "unsafe":
            recipe["targets"][0]["path"] = "../escape"
        else:
            recipe["targets"][0]["postimage_sha256"] = "0" * 64
        manifest.write_text(json.dumps(recipe))
        provenance["source_patch_recipe_sha256"] = build._sha256(manifest)
    with pytest.raises(ValueError):
        build.apply_source_patch(package, provenance)


def test_offline_recipe_checks_patch_digest_without_source_or_npm(tmp_path, monkeypatch):
    _, _, patch, _, provenance = _patch_recipe(tmp_path, monkeypatch)
    build.verify_source_patch_recipe(provenance)
    patch.write_text(patch.read_text() + "tamper\n")
    with pytest.raises(ValueError, match="SHA-256"):
        build.verify_source_patch_recipe(provenance)


@pytest.mark.parametrize("label,bad", [
    ("Build Node.js version", "v26.5.1"), ("Build npm version", "11.17.1"),
])
def test_contract_cannot_repin_build_toolchain(tmp_path, label, bad):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance = tmp_path / "provenance.txt"
    _write_provenance(provenance, tarball, bundle, "scatter,scattergl,heatmap,table")
    text = provenance.read_text()
    text = text.replace(f"{label}: " + ("v26.5.0" if "Node" in label else "11.17.0"), f"{label}: {bad}")
    provenance.write_text(text)
    with pytest.raises(ValueError, match="toolchain"):
        build.bundle_contract(provenance)


def test_patched_metadata_cannot_masquerade_as_original(tmp_path):
    bundle = _bundle_content()
    tarball, *_ = _make_tarball(bundle)
    provenance = tmp_path / "provenance.txt"
    _write_provenance(provenance, tarball, bundle, "scatter,scattergl,heatmap,table")
    provenance.write_text(provenance.read_text() + "Source patch recipe: any.json\n")
    with pytest.raises(ValueError, match="patched Build kind"):
        build.bundle_contract(provenance)
