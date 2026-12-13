"""Regression tests for Jellyfin /sso/ OIDC proxy and ROM Hub unofficial catalog filter."""
from __future__ import annotations

import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from romarr import ui
from romarr.app import ROMarr, make_handler


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def test_jellyfin_sso_proxies_oidc_redirect_with_forwarded_host(tmp_path: Path):
    seen_headers: dict[str, str] = {}

    class FakeJellyfin(BaseHTTPRequestHandler):
        def do_GET(self):
            seen_headers["Host"] = self.headers.get("Host") or ""
            seen_headers["X-Forwarded-Proto"] = self.headers.get("X-Forwarded-Proto") or ""
            safe_host = seen_headers["Host"].replace("\r", "").replace("\n", "")
            loc = f"https://idp.example.com/authorize?redirect_uri=https://{safe_host}/sso/OID/redirect/authentik"
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Set-Cookie", "jf_sso_state=abc; Path=/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, fmt, *args):
            pass

    jf_srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeJellyfin)
    jf_port = jf_srv.server_address[1]
    threading.Thread(target=jf_srv.serve_forever, daemon=True).start()

    lib = tmp_path / "library"
    lib.mkdir()
    svc = ROMarr({
        "ROMARR_DATA": str(tmp_path / "data"),
        "ROMARR_LIBRARY_DIR": str(lib),
        "ROMARR_API_KEY": "test-key",
    }, defer_dats=True)
    svc.store.settings["libraries"] = [
        {
            "name": "Jellyfin / JellyEmu",
            "type": "jellyemu",
            "enable": True,
            "url": f"http://127.0.0.1:{jf_port}",
            "public_url": "https://jellyfin.example.com",
        }
    ]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/sso/OID/start/authentik",
            headers={"X-Api-Key": "test-key", "X-Forwarded-Proto": "https"},
        )
        try:
            opener.open(req, timeout=5)
            raise AssertionError("Expected 302 redirect from proxied Jellyfin SSO")
        except urllib.error.HTTPError as err:
            assert err.code == 302
            assert f"https://127.0.0.1:{port}/sso/OID/redirect/authentik" in (err.headers.get("Location") or "")
            assert "jf_sso_state=abc" in (err.headers.get("Set-Cookie") or "")
    finally:
        srv.shutdown()
        srv.server_close()
        jf_srv.shutdown()
        jf_srv.server_close()


def test_unofficial_catalog_filter_matches_non_bundled_catalogues():
    src = Path(ui.__file__).read_text(encoding="utf-8")
    assert "item.origin==='catalogue'&&item.catalogue!=='bundled'" in src
    assert "All matching plugins are already installed" in src
