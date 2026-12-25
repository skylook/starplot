"""Transport-neutral HTML exports for compiled interactive Scenes.

The HTML shell is deliberately small: all three data modes feed the browser's
``SceneSource`` implementation the same canonical manifest and Arrow streams.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import urlparse

from starplot.interactive.arrow_transport import encode_layer_stream
from starplot.interactive.native_html import (
    NATIVE_HTML_MAX_MARKER_ROWS,  # noqa: F401  (re-exported bound)
)
from starplot.interactive.scene import ScenePackage
from starplot.interactive.scene_manifest import (
    CapabilitiesModel,
    DataSourceModel,
    build_scene_manifest,
    canonical_manifest_bytes,
    parse_scene_manifest,
)


class _StringEnum(str, Enum):
    """Python 3.10-compatible string enum with ``StrEnum`` string behavior."""

    __str__ = str.__str__


class DataMode(_StringEnum):
    INLINE = "inline"
    EXTERNAL = "external"
    REMOTE = "remote"


class LibraryMode(_StringEnum):
    CDN = "cdn"
    DIRECTORY = "directory"
    INLINE = "inline"


@dataclass(frozen=True)
class ExportResult:
    html_path: Path
    bundle_path: Path | None
    scene_hash: str
    manifest_bytes: bytes
    layer_bytes: Mapping[str, bytes]


@dataclass(frozen=True)
class _LibraryAssets:
    """Resolved Plotly/Arrow delivery with optional SRI hashes."""

    plotly: str  # URL when external, raw JS text when inline
    arrow: str
    plotly_integrity: str | None
    arrow_integrity: str | None
    cross_origin: bool
    directory: bool


_ASSETS = Path(__file__).with_name("assets")
_RUNTIME_SCRIPTS = (
    "starplot-scene-loader.js",
    "starplot-selection.js",
    "plotly-scene-adapter.js",
)
# Static small-layer pack V1 is mirrored by StaticSceneSource. Bound extra
# retained memory and leave large (especially catalog) layers independent.
_SMALL_LAYER_BYTES = 4096
_SMALL_PACK_BYTES = 4 * 1024 * 1024
_SMALL_PACK_MIN_LAYERS = 32
# Automatic packing is reserved for high request-count directory HTML.
_SMALL_PACK_AUTO_MIN_URIS = 512
_FONT_ASSETS = Path(__file__).parents[1] / "styles" / "fonts-library" / "inter"
_ARROW_CDN = "https://cdn.jsdelivr.net/npm/apache-arrow@21.1.0/Arrow.es2015.min.js"
_CUSTOM_PLOTLY_FILENAME = "plotly-starplot-3.3.1-starplot-color-v2.min.js"
_CUSTOM_PLOTLY_PATH = _ASSETS / "vendor" / _CUSTOM_PLOTLY_FILENAME

# These hashes are reviewed release metadata for the exact immutable CDN URLs
# below.  Keep each version/hash update in the same change as the dependency
# upgrade; deriving SRI from the download being protected would make a CDN
# compromise self-validating.
_PLOTLY_CDN_SRI = {
    "3.0.1": "sha384-8cEu0XVLh4s92OG4Ua4ZS75MN//b+0KqyCrhQqaXgHMVHnKC3DNVhwUyH5spa1J2",
    "3.3.1": "sha384-SsOMajmLeeY81sOzGCn88NjTdDwa+nz3Lb1ZNouSdXAz5TBsvD+Pwgf1Iqtxns6c",
}
_ARROW_CDN_SRI = (
    "sha384-ZLJeD2tDjUehiBbpE2rlA9XezXOj3fe6wSDijZ2/fB3S+vLWujzDGYI4GfPY5Bqz"
)

# Allowed unencoded URL characters, plus '%' for percent-encoding.  Anything
# outside this set must be percent-encoded before being passed to export.
_URL_ALLOWED_RE = re.compile(r"^[A-Za-z0-9.\-_:/?#\[\]@!$&'()*+,;=%~]*$")
_URL_PCT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")

# DNS-like host labels may start/end with an alphanumeric or underscore and may
# contain hyphens and underscores inside.  A trailing dot is valid DNS syntax.
_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9_]([A-Za-z0-9_\-]*[A-Za-z0-9_])?(\.[A-Za-z0-9_]([A-Za-z0-9_\-]*[A-Za-z0-9_])?)*\.?$"
)
_IPV6_HOST_RE = re.compile(r"^[A-Fa-f0-9:.]+$")


def _html_attr(value: str) -> str:
    """Escape a value for a double-quoted HTML attribute.

    Only ``&", <, >`` are escaped; single quotes are left alone because the
    surrounding attribute value is double-quoted.  This keeps CSP source
    expressions such as ``'self'`` readable while preventing attribute breakout.
    """
    return (
        value.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _validate_netloc(parsed) -> None:
    """Validate parsed host:port syntax and reject userinfo/injection characters."""
    if not parsed.netloc:
        raise ValueError("URL host is required")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL host contains unsafe characters")
    try:
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"URL host is invalid: {parsed.netloc!r}") from exc
    if hostname is None:
        raise ValueError(f"URL host is invalid: {parsed.netloc!r}")
    if parsed.netloc.startswith("["):
        if not _IPV6_HOST_RE.fullmatch(hostname):
            raise ValueError(f"URL host contains unsafe characters: {parsed.netloc!r}")
    else:
        if not _HOSTNAME_RE.fullmatch(hostname):
            raise ValueError(f"URL host contains unsafe characters: {parsed.netloc!r}")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"URL host port out of range: {port}")


def _sri_hash(data: bytes) -> str:
    """Return a sha384 Subresource Integrity hash for ``data``."""
    digest = base64.b64encode(hashlib.sha384(data).digest()).decode("ascii")
    return f"sha384-{digest}"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_existing_bundle(bundle: Path) -> None:
    """Only retire an existing, recognizable generated bundle, not user data."""
    if bundle.is_symlink() or not bundle.is_dir():
        raise ValueError(f"refusing to replace non-bundle path: {bundle}")
    from starplot.interactive.scene_validation import DEFAULT_LOADER_LIMITS

    files = {}
    for path in bundle.rglob("*"):
        name = path.relative_to(bundle).as_posix()
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode) and name in {"assets", "assets/fonts"}:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"refusing to replace non-bundle entry: {path}")
        files[name] = info.st_size
    limit = DEFAULT_LOADER_LIMITS.max_manifest_bytes
    if not 0 < files.get("manifest.json", 0) <= limit or "palettes.json" not in files:
        raise ValueError(f"refusing to replace unrecognized bundle: {bundle}")
    with (bundle / "manifest.json").open("rb") as source:
        manifest = parse_scene_manifest(source.read(limit + 1))

    known = {"manifest.json", "palettes.json"}
    known.update(f"assets/{name}" for name in (
        _CUSTOM_PLOTLY_FILENAME, "apache-arrow-21.1.0.min.js", *_RUNTIME_SCRIPTS,
    ))
    known.update(f"assets/fonts/{path.name}" for path in _FONT_ASSETS.glob("*.ttf"))
    known.update(f"assets/fonts/{name}" for name in (
        "LICENSE.txt", "GFSDidot-Regular.ttf", "GFSDidot-OFL.txt",
        "DejaVuSerif.ttf", "LICENSE_DEJAVU",
    ))
    missing = []
    for layer in manifest.layers:
        name = layer.data_source.uri
        if name != f"layer-{layer.content_hash.removeprefix('sha256:')}.arrow":
            raise ValueError(f"refusing to replace unrecognized layer path in {bundle}")
        if name in files:
            if files[name] != layer.byte_length:
                raise ValueError(f"refusing to replace inconsistent bundle: {bundle}")
            known.add(name)
        else:
            missing.append(layer)
    if missing:
        packs = [name for name in files if re.fullmatch(r"layers-[0-9a-f]{64}\.bin", name)]
        size = sum(layer.byte_length for layer in missing)
        if (len(packs) != 1 or len(missing) < _SMALL_PACK_MIN_LAYERS
                or any(not 0 < layer.byte_length <= _SMALL_LAYER_BYTES for layer in missing)
                or not 0 < size <= _SMALL_PACK_BYTES or files[packs[0]] != size):
            raise ValueError(f"refusing to replace incomplete bundle: {bundle}")
        pack = packs[0]
        # Packs are strictly bounded; avoid re-reading large catalog files.
        if hashlib.sha256((bundle / pack).read_bytes()).hexdigest() != pack[7:-4]:
            raise ValueError(f"refusing to replace inconsistent pack in {bundle}")
        known.add(pack)
    if files.keys() - known:
        raise ValueError(f"refusing to replace bundle with unrelated contents: {bundle}")


def _publish_external(output: Path, bundle: Path, temporary: Path, html: bytes) -> None:
    """Publish both paths with serialized writers and rollback on I/O failure.

    Readers can observe a brief transition between two filesystem renames; this
    is not a two-path atomic commit. A crash can leave a lock/rollback directory
    for manual recovery. Never claim or delete a prior publisher's lock/backup.
    """
    lock = bundle.with_name(f".{bundle.name}.publish.lock")
    lock.mkdir()  # exclusive; a competing writer fails without touching either path
    try:
        if bundle.exists() or bundle.is_symlink():
            _validate_existing_bundle(bundle)
        rollback = Path(tempfile.mkdtemp(prefix=f".{bundle.name}.rollback.", dir=bundle.parent))
        backup = rollback / "bundle"
        staged_page = rollback / "page.html"
        retain = False
        try:
            _atomic_write(staged_page, html)
            try:
                if bundle.exists():
                    os.replace(bundle, backup)
                os.replace(temporary, bundle)
                os.replace(staged_page, output)
            except BaseException:
                try:
                    # If interrupted immediately after a rename, inspect its
                    # actual outcome rather than a flag that may be stale.
                    # Once the staged page is gone, publishing is complete.
                    if staged_page.exists():
                        if not temporary.exists():
                            os.replace(bundle, temporary)
                        if backup.exists():
                            os.replace(backup, bundle)
                except BaseException as error:
                    retain = True
                    raise OSError(f"export rollback failed; recovery files retained in {rollback}") from error
                raise
        finally:
            if not retain:
                shutil.rmtree(rollback)
    finally:
        lock.rmdir()


def _safe_output_path(filename: str | Path) -> Path:
    path = Path(filename)
    if path.name in {"", ".", ".."} or path.suffix.lower() != ".html":
        raise ValueError("filename must name an .html file")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in ':#?%\\<>"|' for ch in path.name):
        raise ValueError("filename contains unsafe characters")
    resolved = path.resolve()
    # Absolute paths remain supported. Relative paths must stay inside cwd.
    if not path.is_absolute() and not resolved.is_relative_to(Path.cwd().resolve()):
        raise ValueError("filename must be inside the current working directory")
    if resolved.suffix.lower() != ".html":
        raise ValueError("resolved filename must name an .html file")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in ':#?%\\<>"|' for ch in resolved.name):
        raise ValueError("resolved filename contains unsafe characters")
    return resolved


def _data_url(value: str) -> str:
    try:
        parsed = urlparse(value)
    except ValueError as exc:
        raise ValueError("data_url contains unsafe characters") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("data_url must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("data_url must not contain userinfo")
    _validate_netloc(parsed)
    if "#" in value:
        raise ValueError("data_url must not contain a fragment")
    if not _URL_ALLOWED_RE.fullmatch(value):
        raise ValueError("data_url contains unsafe characters")
    if _URL_PCT_RE.search(value):
        raise ValueError("data_url contains malformed percent-encoding")
    return value


def _allowed_origins(
    values: tuple[str, ...], manifest_url: str | None
) -> tuple[str, ...]:
    """Normalize explicit HTTP(S) origins; the manifest origin is always allowed."""
    normalized = []
    if manifest_url is not None:
        try:
            parsed = urlparse(manifest_url)
        except ValueError as exc:
            raise ValueError("manifest_url contains unsafe characters") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("manifest_url must be an absolute http(s) URL")
        _validate_netloc(parsed)
        normalized.append(f"{parsed.scheme}://{parsed.netloc}")
    for origin in values:
        try:
            parsed = urlparse(origin)
        except ValueError as exc:
            raise ValueError("allowed_data_origins contains unsafe characters") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.path not in {"", "/"}
            or parsed.params
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "allowed_data_origins must contain only absolute HTTP(S) origins"
            )
        _validate_netloc(parsed)
        normalized.append(f"{parsed.scheme}://{parsed.netloc}")
    return tuple(dict.fromkeys(normalized))


def _escape_script_text(text: str) -> str:
    """Escape ``</`` (case-insensitive) so it cannot close the containing ``<script>``."""
    return re.sub(r"</", lambda m: "<\\/", text, flags=re.IGNORECASE)


def _json_script(value: object) -> str:
    """Embed JSON as inert text without permitting a closing-script escape.

    Also escape U+2028/2029 so the result is safe inside JavaScript string
    literals and template literals, not just inside ``<script type="...">`` tags.
    """
    text = _escape_script_text(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    )
    # Escape '<' so the JSON cannot contain a literal '</script>' sequence
    # regardless of how it is later unescaped by consumers.
    text = text.replace("<", "\\u003c")
    return text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _escape_inline_script(text: str) -> str:
    """Escape any ``</`` sequence (case-insensitive) inside inline ``<script>``."""
    return _escape_script_text(text)


def _scene_id(layer_bytes: Mapping[str, bytes]) -> str:
    """Stable transport identity, deliberately independent of the output path."""
    digest = hashlib.sha256()
    for layer_id in sorted(layer_bytes):
        digest.update(layer_id.encode("utf-8"))
        digest.update(layer_bytes[layer_id])
    return f"scene-{digest.hexdigest()[:16]}"


def _libraries(mode: LibraryMode, bundle: Path | None) -> _LibraryAssets:
    if mode is LibraryMode.CDN:
        try:
            from plotly.offline import get_plotlyjs_version
        except ImportError as error:  # pragma: no cover - optional extra boundary
            raise RuntimeError("plotly is required for CDN HTML export") from error
        plotly_version = get_plotlyjs_version()
        try:
            plotly_integrity = _PLOTLY_CDN_SRI[plotly_version]
        except KeyError as error:
            raise RuntimeError(
                f"CDN integrity is not pinned for Plotly.js {plotly_version}; "
                "use library_mode='directory' or 'inline', or add reviewed release metadata"
            ) from error
        plotly_url = f"https://cdn.jsdelivr.net/npm/plotly.js-dist-min@{plotly_version}/plotly.min.js"
        return _LibraryAssets(
            plotly=plotly_url,
            arrow=_ARROW_CDN,
            plotly_integrity=plotly_integrity,
            arrow_integrity=_ARROW_CDN_SRI,
            cross_origin=True,
            directory=False,
        )
    plotly_content = _CUSTOM_PLOTLY_PATH.read_bytes()
    arrow_content = (_ASSETS / "vendor" / "apache-arrow.min.js").read_bytes()
    if mode is LibraryMode.INLINE:
        return _LibraryAssets(
            plotly=plotly_content.decode("utf-8"),
            arrow=arrow_content.decode("utf-8"),
            plotly_integrity=None,
            arrow_integrity=None,
            cross_origin=False,
            directory=False,
        )
    assert bundle is not None
    assets = bundle / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    _atomic_write(assets / _CUSTOM_PLOTLY_FILENAME, plotly_content)
    _atomic_write(assets / "apache-arrow-21.1.0.min.js", arrow_content)
    for name in _RUNTIME_SCRIPTS:
        shutil.copyfile(_ASSETS / name, assets / name)
    return _LibraryAssets(
        plotly=f"assets/{_CUSTOM_PLOTLY_FILENAME}",
        arrow="assets/apache-arrow-21.1.0.min.js",
        plotly_integrity=_sri_hash(plotly_content),
        arrow_integrity=_sri_hash(arrow_content),
        cross_origin=False,
        directory=True,
    )


def _script_src(
    src: str, *, integrity: str | None, cross_origin: bool, nonce: str, defer: bool = False
) -> str:
    attrs = f'src="{_html_attr(src)}" nonce="{_html_attr(nonce)}"'
    if integrity:
        attrs += f' integrity="{_html_attr(integrity)}"'
    if cross_origin:
        attrs += ' crossorigin="anonymous"'
    if defer:
        attrs += " defer"
    return f"<script {attrs}></script>"


def _script_inline(
    content: str,
    *,
    nonce: str,
    script_type: str | None = None,
    element_id: str | None = None,
) -> str:
    # Order: nonce first, then optional id/type, so tests and browsers can still
    # locate ``id="..." type="..."`` patterns for inline payloads.
    attrs = f'nonce="{_html_attr(nonce)}"'
    if element_id:
        attrs += f' id="{_html_attr(element_id)}"'
    if script_type:
        attrs += f' type="{_html_attr(script_type)}"'
    return f"<script {attrs}>{_escape_inline_script(content)}</script>"


def _csp_header(
    nonce: str,
    *,
    libraries: LibraryMode,
    mode: DataMode,
    base_url: str | None,
    allowed_data_origins: tuple[str, ...],
) -> str:
    """Build a Content-Security-Policy for the exported page."""
    script_src = ["'self'", f"'nonce-{nonce}'", "'unsafe-eval'"]
    if libraries is LibraryMode.CDN:
        script_src.extend(["https://cdn.jsdelivr.net"])

    connect_src = ["'self'"]
    if mode is DataMode.REMOTE and base_url is not None:
        parsed = urlparse(base_url)
        if parsed.scheme and parsed.netloc:
            connect_src.append(f"{parsed.scheme}://{parsed.netloc}")
        connect_src.extend(allowed_data_origins)
    elif mode is DataMode.INLINE:
        connect_src = ["'none'"]

    # Plotly.js 6.x still injects inline styles and style attributes at runtime
    # (e.g. for the modebar and hover interactions).  It does not yet ship with a
    # static CSS file or a nonce-aware configuration, so the exported page must
    # allow inline styles.  The trusted library and layer scripts still use nonces.
    style_src = ["'self'", "'unsafe-inline'"]
    policy = (
        f"default-src 'self'; "
        f"script-src {' '.join(script_src)}; "
        f"connect-src {' '.join(connect_src)}; "
        f"style-src {' '.join(style_src)}; "
        f"img-src 'self' data: blob:; "
        f"font-src 'self' data:; "
        f"base-uri 'self'; "
        f"form-action 'none'"
    )
    return f'<meta http-equiv="Content-Security-Policy" content="{_html_attr(policy)}">'


def _font_assets(
    scene: ScenePackage, bundle: Path | None, prefix: str
) -> tuple[str, str]:
    """Deliver bundled faces and the explicitly requested local regular serif."""
    weights = {
        "ultralight": 200,
        "extra light": 200,
        "light": 300,
        "normal": 400,
        "regular": 400,
        "medium": 500,
        "semibold": 600,
        "bold": 700,
        "heavy": 800,
        "extra bold": 800,
        "black": 900,
    }
    names = {
        200: "ExtraLight",
        300: "Light",
        400: "Regular",
        600: "SemiBold",
        700: "Bold",
        800: "ExtraBold",
    }
    faces = {("Inter", 400, "normal")}

    def request_exact_serif(family, weight, style):
        if str(family).split(",")[0].strip().strip("\"'") != "DejaVu Serif":
            return
        numeric = weights.get(str(weight).lower())
        if numeric is None:
            try:
                numeric = int(str(weight))
            except (ValueError, TypeError):
                numeric = None
        if numeric != 400 or str(style).lower() != "normal":
            raise ValueError(
                f"DejaVu Serif requested variant weight={weight!r}, style={style!r} "
                "is unsupported; only regular 400 normal is delivered"
            )
        faces.add(("DejaVu Serif", 400, "normal"))

    def request_face(family, weight=400, style="normal"):
        family = str(family or "Inter").split(",")[0].strip()
        request_exact_serif(family, weight, style)
        if family == "GFS Didot":
            faces.add((family, 400, "normal"))
        elif family == "Inter":
            numeric = weights.get(str(weight).lower())
            if numeric is None:
                try:
                    numeric = int(weight)
                except (ValueError, TypeError):
                    numeric = 400
            # Match CSS's nearest available face where Inter has no 500/900.
            style = "italic" if style in {"italic", "oblique"} else "normal"
            available = (
                names
                if style == "normal"
                else {key: val for key, val in names.items() if key != 800}
            )
            numeric = min(available, key=lambda item: (abs(item - numeric), item))
            faces.add((family, numeric, style))

    def visit(value):
        if isinstance(value, Mapping):
            if "font-family" in value or "font_family" in value:
                request_exact_serif(
                    value.get("font-family", value.get("font_family")),
                    value.get("font-weight", value.get("font_weight", 400)),
                    value.get("font-style", value.get("font_style", "normal")),
                )
            font_prefixes = {
                key[: -len("font_name")] for key in value if key.endswith("font_name")
            }
            if "font_weight" in value or "font_style" in value:
                font_prefixes.add("")
            for font_prefix in font_prefixes:
                request_face(
                    value.get(font_prefix + "font_name"),
                    value.get(font_prefix + "font_weight", 400),
                    value.get(font_prefix + "font_style", "normal"),
                )
            for child in value.values():
                visit(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                visit(child)

    visit(scene.style_info)
    visit(scene.viewport)
    for layer in scene.layers:
        visit(layer.style)
        # The walker already resolves inheritance and source-text overrides.
        # Only actual text consumes native font attrs, not styled empty groups
        # or nontext primitives that happen to inherit a font declaration.
        if layer.kind == "text" and "native_attrs" in layer.style:
            attrs = layer.style["native_attrs"]
            request_face(
                attrs.get("font-family"),
                attrs.get("font-weight", 400),
                attrs.get("font-style", "normal"),
            )
    css, loads = [], []
    licenses = {"LICENSE.txt": (_FONT_ASSETS / "LICENSE.txt").read_text()}
    for family, weight, style in sorted(faces):
        stem = names[weight]
        if style == "italic":
            stem = "Italic" if stem == "Regular" else stem + "Italic"
        filename = f"Inter-{stem}.ttf"
        source = _FONT_ASSETS / filename
        if family == "GFS Didot":
            filename = "GFSDidot-Regular.ttf"
            source = _FONT_ASSETS.parent / "gfs-didot" / filename
            licenses["GFSDidot-OFL.txt"] = (source.parent / "OFL.txt").read_text()
        elif family == "DejaVu Serif":
            # Deliberately bypass find_font: its fallback policy is unsuitable
            # for an explicit exact face request. No registry scan on Inter exports.
            from starplot.svg.fonts import build_font_index, get_font_info

            source = build_font_index().get(("dejavu serif", 400, False))
            if source is None:
                raise ValueError("DejaVu Serif regular 400 normal is not installed")
            if get_font_info(source) != ("dejavu serif", 400, False):
                raise ValueError("DejaVu Serif registry face is not regular 400 normal")
            filename = "DejaVuSerif.ttf"
            license_path = source.parent / "LICENSE_DEJAVU"
            license_text = license_path.read_bytes().decode("utf-8")
            if not license_text.strip():
                raise ValueError("DejaVu Serif requires nonempty LICENSE_DEJAVU")
            licenses["LICENSE_DEJAVU"] = license_text
        data = source.read_bytes()
        if bundle is None:
            url = "data:font/ttf;base64," + base64.b64encode(data).decode("ascii")
        else:
            _atomic_write(bundle / "assets" / "fonts" / filename, data)
            url = prefix + "assets/fonts/" + filename
        css_family = "Inter" if family == "Inter" else f"'{family}'"
        css.append(
            f"@font-face{{font-family:{css_family};src:url('{url}') format('truetype');"
            f"font-weight:{weight};font-style:{style};font-display:block}}"
        )
        if family == "DejaVu Serif":
            # Native SVG paints unhinted glyph outlines. Chromium's default
            # hinting of this exact local face increases text coverage at
            # small sizes despite matching font bytes, weight and opacity.
            # Preserve outline geometry without altering other bundled faces
            # or Plotly's ordinary (non-native) text.
            css.append(
                '.starplot-native-leaf text[font-family="DejaVu Serif"],'
                '.starplot-native-leaf text[font-family^="DejaVu Serif,"],'
                '.starplot-native-leaf text[font-family^="\'DejaVu Serif\'"],'
                '.starplot-native-leaf text[font-family^=\'"DejaVu Serif"\']'
                '{text-rendering:geometricPrecision}'
            )
        loads.append(f"{style} {weight} 12px {css_family}")
    # The full OFL travels with both standalone pages and copied font assets.
    for filename, license_text in licenses.items():
        if bundle is not None:
            _atomic_write(bundle / "assets" / "fonts" / filename, license_text.encode())
        if filename == "LICENSE_DEJAVU":
            # Local license text is untrusted HTML raw text, even in a CSS
            # comment. Escape '<' only in the embedded copy, not the asset.
            license_text = license_text.replace("<", "&lt;")
        css.append("/* " + license_text.replace("*/", "* /") + " */")
    return "".join(css), _json_script(loads)


def _html_shell(
    *,
    mode: DataMode,
    libraries: LibraryMode,
    manifest: dict | None,
    manifest_json: str | None,
    layers: Mapping[str, bytes],
    base_url: str | None,
    allowed_data_origins: tuple[str, ...],
    bundle: Path | None,
    asset_prefix: str = "",
    scene: ScenePackage,
    small_layer_pack: str | None = None,
) -> str:
    nonce = secrets.token_urlsafe(16)
    csp = _csp_header(
        nonce,
        libraries=libraries,
        mode=mode,
        base_url=base_url,
        allowed_data_origins=allowed_data_origins,
    )

    lib_assets = _libraries(libraries, bundle)
    font_css, font_loads = _font_assets(scene, bundle, asset_prefix)

    def external_src(path: str, integrity: str | None) -> str:
        return _script_src(
            asset_prefix + path,
            integrity=integrity,
            cross_origin=lib_assets.cross_origin,
            nonce=nonce,
            defer=lib_assets.directory,
        )

    if libraries is LibraryMode.INLINE:
        library_tags = _script_inline(lib_assets.plotly, nonce=nonce) + _script_inline(
            lib_assets.arrow, nonce=nonce
        )
    else:
        library_tags = external_src(
            lib_assets.plotly, lib_assets.plotly_integrity
        ) + external_src(lib_assets.arrow, lib_assets.arrow_integrity)

    if lib_assets.directory and bundle is not None:
        runtime_tags = "".join(
            external_src(
                f"assets/{name}", _sri_hash((bundle / "assets" / name).read_bytes())
            )
            for name in _RUNTIME_SCRIPTS
        )
    else:
        runtime_tags = "".join(
            _script_inline((_ASSETS / name).read_text(encoding="utf-8"), nonce=nonce)
            for name in _RUNTIME_SCRIPTS
        )

    payload_tags = ""
    if mode is DataMode.INLINE:
        manifest_payload = base64.b64encode(manifest_json.encode("utf-8")).decode(
            "ascii"
        )
        payload_tags = _script_inline(
            manifest_payload,
            nonce=nonce,
            script_type="application/vnd.starplot.manifest+base64",
            element_id="starplot-manifest",
        )
        payload_tags += "".join(
            _script_inline(
                base64.b64encode(data).decode("ascii"),
                nonce=nonce,
                script_type="application/vnd.apache.arrow.stream",
                element_id=f"starplot-layer-{index}",
            )
            for index, layer in enumerate(manifest["layers"])
            for data in (layers[layer["id"]],)
        )
        bootstrap = """const manifestBytes=Uint8Array.from(atob(document.getElementById('starplot-manifest').textContent),value=>value.charCodeAt(0));
const manifestJson=new TextDecoder('utf-8',{fatal:true}).decode(manifestBytes);
const manifest=JSON.parse(manifestJson); const layers={};
for(const [index,layer] of manifest.layers.entries()){layers[layer.id]=document.getElementById(`starplot-layer-${index}`).textContent;}
const source=new StarplotScene.InlineSceneSource({manifest,manifestJson,layers});"""
    else:
        assert base_url is not None
        source_type = (
            "RemoteSceneSource" if mode is DataMode.REMOTE else "StaticSceneSource"
        )
        manifest_option = (
            f",manifestUrl:{_json_script(base_url)}" if mode is DataMode.REMOTE else ""
        )
        pack_option = (
            f",smallLayerPackV1:{_json_script(small_layer_pack)}"
            if small_layer_pack is not None
            else ""
        )
        bootstrap = (
            f"const source=new StarplotScene.{source_type}({{baseUrl:{_json_script(base_url)}"
            f"{manifest_option}{pack_option},allowedDataOrigins:{_json_script(allowed_data_origins)}}});"
        )

    font_tasks = (
        f"{font_loads}.map("
        "async font=>{if(!document.fonts)throw new Error('Starplot font loading unavailable');"
        "try{const faces=await document.fonts.load(font);if(!faces.length)throw new Error('no face');}"
        "catch(error){throw new Error('Starplot font failed to load: '+font+' ('+error.message+')');}})"
    )
    render = "StarplotScene.renderScene(document.getElementById('starplot-chart'),source)"
    if lib_assets.directory:
        # Directory assets are all external classic scripts. Defer their
        # execution in document order instead of serially blocking HTML
        # parsing and resource discovery. Expose one completion promise
        # immediately, but construct the source only after those scripts run.
        # The normal validated static manifest loader is safe to overlap
        # with fonts; no layer is rendered until both tasks succeed.
        main_script = (
            "window.__starplotRenderPromise=new Promise(resolve=>"
            "document.addEventListener('DOMContentLoaded',resolve,{once:true})).then(()=>{"
            "if(typeof globalThis.Plotly?.react!=='function'||typeof globalThis.Arrow?.tableFromIPC!=='function'||"
            "typeof globalThis.StarplotScene?.StaticSceneSource!=='function'||"
            "typeof globalThis.StarplotScene?.installNativeSelection!=='function'||"
            "typeof globalThis.StarplotScene?.renderScene!=='function')"
            "throw new Error('Starplot directory runtime failed to load');"
            f"{bootstrap} return Promise.all([source.loadManifest(),...{font_tasks}])"
            f".then(()=>{render});}})"
        )
    else:
        main_script = (
            f"{bootstrap} window.__starplotRenderPromise=Promise.all({font_tasks}).then(()=>{render})"
        )
    main_script += (
        ".then(()=>{"
        "document.body.dataset.starplotRendered='true';"
        "document.body.dataset.starplotRenderMs="
        "(globalThis.performance?performance.now():Date.now()).toFixed(3);}).catch(error=>{"
        "console.error(error);document.body.dataset.starplotError=error.message;throw error;});"
    )
    main_script_tag = _script_inline(main_script, nonce=nonce)

    return f"""<!doctype html><html><head><meta charset=\"utf-8\">{csp}<title>Starplot chart</title>
<style nonce=\"{_html_attr(nonce)}\">{font_css}html,body,#starplot-chart{{width:100%;height:100%;margin:0;overflow:hidden}}.js-plotly-plot .main-svg{{position:absolute;top:0;left:0;pointer-events:none}}</style></head>
<body><div id=\"starplot-chart\"></div>{payload_tags}{library_tags}{runtime_tags}
{main_script_tag}
</body></html>"""


def _small_pack_entries(manifest, layer_bytes, *, automatic: bool):
    eligible = [
        layer for layer in manifest.layers
        if 0 < layer.byte_length <= _SMALL_LAYER_BYTES
    ]
    if (
        len(eligible) < _SMALL_PACK_MIN_LAYERS
        or (
            automatic
            and len({layer.data_source.uri for layer in eligible}) < _SMALL_PACK_AUTO_MIN_URIS
        )
        or sum(len(layer_bytes[layer.id]) for layer in eligible) > _SMALL_PACK_BYTES
    ):
        return []
    # Keep every original stream in canonical manifest order, not URI order.
    return [(layer.id, layer_bytes[layer.id]) for layer in eligible]


def export_scene_html(
    scene: ScenePackage,
    filename: str | Path,
    data_mode: DataMode | str = DataMode.EXTERNAL,
    library_mode: LibraryMode | str | None = None,
    data_url: str | None = None,
    allowed_data_origins: tuple[str, ...] = (),
    *,
    pack_small_layers: bool | None = None,
) -> ExportResult:
    """Export one compiled Scene without changing its Arrow representation.

    ``filename`` may be absolute or relative.  Relative paths are resolved
    against the current working directory and must stay inside it; directory
    traversal via ``..`` is rejected.

    ``library_mode='cdn'`` writes version-pinned remote script URLs and needs
    network access when the page is opened.  ``'directory'`` copies libraries
    beside an external Scene bundle, while ``'inline'`` embeds them in the HTML;
    those two modes are offline-capable.  Delivery modes are explicit and do
    not silently fall back to one another.

    ``library_mode='directory'`` requires ``data_mode='external'``. Remote
    exports require an absolute HTTP(S) ``data_url``; extra layer origins must
    be listed in ``allowed_data_origins``.

    With ``pack_small_layers=True``, external HTML fetches up to 4 MiB of
    small streams in one sidecar. The default ``None`` enables this only for
    external/directory HTML with at least 512 distinct eligible layer URIs.
    The manifest and stream bytes are unchanged, but packed layer URIs have
    no loose files; use ``False`` if publishing the manifest and its layers
    for a separate consumer.

    Returns an :class:`ExportResult` containing the output paths, canonical
    transport bytes, and Scene hash. Raises :class:`ValueError` for invalid
    mode, path, or URL combinations, and :class:`TypeError` when ``scene`` is
    not a :class:`ScenePackage`.
    """
    if not isinstance(scene, ScenePackage):
        raise TypeError("scene must be a ScenePackage")
    from starplot.interactive.native_display import require_legacy_scene

    memory_pool = None
    if scene.native_display is not None:
        import pyarrow as pa

        from starplot.interactive.native_html import preflight_native_html

        preflight_native_html(scene)
        # Preflight validates dense overlap graphs through NumPy's system
        # allocator; sharing that allocator avoids stacking a second mimalloc
        # arena on top of the freed preflight buffers during Arrow encoding.
        # Scope this choice to the conversion; never mutate the application's
        # process-global default pool (including on validation failures).
        memory_pool = pa.system_memory_pool()
    else:
        require_legacy_scene(scene)
    output = _safe_output_path(filename)
    mode = DataMode(data_mode)
    libraries = (
        LibraryMode(library_mode)
        if library_mode is not None
        else (LibraryMode.INLINE if mode is DataMode.INLINE else LibraryMode.CDN)
    )
    if libraries is LibraryMode.DIRECTORY and mode is not DataMode.EXTERNAL:
        raise ValueError("library_mode='directory' requires data_mode='external'")
    if pack_small_layers and mode is not DataMode.EXTERNAL:
        raise ValueError("pack_small_layers requires data_mode='external'")
    if mode is DataMode.REMOTE and not data_url:
        raise ValueError("data_url is required for remote export")
    remote_url = _data_url(data_url) if mode is DataMode.REMOTE else None
    origins = _allowed_origins(tuple(allowed_data_origins), remote_url)
    layer_bytes = {
        layer.id: encode_layer_stream(layer, memory_pool=memory_pool)
        for layer in scene.layers
    }
    bundle = output.with_suffix(".scene") if mode is DataMode.EXTERNAL else None
    # Data locations are transport-relative, never a delivery-mode input to the
    # canonical Scene.  A remote manifest resolves these same filenames against
    # its own URL; inline simply supplies their exact bytes from inert scripts.
    sources = {
        layer.id: DataSourceModel(
            format="arrow-ipc-stream",
            uri=f"layer-{hashlib.sha256(layer_bytes[layer.id]).hexdigest()}.arrow",
        )
        for layer in scene.layers
    }
    manifest = build_scene_manifest(
        scene_id=_scene_id(layer_bytes),
        layers=scene.layers,
        layer_bytes=layer_bytes,
        viewport=scene.viewport,
        coordinate_spaces={"data": {"authority": "projected-x-y"}},
        clips=tuple(
            {"id": key, "kind": value.kind, "points": value.points}
            for key, value in scene.clips.items()
        ),
        capabilities=CapabilitiesModel(**scene.capabilities.__dict__),
        data_sources=sources,
        native_display=scene.native_display,
    )
    manifest_bytes = canonical_manifest_bytes(manifest)
    # Exercise the same bounded decoder that framework/API consumers use before
    # writing an export.  This is deliberately validation, not reserialization.
    parse_scene_manifest(manifest_bytes)
    manifest_value = json.loads(manifest_bytes)
    packed_ids = set()
    pack_name = None
    pack_bytes = b""
    automatic_pack = (
        pack_small_layers is None
        and mode is DataMode.EXTERNAL
        and libraries is LibraryMode.DIRECTORY
    )
    if pack_small_layers or automatic_pack:
        entries = _small_pack_entries(manifest, layer_bytes, automatic=automatic_pack)
        if entries:
            packed_ids = {layer_id for layer_id, _ in entries}
            pack_bytes = b"".join(data for _, data in entries)
            pack_name = f"layers-{hashlib.sha256(pack_bytes).hexdigest()}.bin"
    if mode is DataMode.EXTERNAL:
        bundle.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{bundle.name}.", dir=bundle.parent))
        try:
            _atomic_write(temporary / "manifest.json", manifest_bytes)
            _atomic_write(
                temporary / "palettes.json",
                json.dumps(manifest_value["palettes"], ensure_ascii=False).encode(
                    "utf-8"
                ),
            )
            if pack_name is not None:
                _atomic_write(temporary / pack_name, pack_bytes)
            for layer in manifest.layers:
                if layer.id not in packed_ids:
                    _atomic_write(
                        temporary / layer.data_source.uri, layer_bytes[layer.id]
                    )
            html = _html_shell(
                mode=mode,
                libraries=libraries,
                manifest=None,
                manifest_json=None,
                layers={},
                base_url=f"{bundle.name}/",
                allowed_data_origins=origins,
                bundle=temporary if libraries is LibraryMode.DIRECTORY else None,
                asset_prefix=f"{bundle.name}/"
                if libraries is LibraryMode.DIRECTORY
                else "",
                scene=scene,
                small_layer_pack=pack_name,
            )
            _publish_external(output, bundle, temporary, html.encode("utf-8"))
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    else:
        html = _html_shell(
            mode=mode,
            libraries=libraries,
            manifest=manifest_value,
            manifest_json=manifest_bytes.decode("utf-8"),
            layers=layer_bytes,
            base_url=remote_url,
            allowed_data_origins=origins,
            bundle=None,
            scene=scene,
        )
        _atomic_write(output, html.encode("utf-8"))
    return ExportResult(
        output, bundle, manifest.content_hash, manifest_bytes, layer_bytes
    )
