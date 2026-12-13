"""Regression tests for Jellyfin /sso/ OIDC redirect and ROM Hub unofficial catalog filter."""
from __future__ import annotations

import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from romarr import ui
from romarr.app import ROMarr, make_handler


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def test_jellyfin_sso_redirects_to_configured_jellyfin_public_url(tmp_path: Path):
    lib = tmp_path / "library"
    lib.mkdir()
    svc = ROMarr({
        "ROMARR_CONFIG": str(tmp_path / "data"),
        "ROMARR_LIBRARY": str(lib),
        "ROMARR_API_KEY": "test-key",
    }, defer_dats=True)
    svc.store.settings["libraries"] = [
        {
            "name": "Jellyfin / JellyEmu",
            "type": "jellyemu",
            "enable": True,
            "url": "http://192.168.0.251:8096",
            "public_url": "https://jellyfin.example.com",
        }
    ]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/sso/OID/start/authentik?foo=1",
            headers={"X-Api-Key": "test-key"},
        )
        try:
            opener.open(req, timeout=5)
            raise AssertionError("Expected 302 redirect for /sso/OID/start/authentik")
        except urllib.error.HTTPError as err:
            assert err.code == 302
            assert err.headers.get("Location") == "https://jellyfin.example.com/sso/OID/start/authentik?foo=1"
    finally:
        srv.shutdown()
        srv.server_close()


def test_unofficial_catalog_filter_matches_non_bundled_catalogues():
    src = Path(ui.__file__).read_text(encoding="utf-8")
    assert "item.origin==='catalogue'&&item.catalogue!=='bundled'" in src
    assert "All matching plugins are already installed" in src
