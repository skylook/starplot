"""Delivery-mode contracts for Scene HTML exports."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event, current_thread
from types import SimpleNamespace

import numpy as np
import pytest

from starplot.interactive import (
    ColumnarData,
    DataMode,
    InteractionPolicy,
    LibraryMode,
    SceneKind,
    SceneLayer,
    ScenePackage,
    export_scene_html,
    web_export,
)
from starplot.interactive.commands import CoordinateSpace
from starplot.interactive.scene import CoordinateEncoding, CoordinateEncodingKind
from tools import build_plotly_bundle


def _load_generated_inline_html_with_javascript(html: str, *, font_available=True) -> None:
    scripts = list(
        re.finditer(r"<script\b(?P<attrs>[^>]*)>(?P<content>.*?)</script>", html, re.DOTALL | re.IGNORECASE)
    )
    elements = {}
    for match in scripts:
        element_id = re.search(r'\bid="([^"]+)"', match["attrs"])
        if element_id:
            elements[element_id.group(1)] = match["content"]
    bootstrap = next(
        match["content"]
        for match in scripts
        if "window.__starplotRenderPromise" in match["content"]
    )
    loader = web_export._ASSETS / "starplot-scene-loader.js"
    script = """
const fs = require("node:fs");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const elements = Object.fromEntries(Object.entries(input.elements).map(
  ([id, textContent]) => [id, { textContent }],
));
const document = {
  body: { dataset: {} },
  getElementById(id) { return elements[id] || {}; },
  fonts: { load: async () => { await new Promise(resolve => setTimeout(resolve, 1)); fontLoaded = true; return input.fontAvailable ? [{}] : []; } },
};
let fontLoaded = false;
const atob = (value) => Buffer.from(value, "base64").toString("binary");
const window = { crypto: webcrypto, document, atob };
window.window = window;
window.globalThis = window;
const context = vm.createContext({
  window, globalThis: window, document, crypto: webcrypto, TextEncoder, TextDecoder,
  URL, URLSearchParams, Uint8Array, setTimeout, clearTimeout, console,
  atob,
});
vm.runInContext(fs.readFileSync(input.loader, "utf8"), context);
context.StarplotScene = window.StarplotScene;
window.StarplotScene.renderScene = async (_element, source) => {
  if (!fontLoaded) throw new Error("rendered before font loading completed");
  return source.loadManifest();
};
(async () => {
  vm.runInContext(input.bootstrap, context);
  await window.__starplotRenderPromise;
  if (document.body.dataset.starplotRendered !== "true") process.exitCode = 1;
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(
        ["node", "-e", script],
        input=json.dumps({"loader": str(loader), "elements": elements, "bootstrap": bootstrap,
                          "fontAvailable": font_available}),
        text=True,
        check=True,
        capture_output=True,
    )


@pytest.fixture(autouse=True)
def _chdir(tmp_path, monkeypatch):
    """Make every test run with ``tmp_path`` as the current directory.

    ``export_scene_html`` only accepts relative output paths; this lets the
    test suite continue to use ``tmp_path`` for assertions.
    """
    monkeypatch.chdir(tmp_path)


def _scene(layer_id="stars") -> ScenePackage:
    layer = SceneLayer(
        id=layer_id,
        kind=SceneKind.SCATTER,
        zorder=1,
        load_priority=1,
        space=CoordinateSpace.DATA,
        clip_id=None,
        style={"marker": {"symbol": "circle"}, "palette_id": "stars"},
        palette=("#ffffff",),
        interaction=InteractionPolicy.HOVER,
        hover_fields=("name",),
        coordinate_encoding={
            "x": CoordinateEncoding(CoordinateEncodingKind.ABSOLUTE_F64),
            "y": CoordinateEncoding(CoordinateEncodingKind.ABSOLUTE_F64),
        },
        data=ColumnarData.from_mapping({
            "x": np.array([1.0]), "y": np.array([2.0]),
            "size": np.array([3.0], dtype=np.float32),
            "color_index": np.array([0], dtype=np.uint8),
            "opacity": np.array([1.0], dtype=np.float32),
            "name": np.array(["Rigel"]),
        }),
    )
    return ScenePackage(
        layers=(layer,), projection_info={}, style_info={},
        viewport={"reference_width": 100, "reference_height": 100}, clips={},
        palettes={"stars": ("#ffffff",)},
    )


@pytest.mark.parametrize(
    ("data_mode", "library_mode"),
    [
        (DataMode.INLINE, LibraryMode.CDN),
        (DataMode.EXTERNAL, LibraryMode.CDN),
        (DataMode.REMOTE, LibraryMode.CDN),
    ],
)
def test_modes_preserve_identical_scene_hash(tmp_path, data_mode, library_mode):
    expected = export_scene_html(
        _scene(), "chart.html", data_mode=DataMode.INLINE,
        library_mode=LibraryMode.CDN,
    )
    result = export_scene_html(
        _scene(), "chart.html", data_mode=data_mode,
        library_mode=library_mode,
        data_url="https://example.test/api/scenes/rigel",
    )
    assert result.scene_hash == expected.scene_hash
    assert result.manifest_bytes == expected.manifest_bytes
    assert result.layer_bytes["stars"]


@pytest.mark.parametrize("mode", [*DataMode, *LibraryMode])
def test_export_modes_preserve_string_enum_semantics(mode):
    assert str(mode) == mode.value


def test_external_default_writes_hashed_arrow_bundle(tmp_path):
    result = export_scene_html(_scene(), "chart.html")
    assert result.bundle_path == tmp_path / "chart.scene"
    manifest = json.loads((result.bundle_path / "manifest.json").read_bytes())
    arrow = result.bundle_path / manifest["layers"][0]["data_source"]["uri"]
    assert arrow.read_bytes() == result.layer_bytes["stars"]
    assert manifest["layers"][0]["data_source"]["uri"].endswith(".arrow")
    assert len(manifest["layers"][0]["data_source"]["uri"].split("-")[1].split(".")[0]) == 64
    assert (result.bundle_path / "palettes.json").is_file()


def _bundle_files(bundle):
    return {
        path.relative_to(bundle): path.read_bytes()
        for path in bundle.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("library_mode", list(LibraryMode))
def test_external_reexport_replaces_generated_bundle(tmp_path, library_mode):
    old = export_scene_html(_scene(), "chart.html", library_mode=library_mode)
    old_files = _bundle_files(old.bundle_path)
    new = export_scene_html(_scene("updated-stars"), "chart.html")
    assert new.bundle_path == old.bundle_path
    assert new.scene_hash != old.scene_hash
    assert old_files[Path("manifest.json")] != new.manifest_bytes
    assert (new.bundle_path / "manifest.json").read_bytes() == new.manifest_bytes
    assert json.loads(new.manifest_bytes)["layers"][0]["id"] == "updated-stars"
    assert new.html_path == tmp_path / "chart.html"


def test_external_reexport_preserves_unrelated_previous_directory(tmp_path):
    export_scene_html(_scene(), "chart.html")
    unrelated = tmp_path / ".chart.scene.previous"
    unrelated.mkdir()
    marker = unrelated / "personal-data.txt"
    marker.write_bytes(b"not owned by starplot")
    export_scene_html(_scene("updated-stars"), "chart.html")
    assert marker.read_bytes() == b"not owned by starplot"


@pytest.mark.parametrize("generated", [False, True])
def test_external_export_rejects_bundle_with_unrelated_contents(tmp_path, generated):
    bundle = tmp_path / "chart.scene"
    if generated:
        export_scene_html(_scene(), "chart.html")
    else:
        bundle.mkdir()
    (bundle / "personal-data.txt").write_bytes(b"not owned by starplot")
    before = _bundle_files(bundle)
    page = tmp_path / "chart.html"
    old_html = page.read_bytes() if page.exists() else None
    with pytest.raises((ValueError, OSError)):
        export_scene_html(_scene("updated-stars"), "chart.html")
    assert _bundle_files(bundle) == before
    assert (page.read_bytes() if page.exists() else None) == old_html


def test_external_export_rejects_symlink_bundle(tmp_path):
    original = export_scene_html(_scene(), "original.html")
    before = _bundle_files(original.bundle_path)
    link = tmp_path / "chart.scene"
    link.symlink_to(original.bundle_path, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        export_scene_html(_scene("updated-stars"), "chart.html")
    assert link.is_symlink()
    assert _bundle_files(original.bundle_path) == before


@pytest.mark.parametrize("pack_small_layers", [False, True, None])
def test_external_failed_html_publication_preserves_previous_export(
    monkeypatch, pack_small_layers,
):
    old_scene = _scene()
    if pack_small_layers is None:
        monkeypatch.setattr(web_export, "_SMALL_PACK_AUTO_MIN_URIS", 32)
    if pack_small_layers is not False:
        old_scene = replace(old_scene, layers=tuple(
            replace(old_scene.layers[0], id=f"stars-{i}") for i in range(32)
        ))
    old = export_scene_html(
        old_scene, "chart.html", pack_small_layers=pack_small_layers,
        library_mode="directory" if pack_small_layers is None else None,
    )
    if pack_small_layers is not False:
        assert list(old.bundle_path.glob("layers-*.bin"))
    old_html = old.html_path.read_bytes()
    before = _bundle_files(old.bundle_path)
    real_replace = web_export.os.replace

    def fail_page_publication(source, destination):
        if Path(destination) == old.html_path:
            raise OSError("injected HTML publication failure")
        return real_replace(source, destination)

    monkeypatch.setattr(web_export.os, "replace", fail_page_publication)
    with pytest.raises(OSError, match="injected HTML publication failure"):
        export_scene_html(_scene("updated-stars"), "chart.html")
    assert old.html_path.read_bytes() == old_html
    assert _bundle_files(old.bundle_path) == before


def test_external_failed_bundle_install_and_rollback_preserve_recoverable_old_bytes(
    tmp_path, monkeypatch,
):
    old = export_scene_html(_scene(), "chart.html")
    old_html = old.html_path.read_bytes()
    before = _bundle_files(old.bundle_path)
    real_replace = web_export.os.replace
    failures = []

    def fail_bundle_renames(source, destination):
        if Path(destination) == old.bundle_path:
            failures.append(Path(source))
            raise OSError("injected bundle rename failure")
        return real_replace(source, destination)

    monkeypatch.setattr(web_export.os, "replace", fail_bundle_renames)
    with pytest.raises(OSError):
        export_scene_html(_scene("updated-stars"), "chart.html")
    assert failures, "did not exercise a bundle publication failure"
    assert old.html_path.read_bytes() == old_html
    assert any(
        _bundle_files(manifest.parent) == before
        for manifest in tmp_path.rglob("manifest.json")
    ), "old bundle bytes irrecoverable after failed publication/rollback"


def test_external_concurrent_publish_keeps_page_and_bundle_consistent(tmp_path, monkeypatch):
    base = _scene()
    packed = replace(base, layers=tuple(
        replace(base.layers[0], id=f"stars-{i}") for i in range(32)
    ))
    page = tmp_path / "chart.html"
    bundle = page.with_suffix(".scene")
    real_replace = web_export.os.replace
    publishing_first = Event()
    release_first = Event()

    def delayed_page_publication(source, destination):
        if (Path(destination) == page and current_thread().name.startswith("first-export")):
            publishing_first.set()
            if not release_first.wait(15):
                raise RuntimeError("test did not release first publisher")
        return real_replace(source, destination)

    monkeypatch.setattr(web_export.os, "replace", delayed_page_publication)
    with (
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="first-export") as first_pool,
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="second-export") as second_pool,
    ):
        first = first_pool.submit(export_scene_html, packed, page, pack_small_layers=True)
        try:
            assert publishing_first.wait(10)
            second = second_pool.submit(export_scene_html, base, page)
            # Let a conflicting writer complete if not guarded; a locking exporter
            # may instead block or explicitly reject the simultaneous invocation.
            try:
                second.result(timeout=2)
            except (TimeoutError, OSError):
                pass
        finally:
            release_first.set()
        first.result(timeout=10)
        try:
            second.result(timeout=10)
        except OSError:
            pass

    html = page.read_text()
    pack = re.search(r'smallLayerPackV1:"([^"\n]+)"', html)
    if pack:
        assert (bundle / pack.group(1)).is_file(), "published page references a missing pack"
        assert len(json.loads((bundle / "manifest.json").read_bytes())["layers"]) == 32
    else:
        assert len(json.loads((bundle / "manifest.json").read_bytes())["layers"]) == 1


def test_external_pack_keeps_scene_contract_and_only_writes_one_copy():
    scene = _scene()
    layer = scene.layers[0]
    large = replace(
        layer,
        id="large",
        data=ColumnarData.from_mapping({
            name: np.repeat(layer.data[name], 1024) for name in layer.data.columns
        }),
    )
    scene = replace(
        scene,
        layers=(*[replace(layer, id=f"stars-{i}") for i in range(32)], large),
    )
    ordinary = export_scene_html(scene, "ordinary.html")
    packed = export_scene_html(scene, "packed.html", pack_small_layers=True)
    assert packed.manifest_bytes == ordinary.manifest_bytes
    assert packed.scene_hash == ordinary.scene_hash
    manifest = json.loads(packed.manifest_bytes)
    (pack,) = packed.bundle_path.glob("layers-*.bin")
    assert pack.read_bytes() == b"".join(
        packed.layer_bytes[x["id"]] for x in manifest["layers"] if x["id"] != "large"
    )
    (loose,) = packed.bundle_path.glob("*.arrow")
    assert loose.read_bytes() == packed.layer_bytes["large"]
    assert f'smallLayerPackV1:"{pack.name}"' in packed.html_path.read_text()


def test_pack_is_external_only_and_small_scenes_keep_loose_files():
    result = export_scene_html(_scene(), "few.html", pack_small_layers=True)
    assert len(list(result.bundle_path.glob("*.arrow"))) == 1
    assert not list(result.bundle_path.glob("layers-*.bin"))
    with pytest.raises(ValueError, match="external"):
        export_scene_html(
            _scene(), "inline.html", data_mode="inline", pack_small_layers=True
        )


def test_auto_pack_counts_distinct_eligible_uris_and_preserves_caps():
    def entries(count, *, duplicate=False, size=1):
        layers = [
            SimpleNamespace(
                id=str(i), byte_length=size,
                data_source=SimpleNamespace(uri="same" if duplicate else str(i)),
            )
            for i in range(count)
        ]
        payload = b"x" * size
        return SimpleNamespace(layers=layers), {item.id: payload for item in layers}

    choose = web_export._small_pack_entries
    assert not choose(*entries(511), automatic=True)
    assert len(choose(*entries(512), automatic=True)) == 512
    assert not choose(*entries(600, duplicate=True), automatic=True)
    assert not choose(*entries(512, size=4097), automatic=True)
    assert len(choose(*entries(1024, size=4096), automatic=True)) == 1024
    assert not choose(*entries(1025, size=4096), automatic=True)
    assert not choose(*entries(31), automatic=False)
    assert len(choose(*entries(32), automatic=False)) == 32


def test_auto_directory_pack_matches_explicit_pack_and_loose_reexport(monkeypatch):
    # Keep an actual manifest/Arrow/filesystem integration test inexpensive;
    # the production 512-URI boundary is covered above.
    monkeypatch.setattr(web_export, "_SMALL_PACK_AUTO_MIN_URIS", 32)
    scene = _scene()
    scene = replace(scene, layers=tuple(
        replace(scene.layers[0], id=f"stars-{i}") for i in range(32)
    ))
    kwargs = {"data_mode": "external", "library_mode": "directory"}
    automatic = export_scene_html(scene, "chart.html", **kwargs)
    explicit = export_scene_html(scene, "explicit.html", **kwargs, pack_small_layers=True)
    assert automatic.manifest_bytes == explicit.manifest_bytes
    assert automatic.scene_hash == explicit.scene_hash
    assert automatic.layer_bytes == explicit.layer_bytes
    (pack,) = automatic.bundle_path.glob("layers-*.bin")
    assert pack.read_bytes() == (explicit.bundle_path / pack.name).read_bytes()
    assert pack.read_bytes() == b"".join(
        automatic.layer_bytes[layer["id"]]
        for layer in json.loads(automatic.manifest_bytes)["layers"]
    )
    assert f'smallLayerPackV1:"{pack.name}"' in automatic.html_path.read_text()
    assert not list(automatic.bundle_path.glob("*.arrow"))

    loose = export_scene_html(scene, "chart.html", **kwargs, pack_small_layers=False)
    assert loose.manifest_bytes == automatic.manifest_bytes
    assert loose.layer_bytes == automatic.layer_bytes
    assert not list(loose.bundle_path.glob("layers-*.bin"))
    assert "smallLayerPackV1:" not in loose.html_path.read_text()
    for layer in json.loads(loose.manifest_bytes)["layers"]:
        assert (
            loose.bundle_path / layer["data_source"]["uri"]
        ).read_bytes() == loose.layer_bytes[layer["id"]]

    # Replacing a previously loose bundle must remove its stale loose files.
    repacked = export_scene_html(scene, "chart.html", **kwargs)
    assert repacked.scene_hash == loose.scene_hash
    assert (repacked.bundle_path / pack.name).is_file()
    assert not list(repacked.bundle_path.glob("*.arrow"))


@pytest.mark.parametrize(
    ("data_mode", "library_mode", "expected_loose"),
    [("external", "cdn", True), ("external", "inline", True),
     ("inline", "cdn", False), ("remote", "cdn", False)],
)
def test_auto_pack_leaves_other_modes_unchanged(
    monkeypatch, data_mode, library_mode, expected_loose,
):
    monkeypatch.setattr(web_export, "_SMALL_PACK_AUTO_MIN_URIS", 32)
    scene = _scene()
    scene = replace(scene, layers=tuple(
        replace(scene.layers[0], id=f"stars-{i}") for i in range(32)
    ))
    result = export_scene_html(
        scene, "chart.html", data_mode=data_mode, library_mode=library_mode,
        data_url="https://example.test/scenes/chart/manifest.json",
    )
    assert "smallLayerPackV1:" not in result.html_path.read_text()
    if expected_loose:
        assert len(list(result.bundle_path.glob("*.arrow"))) == 32
        assert not list(result.bundle_path.glob("layers-*.bin"))
    else:
        assert result.bundle_path is None


def test_inline_embeds_exact_arrow_payload(tmp_path):
    result = export_scene_html(_scene(), "chart.html", data_mode="inline", library_mode="cdn")
    html = result.html_path.read_text(encoding="utf-8")
    payload = base64.b64encode(result.layer_bytes["stars"]).decode("ascii")
    assert payload in html
    assert 'application/vnd.apache.arrow.stream' in html


@pytest.mark.parametrize("mode", ["inline", "external", "remote"])
def test_export_embeds_requested_inter_fonts_and_waits_for_loading(tmp_path, mode):
    scene = _scene()
    scene = replace(scene, layers=(replace(scene.layers[0], style={
        **scene.layers[0].style,
        "font_name": "Inter", "font_weight": "bold", "font_style": "italic",
    }),))
    result = export_scene_html(scene, "font.html", data_mode=mode, library_mode="cdn",
                               data_url="https://example.test/scene")
    html = result.html_path.read_text()
    assert "@font-face" in html
    assert "data:font/ttf;base64," in html
    assert "font-weight:700;font-style:italic" in html
    assert "SIL OPEN FONT LICENSE" in html
    assert "document.fonts.load" in html
    assert html.index("document.fonts.load") < html.index("StarplotScene.renderScene(")


def test_directory_fonts_use_licensed_assets_not_embedded_payloads(tmp_path):
    result = export_scene_html(_scene(), "font.html", library_mode="directory")
    html = result.html_path.read_text()
    assert "data:font/ttf" not in html
    assert "font.scene/assets/fonts/Inter-Regular.ttf" in html
    fonts = result.bundle_path / "assets" / "fonts"
    assert (fonts / "Inter-Regular.ttf").read_bytes() == (
        web_export._FONT_ASSETS / "Inter-Regular.ttf"
    ).read_bytes()
    assert (fonts / "LICENSE.txt").is_file()
    assert not (fonts / "Inter-Bold.ttf").exists()
    assert len(html.encode()) < 20_000


def test_requested_didot_face_and_legend_weight_are_bundled(tmp_path):
    scene = replace(_scene(), viewport={
        **_scene().viewport, "legend_font_name": "GFS Didot",
        "legend_title_font_name": "Inter", "legend_title_font_weight": 700,
    })
    result = export_scene_html(scene, "fonts.html", library_mode="directory")
    html = result.html_path.read_text()
    assert "font-family:'GFS Didot'" in html
    assert (result.bundle_path / "assets/fonts/GFSDidot-Regular.ttf").is_file()
    assert (result.bundle_path / "assets/fonts/GFSDidot-OFL.txt").is_file()
    assert (result.bundle_path / "assets/fonts/Inter-Bold.ttf").is_file()
    assert "Starplot font failed to load" in html


def test_bootstrap_reports_missing_font_instead_of_rendering_fallback(tmp_path):
    result = export_scene_html(_scene(), "fonts.html", data_mode="inline", library_mode="cdn")
    with pytest.raises(subprocess.CalledProcessError) as error:
        _load_generated_inline_html_with_javascript(result.html_path.read_text(), font_available=False)
    assert "Starplot font failed to load: normal 400 12px Inter" in error.value.stderr


def test_inline_bootstrap_loads_exact_canonical_manifest_text(tmp_path):
    layer_id = "x</script><script>globalThis.pwn=1</script><script>"
    result = export_scene_html(
        _scene(layer_id), "chart.html", data_mode="inline", library_mode="cdn"
    )
    html = result.html_path.read_text(encoding="utf-8")

    _load_generated_inline_html_with_javascript(html)


def test_inline_payload_indexes_follow_manifest_order_not_opaque_layer_id_order(tmp_path):
    first = _scene("z-layer").layers[0]
    second = replace(
        first,
        id="a-layer",
        zorder=0,
        data=ColumnarData.from_mapping({
            **first.data.columns,
            "x": np.array([42.0]),
        }),
    )
    scene = replace(_scene("z-layer"), layers=(first, second))
    result = export_scene_html(
        scene, "inline.html", data_mode="inline", library_mode="cdn"
    )
    manifest = json.loads(result.manifest_bytes)
    payloads = re.findall(
        r'id="starplot-layer-\d+" type="application/vnd.apache.arrow.stream">([^<]+)</script>',
        result.html_path.read_text(encoding="utf-8"),
    )
    assert [base64.b64decode(value) for value in payloads] == [
        result.layer_bytes[layer["id"]] for layer in manifest["layers"]
    ]


@pytest.mark.parametrize("data_mode", [DataMode.INLINE, DataMode.EXTERNAL, DataMode.REMOTE])
def test_every_export_shell_has_full_viewport_and_render_completion_signal(tmp_path, data_mode):
    result = export_scene_html(
        _scene(),
        f"{data_mode}.html",
        data_mode=data_mode,
        library_mode=LibraryMode.CDN,
        data_url="https://example.test/api/scenes/rigel",
    )
    html = result.html_path.read_text(encoding="utf-8")
    assert "html,body,#starplot-chart{width:100%;height:100%;margin:0;overflow:hidden}" in html
    assert "window.__starplotRenderPromise=Promise.all" in html
    assert "StarplotScene.renderScene" in html
    assert "document.body.dataset.starplotRendered='true'" in html
    assert "document.body.dataset.starplotError=error.message" in html


def test_remote_requires_safe_absolute_url(tmp_path):
    with pytest.raises(ValueError, match="data_url"):
        export_scene_html(_scene(), "chart.html", data_mode="remote")
    with pytest.raises(ValueError, match="http"):
        export_scene_html(_scene(), "chart.html", data_mode="remote", data_url="file:///tmp/scene")
    with pytest.raises(ValueError, match=".html"):
        export_scene_html(_scene(), "..", data_mode="inline")


def test_remote_shell_uses_exact_manifest_url(tmp_path):
    result = export_scene_html(
        _scene(), "chart.html", data_mode="remote",
        data_url="https://example.test/api/scenes/rigel",
    )
    html = result.html_path.read_text(encoding="utf-8")
    assert "RemoteSceneSource" in html
    assert "https://example.test/api/scenes/rigel" in html
    assert '"https://example.test"' in html
    assert "application/vnd.apache.arrow.stream" not in html


def test_allowed_data_origins_reject_paths_and_normalize_duplicates(tmp_path):
    with pytest.raises(ValueError, match="allowed_data_origins"):
        export_scene_html(
            _scene(), "chart.html", data_mode="remote",
            data_url="https://example.test/manifest.json",
            allowed_data_origins=("https://example.test/path",),
        )
    result = export_scene_html(
        _scene(), "chart.html", data_mode="remote",
        data_url="https://example.test/manifest.json",
        allowed_data_origins=("https://cdn.test/", "https://cdn.test"),
    )
    assert result.html_path.read_text(encoding="utf-8").count('"https://cdn.test"') == 1


def test_remote_includes_manifest_origin_in_allowed_data_origins(tmp_path):
    result = export_scene_html(
        _scene(), "chart.html", data_mode="remote",
        data_url="https://example.test/manifest.json",
        allowed_data_origins=("https://cdn.test/",),
    )
    html = result.html_path.read_text(encoding="utf-8")
    assert '"https://example.test"' in html
    assert '"https://cdn.test"' in html


def test_directory_libraries_are_written_inside_the_owned_bundle(tmp_path):
    result = export_scene_html(
        _scene(), "chart.html", library_mode=LibraryMode.DIRECTORY
    )
    html = result.html_path.read_text(encoding="utf-8")
    assert (
        'src="chart.scene/assets/plotly-starplot-3.3.1-starplot-color-v2.min.js"' in html
    )
    assert (result.bundle_path / "assets" / "starplot-scene-loader.js").is_file()
    selection = result.bundle_path / "assets" / "starplot-selection.js"
    assert selection.read_bytes() == (web_export._ASSETS / selection.name).read_bytes()
    assert web_export._sri_hash(selection.read_bytes()) in html
    assert html.index(selection.name) < html.index("plotly-scene-adapter.js")
    assert (result.bundle_path / "assets" / "apache-arrow-21.1.0.min.js").is_file()


@pytest.mark.parametrize("failure", ["none", "manifest", "font", "selection-runtime"])
def test_directory_startup_waits_for_ordered_deferred_scripts_and_overlaps_manifest_fonts(tmp_path, failure):
    result = export_scene_html(_scene(), "chart.html", library_mode=LibraryMode.DIRECTORY)
    html = result.html_path.read_text(encoding="utf-8")
    scripts = list(re.finditer(r"<script\b(?P<attrs>[^>]*)>(?P<content>.*?)</script>", html, re.DOTALL))
    external = [m["attrs"] for m in scripts if 'src="' in m["attrs"]]
    assert len(external) == 5
    assert all(re.search(r"\bdefer\b", attrs) and 'integrity="sha384-' in attrs for attrs in external)
    bootstrap = next(m["content"] for m in scripts if "window.__starplotRenderPromise" in m["content"])
    script = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const events = [];
let start, doneManifest, failManifest, doneFont;
const failure = process.argv[1];
const document = {
  body: {dataset:{}}, getElementById: () => ({}),
  addEventListener(name, handler, options) {
    if (name !== 'DOMContentLoaded' || !options.once) throw Error('invalid startup gate');
    start = handler;
  },
  fonts: {load: () => {events.push('font'); return new Promise(r => {doneFont = r;});}},
};
const window = {};
const context = vm.createContext({window, document, console});
vm.runInContext(fs.readFileSync(0, 'utf8'), context);
if (!window.__starplotRenderPromise || !start || events.length) throw Error('startup was not deferred');
context.Plotly = {react() {}};
context.Arrow = {tableFromIPC() {}};
context.StarplotScene = {
  StaticSceneSource: class {loadManifest() {events.push('manifest'); return new Promise((r,j) => {doneManifest=r; failManifest=j;});}},
  installNativeSelection() {},
  renderScene: async () => {events.push('render');},
};
(async () => {
  if (failure === 'selection-runtime') delete context.StarplotScene.installNativeSelection;
  start(); await Promise.resolve();
  if (failure === 'selection-runtime') {
    let failed = false;
    try {await window.__starplotRenderPromise;} catch (_) {failed = true;}
    if (!failed || events.length || !document.body.dataset.starplotError || document.body.dataset.starplotRendered) throw Error('missing runtime was not rejected');
    return;
  }
  if (!events.includes('manifest') || !events.includes('font') || events.includes('render')) throw Error('manifest/font concurrency');
  if (failure === 'manifest') failManifest(Error('manifest rejected')); else doneManifest({});
  await Promise.resolve();
  if (events.includes('render')) throw Error('render before font');
  doneFont(failure === 'font' ? [] : [{}]);
  if (failure !== 'none') {
    let failed = false;
    try {await window.__starplotRenderPromise;} catch (_) {failed = true;}
    if (!failed || events.includes('render') || !document.body.dataset.starplotError || document.body.dataset.starplotRendered) throw Error('failed startup rendered or hid error');
    return;
  }
  await window.__starplotRenderPromise;
  if (events.at(-1)!=='render' || document.body.dataset.starplotRendered!=='true') throw Error('missing completion');
})().catch(error => {console.error(error); process.exitCode=1;});
"""
    subprocess.run(["node", "-e", script, failure], input=bootstrap, text=True, check=True, capture_output=True)


def test_offline_modes_use_the_reviewed_custom_plotly_bundle(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "plotly.offline.get_plotlyjs",
        lambda: (_ for _ in ()).throw(
            AssertionError("offline exports must not use the full Plotly bundle")
        ),
    )

    external = export_scene_html(
        _scene(), "external.html", library_mode=LibraryMode.DIRECTORY
    )
    custom = (
        external.bundle_path
        / "assets"
        / "plotly-starplot-3.3.1-starplot-color-v2.min.js"
    )
    payload = custom.read_bytes()
    html = external.html_path.read_text(encoding="utf-8")
    contract = build_plotly_bundle.bundle_contract()
    assert len(payload) == int(contract.provenance["output_bytes"])
    assert hashlib.sha256(payload).hexdigest() == contract.provenance["output_sha256"]
    assert b"plotly.js (starplot - minified) v3.3.1" in payload[:256]
    assert f'integrity="{contract.provenance["output_sri"]}"' in html

    inline = export_scene_html(
        _scene(), "inline.html", data_mode="inline", library_mode="inline"
    )
    inline_html = inline.html_path.read_text(encoding="utf-8")
    assert "plotly.js (starplot - minified) v3.3.1" in inline_html
    assert "plotly.js v3.3.1. Copyright 2012-2025" not in inline_html


def test_cdn_integrity_is_version_pinned_and_does_not_depend_on_downloaded_bytes(
    monkeypatch,
):
    monkeypatch.setattr("plotly.offline.get_plotlyjs_version", lambda: "3.0.1")
    monkeypatch.setattr(
        "plotly.offline.get_plotlyjs", lambda: "globalThis.tampered = true;"
    )
    monkeypatch.setattr(
        web_export,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("CDN export must not fetch scripts to derive their SRI")
        ),
        raising=False,
    )

    result = export_scene_html(
        _scene(), "chart.html", data_mode="inline", library_mode="cdn"
    )
    html = result.html_path.read_text(encoding="utf-8")

    assert (
        'integrity="sha384-8cEu0XVLh4s92OG4Ua4ZS75MN//b+0KqyCrhQqaXgHMVHnKC3DNVhwUyH5spa1J2"'
        in html
    )
    assert (
        'integrity="sha384-ZLJeD2tDjUehiBbpE2rlA9XezXOj3fe6wSDijZ2/fB3S+vLWujzDGYI4GfPY5Bqz"'
        in html
    )


def test_cdn_unreviewed_runtime_fails_closed_with_actionable_message(monkeypatch):
    monkeypatch.setattr("plotly.offline.get_plotlyjs_version", lambda: "4.1.1")
    with pytest.raises(RuntimeError, match="CDN integrity is not pinned.*4.1.1") as error:
        web_export._libraries(LibraryMode.CDN, None)
    assert "library_mode='directory' or 'inline'" in str(error.value)


def test_cdn_integrity_pins_plotly_3_3_1(monkeypatch):
    monkeypatch.setattr("plotly.offline.get_plotlyjs_version", lambda: "3.3.1")

    result = export_scene_html(
        _scene(), "chart.html", data_mode="inline", library_mode="cdn"
    )
    html = result.html_path.read_text(encoding="utf-8")

    assert (
        'src="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@3.3.1/plotly.min.js"'
        in html
    )
    assert (
        'integrity="sha384-SsOMajmLeeY81sOzGCn88NjTdDwa+nz3Lb1ZNouSdXAz5TBsvD+Pwgf1Iqtxns6c"'
        in html
    )


def test_untrusted_layer_ids_never_control_paths_or_html_ids(tmp_path):
    layer_id = 'x/../../escaped"></script><script>globalThis.pwn=1</script><script id="z'
    external = export_scene_html(_scene(layer_id), "chart.html")
    arrow_names = [path.name for path in external.bundle_path.glob("*.arrow")]
    assert len(arrow_names) == 1
    assert arrow_names[0].startswith("layer-")
    assert "/" not in arrow_names[0]
    inline = export_scene_html(_scene(layer_id), "inline.html", data_mode="inline", library_mode="cdn")
    html = inline.html_path.read_text(encoding="utf-8")
    assert "starplot-layer-0" in html
    assert "<script>globalThis.pwn=1</script>" not in html


def test_untrusted_layer_ids_escape_uppercase_script_end_tags(tmp_path):
    layer_id = 'x"></SCRIPT><script nonce="PWN">alert(1)</script><script id="z'
    inline = export_scene_html(_scene(layer_id), "inline.html", data_mode="inline", library_mode="cdn")
    html = inline.html_path.read_text(encoding="utf-8")
    assert "starplot-layer-0" in html
    assert "</SCRIPT>" not in html
    assert '<script nonce="PWN">alert(1)</script>' not in html


def test_remote_rejects_unsafe_data_url_host_characters(tmp_path):
    with pytest.raises(ValueError, match="unsafe"):
        export_scene_html(
            _scene(), "chart.html", data_mode="remote",
            data_url='https://examp"le.test/manifest.json',
        )


def test_remote_rejects_unsafe_data_url_characters(tmp_path):
    for bad in (
        "https://example.com/foo<bar",
        "https://example.com/foo bar",
        "https://example.com/foo{bar",
    ):
        with pytest.raises(ValueError, match="unsafe"):
            export_scene_html(_scene(), "chart.html", data_mode="remote", data_url=bad)


def test_remote_accepts_valid_url_specials(tmp_path):
    # Single quotes, at-signs in paths, and percent-encoding are valid URL characters.
    result = export_scene_html(
        _scene(), "chart.html", data_mode="remote",
        data_url="https://example.com/user'file%20name@tag?x=a'b",
    )
    html = result.html_path.read_text(encoding="utf-8")
    assert "https://example.com/user'file%20name@tag?x=a'b" in html


def test_remote_rejects_userinfo_and_fragments_and_bad_percent_encoding(tmp_path):
    with pytest.raises(ValueError, match="userinfo"):
        export_scene_html(
            _scene(), "chart.html", data_mode="remote",
            data_url="https://user:pass@example.test/manifest.json",
        )
    with pytest.raises(ValueError, match="fragment"):
        export_scene_html(
            _scene(), "chart.html", data_mode="remote",
            data_url="https://example.test/manifest.json#fragment",
        )
    with pytest.raises(ValueError, match="percent-encoding"):
        export_scene_html(
            _scene(), "chart.html", data_mode="remote",
            data_url="https://example.test/manifest%GH.json",
        )


def test_allowed_data_origins_reject_unsafe_host_characters(tmp_path):
    with pytest.raises(ValueError, match="unsafe"):
        export_scene_html(
            _scene(), "chart.html", data_mode="remote",
            data_url="https://example.test/manifest.json",
            allowed_data_origins=("https://examp\"le.test",),
        )
    with pytest.raises(ValueError, match="unsafe"):
        export_scene_html(
            _scene(), "chart.html", data_mode="remote",
            data_url="https://example.test/manifest.json",
            allowed_data_origins=("https://trusted.test@evil.test",),
        )


def test_directory_script_src_is_html_escaped(tmp_path):
    result = export_scene_html(
        _scene(), "foo&bar.html", library_mode=LibraryMode.DIRECTORY,
    )
    html = result.html_path.read_text(encoding="utf-8")
    assert 'src="foo&amp;bar.scene/assets/' in html
    assert 'src="foo&bar.scene/assets/' not in html
    assert "<script" in html


@pytest.mark.parametrize("name", ["foo#bar.html", "sky:night.html"])
def test_unsafe_filename_characters_are_rejected(tmp_path, name):
    with pytest.raises(ValueError, match="unsafe"):
        export_scene_html(_scene(), tmp_path / name)
    assert not (tmp_path / name).exists()


def test_remote_csp_meta_attribute_is_well_formed(tmp_path):
    result = export_scene_html(
        _scene(), "chart.html", data_mode="remote",
        data_url="https://example.test/api/scenes/rigel",
        allowed_data_origins=("https://cdn.test/",),
    )
    html = result.html_path.read_text(encoding="utf-8")
    m = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', html)
    assert m, "CSP meta tag is malformed or unterminated"
    policy = m.group(1)
    assert "'self'" in policy
    assert "https://example.test" in policy
    assert "https://cdn.test" in policy


def test_remote_accepts_tilde_in_url_path(tmp_path):
    # Tilde is a valid RFC 3986 unreserved character, most common in paths.
    result = export_scene_html(
        _scene(), "chart.html", data_mode="remote",
        data_url="https://example.com/~user/manifest.json",
    )
    html = result.html_path.read_text(encoding="utf-8")
    assert "https://example.com/~user/manifest.json" in html


def test_remote_accepts_ipv6_and_underscore_hosts(tmp_path):
    for valid in (
        "https://[2001:db8::1]:8080/manifest.json",
        "https://foo_bar.test/manifest.json",
    ):
        result = export_scene_html(_scene(), "chart.html", data_mode="remote", data_url=valid)
        assert valid in result.html_path.read_text(encoding="utf-8")


def test_remote_rejects_malformed_host_port(tmp_path):
    for bad in (
        "https://example:test.com:8080/manifest.json",
        "https://example.test:abc/manifest.json",
        "https://example.com:80.evil.com/manifest.json",
    ):
        with pytest.raises(ValueError, match="unsafe|invalid"):
            export_scene_html(_scene(), "chart.html", data_mode="remote", data_url=bad)


def test_allowed_data_origins_reject_malformed_host_port(tmp_path):
    for bad in (
        "https://example:test.com:8080",
        "https://example.test:abc",
        "https://example.com:80.evil.com",
    ):
        with pytest.raises(ValueError, match="unsafe|invalid"):
            export_scene_html(
                _scene(), "chart.html", data_mode="remote",
                data_url="https://example.test/manifest.json",
                allowed_data_origins=(bad,),
            )


def test_absolute_output_paths_are_accepted(tmp_path):
    """Absolute paths are a legitimate use case for library callers."""
    abs_path = tmp_path / "abs.html"
    result = export_scene_html(_scene(), abs_path)
    assert result.html_path == abs_path.resolve()
    assert abs_path.exists()


@pytest.mark.parametrize("absolute", [False, True])
def test_output_symlink_cannot_resolve_to_non_html_file(tmp_path, absolute):
    target = tmp_path / "personal-data.txt"
    target.write_bytes(b"not an HTML export")
    alias = tmp_path / "chart.html"
    alias.symlink_to(target)
    with pytest.raises(ValueError, match="html"):
        export_scene_html(_scene(), alias if absolute else alias.name)
    assert target.read_bytes() == b"not an HTML export"


def test_relative_path_traversal_is_rejected(tmp_path, monkeypatch):
    """Relative paths containing ``..`` that escape cwd must be rejected."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="current working directory"):
        export_scene_html(_scene(), "../escaped.html")


def test_directory_library_mode_requires_external_data_mode(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="library_mode='directory' requires data_mode='external'"):
        export_scene_html(
            _scene(), "chart.html", data_mode="inline", library_mode=LibraryMode.DIRECTORY,
        )


def test_inline_payload_encodes_less_than_sign_to_prevent_script_breakout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    malicious_id = 'x</script><script>alert(1)</script>'
    result = export_scene_html(
        _scene(malicious_id), "chart.html", data_mode="inline", library_mode=LibraryMode.CDN,
    )
    html = result.html_path.read_text(encoding="utf-8")
    # The malicious payload must not appear as an executable script tag.
    assert "<script>alert(1)</script>" not in html
    assert "</script><script>alert(1)</script>" not in html
    match = re.search(r'id="starplot-manifest"[^>]*>([^<]+)</script>', html)
    assert match is not None
    assert base64.b64decode(match.group(1)) == result.manifest_bytes
