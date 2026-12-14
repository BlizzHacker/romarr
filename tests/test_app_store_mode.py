"""Tests for App Store / iOS compliance mode (Guideline 5.2.3).

Ensures built-in download capabilities are disabled out of the box when
ROMARR_APPLE_STANDALONE=1 or ROMARR_APP_STORE_MODE=1, remain enabled for
standard desktop/Docker installs, and unlock only when a user installs a
download-capable plugin.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from romarr.app import ROMarr, make_handler
from romarr.ui import page as ui_page


def _start_server(tmp_path: Path, extra_env: dict[str, str]):
    lib = tmp_path / "library"
    dats = tmp_path / "dats"
    lib.mkdir(exist_ok=True)
    dats.mkdir(exist_ok=True)
    env = {
        "ROMARR_DATA": str(tmp_path / "romarr.json"),
        "LIBRARY_PATH": str(lib),
        "DAT_PATH": str(dats),
        "ROMARR_AUTH": "disabled",
        "ROMARR_NO_BROWSER": "1",
        **extra_env,
    }
    service = ROMarr(env, defer_dats=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return service, srv, f"http://127.0.0.1:{srv.server_port}"


def _req(url: str, method: str = "GET", body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, raw
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def test_default_desktop_mode_keeps_downloads_enabled(tmp_path: Path):
    service, srv, base = _start_server(tmp_path, {})
    try:
        assert service.app_store_mode is False
        assert service.downloads_allowed() is True
        code, raw = _req(f"{base}/api/v1/system/status")
        assert code == 200
        status = json.loads(raw)
        assert status["app_store_mode"] is False
        assert status["downloads_enabled"] is True
        assert status["download_plugin_required"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_apple_standalone_blocks_all_builtin_download_endpoints(tmp_path: Path, monkeypatch):
    from romarr import hub as hub_mod

    monkeypatch.setattr(hub_mod, "plugins", lambda local_only=False: {"items": []})
    service, srv, base = _start_server(tmp_path, {"ROMARR_APPLE_STANDALONE": "1"})
    try:
        assert service.app_store_mode is True
        assert service.downloads_allowed() is False

        code, raw = _req(f"{base}/api/v1/system/status")
        assert code == 200
        status = json.loads(raw)
        assert status["app_store_mode"] is True
        assert status["downloads_enabled"] is False
        assert status["download_plugin_required"] is True
        assert status["clients"] == []

        # Every built-in download / grab / indexer / client write must return 403
        blocked_posts = [
            ("/api/v1/release/grab", {"title": "Test", "downloadUrl": "https://example.com/a.zip"}),
            ("/api/v1/release/push", {"title": "Test", "downloadUrl": "https://example.com/a.zip"}),
            ("/api/v1/downloadclient", {"name": "Direct", "implementation": "DirectHttp"}),
            ("/api/v1/indexer", {"name": "Idx", "implementation": "Torznab"}),
            ("/api/v1/wanted/add", {"title": "Test", "platform": "snes"}),
            ("/api/v1/command", {"name": "GameSearch"}),
            ("/api/v1/command", {"name": "MissingGameSearch"}),
            ("/api/request", {"game": "Super Metroid", "platform": "snes"}),
            ("/api/v1/arcade-punks/grab", {"id": "x"}),
            ("/api/v1/soundtracks/download", {"id": "x"}),
        ]
        for path, payload in blocked_posts:
            st, body = _req(f"{base}{path}", method="POST", body=payload)
            assert st == 403, f"Expected 403 on POST {path}, got {st}: {body}"
            parsed = json.loads(body)
            assert parsed["code"] == "download_plugin_required"
            assert parsed["downloadPluginRequired"] is True

        # Read-only library and health endpoints keep working normally
        st_games, _ = _req(f"{base}/api/v1/game")
        assert st_games == 200

        # HTML page hides download nav items and marks data-downloads-enabled="0"
        st_html, html = _req(f"{base}/")
        assert st_html == 200
        assert 'data-downloads-enabled="0"' in html
        assert 'data-app-store-mode="1"' in html
        nav_start = html.index('<div id="navwrap">')
        nav_end = html.index('</nav>', nav_start)
        nav_html = html[nav_start:nav_end]
        assert "Download Clients" not in nav_html
        assert "Indexers" not in nav_html
        assert 'data-group="wanted"' not in nav_html
    finally:
        srv.shutdown()
        srv.server_close()


def test_download_plugin_unlocks_downloads_in_app_store_mode(tmp_path: Path, monkeypatch):
    from romarr import hub as hub_mod

    monkeypatch.setattr(hub_mod, "plugins", lambda local_only=False: {"items": []})
    service, srv, base = _start_server(tmp_path, {"ROMARR_APP_STORE_MODE": "1"})
    try:
        assert service.downloads_allowed() is False

        # Once the user installs an enabled download/search plugin via ROM Hub,
        # downloads and full navigation unlock automatically.
        monkeypatch.setattr(
            hub_mod,
            "plugins",
            lambda local_only=False: {
                "items": [
                    {
                        "slug": "rom-hub-downloader",
                        "capabilities": ["download", "search"],
                        "installed": True,
                        "enabled": True,
                    }
                ]
            },
        )
        assert service.has_download_plugin() is True
        assert service.downloads_allowed() is True
        st_status, raw = _req(f"{base}/api/v1/system/status")
        assert st_status == 200
        assert json.loads(raw)["downloads_enabled"] is True
        st_html, html = _req(f"{base}/")
        assert st_html == 200
        assert 'data-downloads-enabled="0"' not in html
        assert "Download Clients" in html
    finally:
        srv.shutdown()
        srv.server_close()


def test_ui_page_helper_respects_downloads_enabled_flag():
    default_html = ui_page()
    assert 'data-downloads-enabled="0"' not in default_html
    assert "Download Clients" in default_html

    ios_html = ui_page(downloads_enabled=False, app_store_mode=True)
    assert 'data-downloads-enabled="0"' in ios_html
    assert 'data-app-store-mode="1"' in ios_html
