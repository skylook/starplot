import http.server
import os
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from starplot import cli
from starplot.data.catalogs import (
    BIG_SKY,
    BIG_SKY_MAG9,
    BIG_SKY_MAG11,
    CONSTELLATION_BORDERS,
    CONSTELLATIONS_IAU,
    MILKY_WAY,
    OPEN_NGC,
)
from starplot.svg.fonts import RECOMMENDED_FONTS

FONT_URLS = [props["url"] for props in RECOMMENDED_FONTS.values()]

# maps each zip font's URL to the members it extracts, so the fake download
# below can produce a real, validly-structured zip -- needed so the real
# (unmocked) extraction step in download_fonts() has something valid to
# extract, since download() itself is mocked here (it already has its own
# test coverage in tests/data/test_utils.py)
ZIP_FONT_MEMBERS = {
    props["url"]: props["extract_files"]
    for props in RECOMMENDED_FONTS.values()
    if props["extract_files"]
}


def _fake_download(url, download_path, description="", silent=False):
    download_path = Path(download_path)
    download_path.parent.mkdir(parents=True, exist_ok=True)
    extract_files = ZIP_FONT_MEMBERS.get(url)
    if extract_files:
        with zipfile.ZipFile(download_path, "w") as zf:
            for member in extract_files:
                zf.writestr(member, b"")
    else:
        download_path.touch()


@pytest.fixture
def mock_downloads():
    with (
        patch("starplot.svg.fonts.download", side_effect=_fake_download) as fonts_dl,
        patch(
            "starplot.data.catalogs.download", side_effect=_fake_download
        ) as catalogs_dl,
    ):
        yield fonts_dl, catalogs_dl


def _urls_called(mock_download) -> list:
    return [call.kwargs["url"] for call in mock_download.call_args_list]


class TestCLI:
    def test_unrecognized_command_prints_message(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.argv", ["starplot", "frobnicate"])

        with pytest.raises(SystemExit) as excinfo:
            cli.main()

        assert excinfo.value.code == 2
        assert "Unrecognized command: frobnicate" in capsys.readouterr().err

    def test_bare_invocation_prints_usage(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.argv", ["starplot"])

        with pytest.raises(SystemExit) as excinfo:
            cli.main()

        assert excinfo.value.code == 2
        assert "usage: starplot" in capsys.readouterr().err

    def test_setup_command_dispatches_to_setup(
        self, monkeypatch, temp_data_path, mock_downloads
    ):
        monkeypatch.setattr("sys.argv", ["starplot", "setup"])
        fonts_dl, _ = mock_downloads

        cli.main()

        assert FONT_URLS[0] in _urls_called(fonts_dl)

    @pytest.mark.parametrize("expected_url", FONT_URLS)
    def test_downloads_font(self, temp_data_path, mock_downloads, expected_url):
        fonts_dl, _ = mock_downloads

        cli.setup([])

        assert expected_url in _urls_called(fonts_dl)

    @pytest.mark.parametrize(
        "expected_url",
        [
            BIG_SKY.url,
            BIG_SKY_MAG9.url,
            BIG_SKY_MAG11.url,
            OPEN_NGC.url,
            CONSTELLATIONS_IAU.url,
            CONSTELLATION_BORDERS.url,
            MILKY_WAY.url,
        ],
    )
    def test_downloads_catalog(self, temp_data_path, mock_downloads, expected_url):
        _, catalogs_dl = mock_downloads

        cli.setup([])

        assert expected_url in _urls_called(catalogs_dl)

    def test_skips_catalogs_that_already_exist_on_a_second_run(
        self, temp_data_path, mock_downloads
    ):
        cli.setup([])

        with patch(
            "starplot.data.catalogs.download", side_effect=_fake_download
        ) as second_run_catalogs_dl:
            cli.setup([])

        assert second_run_catalogs_dl.call_count == 0


class TestServe:
    @pytest.fixture
    def bundle(self, tmp_path):
        root = tmp_path / "bundle"
        root.mkdir()
        (root / "scene.html").write_text("<html>scene</html>")
        (root / "manifest.json").write_text("{}")
        (root / "layer-abc.arrow").write_bytes(b"arrow-bytes")
        yield root

    @pytest.fixture
    def served_url(self, bundle):
        server = cli.create_server(bundle, port=0)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        host, port = server.server_address[:2]
        try:
            yield f"http://{host}:{port}"
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)

    def test_create_server_rejects_missing_directory(self, tmp_path):
        with pytest.raises(ValueError, match="not a directory"):
            cli.create_server(tmp_path / "missing")

    def test_serves_bundle_files(self, served_url):
        with urllib.request.urlopen(f"{served_url}/scene.html") as response:
            assert response.status == 200
            assert b"scene" in response.read()

    def test_arrow_mime_type(self, served_url):
        with urllib.request.urlopen(f"{served_url}/layer-abc.arrow") as response:
            assert response.headers.get_content_type() == (
                "application/vnd.apache.arrow.stream"
            )

    def test_manifest_not_cached(self, served_url):
        with urllib.request.urlopen(f"{served_url}/manifest.json") as response:
            assert "no-cache" in response.headers.get("Cache-Control", "")

    def test_layer_arrow_cached_immutable(self, served_url):
        with urllib.request.urlopen(f"{served_url}/layer-abc.arrow") as response:
            assert "immutable" in response.headers.get("Cache-Control", "")

    @pytest.mark.parametrize(
        "path",
        [
            "../outside.txt",
            "..%2foutside.txt",
            "subdir/../../outside.txt",
            "%2e%2e%2foutside.txt",
            "..%5coutside.txt",
        ],
    )
    def test_confined_to_bundle_root(self, served_url, path):
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{served_url}/{path}")
        assert error.value.code == 404

    def test_nul_byte_path_does_not_crash(self):
        # urllib rejects NULs before they reach the socket, so exercise the
        # handler's translate_path directly.
        handler = cli._BundleHandler.__new__(cli._BundleHandler)
        handler._root = Path("/tmp/served-root").resolve()

        with patch.object(
            http.server.SimpleHTTPRequestHandler,
            "translate_path",
            side_effect=ValueError("embedded null byte"),
        ):
            result = handler.translate_path("/%00evil")
        assert result.endswith(".starplot-forbidden")

    def test_symlink_escape_returns_404(self, tmp_path, served_url):
        """The confinement branch only triggers after resolve() — dot segments
        are stripped by translate_path, so a symlink is the real escape vector.
        """
        outside = tmp_path / "outside.txt"
        outside.write_text("secret")
        bundle = tmp_path / "bundle"
        (bundle / "escape.txt").symlink_to(outside)

        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{served_url}/escape.txt")
        assert error.value.code == 404

    def test_manifest_serves_exact_bytes(self, served_url, bundle):
        content = b'{"layers": []}'
        (bundle / "manifest.json").write_bytes(content)
        with urllib.request.urlopen(f"{served_url}/manifest.json") as response:
            assert response.read() == content

    @pytest.mark.parametrize("name", ["chart.html", "chart.HTML"])
    def test_serve_scene_bundle_serves_parent_and_finds_page(
        self, monkeypatch, tmp_path, name
    ):
        scene_dir = tmp_path / "chart.scene"
        scene_dir.mkdir()
        page = tmp_path / name
        page.write_text("<html></html>")
        captured = {}

        class _Server:
            server_address = ("127.0.0.1", 9999)

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        def _create_server(directory, host, port, **kwargs):
            captured["directory"] = Path(directory)
            captured.update(kwargs)
            return _Server()

        monkeypatch.setattr(cli, "create_server", _create_server)
        opened = []
        monkeypatch.setattr(cli.webbrowser, "open", lambda url: opened.append(url))

        cli.serve(scene_dir, open_browser=True)

        assert captured["directory"] == tmp_path
        assert captured["allowed_page"] == page
        assert captured["allowed_bundle"] == scene_dir
        assert opened == [f"http://127.0.0.1:9999/{name}"]

    def test_scene_bundle_mode_exposes_only_matching_page_and_bundle(self, tmp_path):
        scene_dir = tmp_path / "chart.scene"
        scene_dir.mkdir()
        page = tmp_path / "chart.html"
        page.write_text("<html>chart</html>")
        (scene_dir / "manifest.json").write_text("{}")
        (tmp_path / "private.txt").write_text("do not serve")
        (tmp_path / "other.html").write_text("other chart")
        (tmp_path / ".starplot-forbidden").write_text("sentinel must stay private")
        (scene_dir / "escape.txt").symlink_to(tmp_path / "private.txt")
        server = cli.create_server(
            tmp_path, port=0, allowed_page=page, allowed_bundle=scene_dir,
        )
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        host, port = server.server_address[:2]
        try:
            for path in ("/chart.html", "/chart.scene/manifest.json"):
                with urllib.request.urlopen(f"http://{host}:{port}{path}") as response:
                    assert response.status == 200
            for path in (
                "/", "/chart.scene/", "/private.txt", "/other.html",
                "/.starplot-forbidden", "/chart.scene/escape.txt",
            ):
                with pytest.raises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(f"http://{host}:{port}{path}")
                assert error.value.code == 404
            # The page was validated when the server started, but a later
            # replacement must not turn it into an escape from the served root.
            page.unlink()
            page.symlink_to(tmp_path / "private.txt")
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(f"http://{host}:{port}/chart.html")
            assert error.value.code == 404
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFO")
    def test_scene_bundle_refuses_fifo_without_blocking(self, tmp_path, monkeypatch):
        scene_dir = tmp_path / "chart.scene"
        scene_dir.mkdir()
        page = tmp_path / "chart.html"
        page.write_text("<html>chart</html>")
        os.mkfifo(scene_dir / "pending.arrow")
        actual_open = os.open
        fifo_flags = []

        def observe_open(path, flags, *args, **kwargs):
            if path == "pending.arrow":
                fifo_flags.append(flags)
                # Keep the negative control from hanging the test process.
                flags |= os.O_NONBLOCK
            return actual_open(path, flags, *args, **kwargs)

        server = cli.create_server(
            tmp_path, port=0, allowed_page=page, allowed_bundle=scene_dir,
        )
        monkeypatch.setattr(cli.os, "open", observe_open)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        host, port = server.server_address[:2]
        try:
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(
                    f"http://{host}:{port}/chart.scene/pending.arrow", timeout=2,
                )
            assert error.value.code == 404
            assert len(fifo_flags) == 1
            assert fifo_flags[0] & os.O_NONBLOCK
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)

    def test_serve_scene_requires_its_matching_page(self, tmp_path):
        scene_dir = tmp_path / "chart.scene"
        scene_dir.mkdir()
        (tmp_path / "other.html").write_text("unrelated")
        with pytest.raises(ValueError, match="no matching HTML page"):
            cli.serve(scene_dir, open_browser=False)

    def test_scene_page_symlink_cannot_authorize_sibling(self, tmp_path):
        scene_dir = tmp_path / "chart.scene"
        scene_dir.mkdir()
        private = tmp_path / "private.html"
        private.write_text("secret")
        page = tmp_path / "chart.html"
        page.symlink_to(private)
        with pytest.raises(ValueError, match="regular, non-symlink"):
            cli.create_server(
                tmp_path, port=0, allowed_page=page, allowed_bundle=scene_dir,
            )
        with pytest.raises(ValueError, match="no matching HTML page"):
            cli.serve(scene_dir, open_browser=False)

    @pytest.mark.parametrize("missing", ["dir_fd", "O_NONBLOCK"])
    def test_restricted_scene_requires_secure_descriptor_support(
        self, tmp_path, monkeypatch, missing,
    ):
        scene_dir = tmp_path / "chart.scene"
        scene_dir.mkdir()
        page = tmp_path / "chart.html"
        page.write_text("chart")
        if missing == "dir_fd":
            monkeypatch.setattr(cli.os, "supports_dir_fd", set())
        else:
            monkeypatch.delattr(cli.os, missing, raising=False)
        with pytest.raises(NotImplementedError, match="POSIX no-follow"):
            cli.create_server(
                tmp_path, port=0, allowed_page=page, allowed_bundle=scene_dir,
            )

    def test_scene_symlink_alias_cannot_downgrade_to_directory_mode(self, tmp_path):
        exports = tmp_path / "exports"
        exports.mkdir()
        (exports / "private.txt").write_text("secret")
        alias = tmp_path / "chart.scene"
        alias.symlink_to(exports, target_is_directory=True)
        with pytest.raises(ValueError, match="scene bundle alias"):
            cli.serve(alias, open_browser=False)

    def test_serve_command_parses_arguments(self, monkeypatch, bundle):
        monkeypatch.setattr(
            "sys.argv",
            ["starplot", "serve", str(bundle), "--port", "8123", "--no-open"],
        )
        with patch("starplot.cli.serve") as serve_call:
            cli.main()

        serve_call.assert_called_once_with(str(bundle), "127.0.0.1", 8123, False)

    def test_serve_opens_browser_by_default(self, monkeypatch, bundle):
        monkeypatch.setattr("sys.argv", ["starplot", "serve", str(bundle)])
        with patch("starplot.cli.serve") as serve_call:
            cli.main()

        assert serve_call.call_args.args[-1] is True
