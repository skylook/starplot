import argparse
import os
import re
import stat
import sys
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import unquote, urlsplit

from starplot.data import db
from starplot.data.catalogs import download_all_catalogs
from starplot.settings import settings
from starplot.svg.fonts import download_fonts

COMMANDS = ["setup", "serve"]


def setup(options):
    print(f"Data path = {settings.data_path}")

    print("Installing DuckDB spatial extension...")
    db.connect()  # installs spatial extension as side-effect

    print("Downloading fonts...")
    download_fonts()

    print(f"Downloading data catalogs to: {settings.data_path}")
    download_all_catalogs()


class _BundleHandler(SimpleHTTPRequestHandler):
    """Static handler confined to one resolved bundle root."""

    extensions_map: ClassVar[dict] = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".arrow": "application/vnd.apache.arrow.stream",
    }

    def __init__(
        self, *args, directory: str, allowed_page=None, allowed_bundle=None, **kwargs
    ):
        self._root = Path(directory).resolve()
        self._allowed_page = allowed_page
        self._allowed_bundle = allowed_bundle
        super().__init__(*args, directory=str(self._root), **kwargs)

    def translate_path(self, path):
        self._denied = False
        try:
            candidate = Path(super().translate_path(path)).resolve()
        except (OSError, ValueError):
            # NUL bytes and other unrepresentable paths must not crash the
            # handler thread — map them to the same guaranteed-missing name.
            self._denied = True
            return str(self._root / ".starplot-forbidden")
        if candidate != self._root and self._root not in candidate.parents:
            self._denied = True
            return str(self._root / ".starplot-forbidden")
        page = getattr(self, "_allowed_page", None)
        bundle = getattr(self, "_allowed_bundle", None)
        if bundle is not None and not (
            candidate == page or (bundle in candidate.parents and candidate.is_file())
        ):
            self._denied = True
            return str(self._root / ".starplot-forbidden")
        return str(candidate)

    def send_head(self):
        if self._allowed_bundle is not None:
            return self._send_bundle_file()
        # Plain directory mode remains an explicit whole-directory server.
        self.translate_path(self.path)
        if self._denied:
            self.send_error(404, "File not found")
            return None
        return super().send_head()

    def _send_bundle_file(self):
        """Open only the selected page/bundle, without following symlinks.

        Walk from the root directory descriptor so changing a path between
        validation and open cannot redirect a request to a sibling file.
        """
        try:
            path = unquote(urlsplit(self.path).path, errors="strict")
            parts = path.split("/")[1:]
            if not parts or any(
                not part or part in (".", "..") or "\\" in part or "\x00" in part
                for part in parts
            ):
                raise ValueError("invalid bundle path")
            if not (
                parts == [self._allowed_page.name]
                or (parts[0] == self._allowed_bundle.name and len(parts) > 1)
            ):
                raise ValueError("file is outside the selected bundle")
            flags = os.O_RDONLY | os.O_NOFOLLOW
            directory_fd = os.open(self._root, flags | os.O_DIRECTORY)
            try:
                for part in parts[:-1]:
                    child_fd = os.open(
                        part, flags | os.O_DIRECTORY, dir_fd=directory_fd
                    )
                    os.close(directory_fd)
                    directory_fd = child_fd
                # Opening a FIFO for reading can block before fstat can
                # reject it. Regular files are unaffected by nonblocking mode.
                file_fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory_fd)
            finally:
                os.close(directory_fd)
            try:
                info = os.fstat(file_fd)
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("bundle path is not a regular file")
                response = os.fdopen(file_fd, "rb")
            except (OSError, ValueError):
                os.close(file_fd)
                raise
        except (OSError, UnicodeError, ValueError):
            self.send_error(404, "File not found")
            return None
        try:
            self.send_response(200)
            self.send_header("Content-type", self.guess_type(parts[-1]))
            self.send_header("Content-Length", str(info.st_size))
            self.send_header("Last-Modified", self.date_time_string(info.st_mtime))
            self.end_headers()
        except OSError:
            response.close()
            raise
        return response

    def end_headers(self):
        # Use the request URL, not translate_path: self.path can be unset on
        # malformed request lines and a NUL byte makes resolve() raise.
        filename = Path(urlsplit(getattr(self, "path", "") or "/").path).name
        if filename == "manifest.json":
            self.send_header("Cache-Control", "no-cache")
        elif (
            filename.endswith(".arrow") and filename.startswith("layer-")
        ) or re.fullmatch(r"layers-[0-9a-f]{64}[.]bin", filename):
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        super().end_headers()

    def log_message(self, _format, *_args):
        """Keep library/server tests quiet; the URL is printed by ``serve``."""


def create_server(
    directory: str | Path,
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    allowed_page: Path | None = None,
    allowed_bundle: Path | None = None,
):
    """Create, but do not start, a root-confined bundle HTTP server."""
    root = Path(directory).resolve()
    if not root.is_dir():
        raise ValueError(f"serve directory is not a directory: {root}")
    if (allowed_page is None) != (allowed_bundle is None):
        raise ValueError("bundle mode requires both a page and a scene directory")
    if allowed_page is not None:
        if (
            not hasattr(os, "O_NOFOLLOW")
            or not hasattr(os, "O_DIRECTORY")
            or not hasattr(os, "O_NONBLOCK")
            or os.open not in os.supports_dir_fd
        ):
            raise NotImplementedError(
                "restricted scene serving requires POSIX no-follow directory opens"
            )
        allowed_page = Path(allowed_page)
        allowed_bundle = Path(allowed_bundle)
        if allowed_page.is_symlink() or allowed_bundle.is_symlink():
            raise ValueError(
                "bundle page and scene directory must be regular, non-symlink entries"
            )
        if (
            allowed_page.parent != root
            or not allowed_page.is_file()
            or allowed_bundle.parent != root
            or not allowed_bundle.is_dir()
        ):
            raise ValueError("bundle page and scene directory must be direct children")
    return ThreadingHTTPServer(
        (host, port),
        partial(
            _BundleHandler,
            directory=str(root),
            allowed_page=allowed_page,
            allowed_bundle=allowed_bundle,
        ),
    )


def _bundle_page(bundle_root: Path) -> Path | None:
    """HTML page that consumes ``bundle_root``, as a sibling file.

    ``export_html("chart.html")`` writes ``chart.html`` plus a ``chart.scene/``
    bundle, so the page name mirrors the bundle stem.
    """
    # Use the actual directory entry even on case-insensitive filesystems:
    # the HTTP allowlist compares path components case-sensitively.
    matches = [
        page for page in bundle_root.parent.iterdir()
        if page.stem == bundle_root.stem and page.suffix.lower() == ".html"
    ]
    if len(matches) != 1 or matches[0].is_symlink() or not matches[0].is_file():
        return None
    return matches[0]


def serve(
    directory: str | Path,
    host: str = "127.0.0.1",
    port: int = 8000,
    open_browser: bool = True,
) -> None:
    """Serve an exported bundle until interrupted by the user.

    ``directory`` may be the export directory (containing the page and its
    ``*.scene/`` bundle) or a ``*.scene`` bundle itself — the page is a
    sibling of the bundle, so a bundle argument serves its parent.
    """
    requested = Path(directory)
    bundle_requested = requested.name.endswith(".scene")
    root = requested.resolve()
    page = None
    if bundle_requested:
        if (
            requested.is_symlink()
            or not root.name.endswith(".scene")
            or not root.is_dir()
        ):
            raise ValueError(f"invalid scene bundle alias: {requested}")
        page = _bundle_page(root)
        if page is None:
            raise ValueError(f"no matching HTML page for scene bundle: {root}")
        bundle = root
        root = root.parent
    if not any(root.glob("*.html")) and not any(root.glob("*.scene")):
        print(
            f"Note: {root} has no .html page or *.scene bundle — "
            "serving a plain directory listing",
            file=sys.stderr,
        )
    if page is None:
        server = create_server(root, host, port)
    else:
        server = create_server(
            root,
            host,
            port,
            allowed_page=page,
            allowed_bundle=bundle,
        )
    address, actual_port = server.server_address[:2]
    url = f"http://{address}:{actual_port}/"
    if page is not None:
        url += page.name
    print(f"Serving {root} at {url}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"Warning: {host} accepts connections beyond this machine — "
            "the bundle is reachable network-wide",
            file=sys.stderr,
        )
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main():
    if len(sys.argv) < 2:
        print(f"usage: starplot <{'|'.join(COMMANDS)}> [options]", file=sys.stderr)
        raise SystemExit(2)

    command = sys.argv[1].lower()

    if command not in COMMANDS:
        print(f"Unrecognized command: {command}", file=sys.stderr)
        raise SystemExit(2)

    if command == "setup":
        setup(sys.argv[2:])
    elif command == "serve":
        parser = argparse.ArgumentParser(prog="starplot serve")
        parser.add_argument("directory")
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=8000)
        parser.add_argument("--no-open", action="store_true")
        args = parser.parse_args(sys.argv[2:])
        serve(args.directory, args.host, args.port, not args.no_open)
