"""Modern Jellyfin authentication stays on its configured server origin."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

import pytest
import requests

from romarr.app import ROMarr
from romarr.libraries import JellyEmuConfig, JellyEmuLibrary


def test_jellyfin_credentials_only_go_to_jellyfin_and_never_follow_foreign_redirect(tmp_path, monkeypatch):
    """Drive both native JellyEmu and the typed portal through real sockets."""
    seen_jelly = []
    seen_romm = []
    foreign_url = ""

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            seen_romm.append((self.path, dict(self.headers.items())))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    class Jelly(BaseHTTPRequestHandler):
        def do_GET(self):
            seen_jelly.append((self.path, dict(self.headers.items())))
            if self.path in {"/unsafe", "/System/Info-redirect"}:
                self.send_response(302)
                self.send_header("Location", foreign_url + "/foreign-target")
                self.end_headers()
                return
            if self.path == "/":
                self.send_response(302)
                self.send_header("Location", "/System/Info")
                self.end_headers()
                return
            status = 200 if 'Token="jf-key"' in self.headers.get("Authorization", "") else 401
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"Version":"12.4.0"}')

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Other) as other, \
            ThreadingHTTPServer(("127.0.0.1", 0), Jelly) as jelly:
        threads = [Thread(target=s.serve_forever, daemon=True) for s in (other, jelly)]
        for t in threads:
            t.start()
        foreign_url = f"http://127.0.0.1:{other.server_port}"
        jelly_url = f"http://127.0.0.1:{jelly.server_port}"
        try:
            env = {"ROMARR_DATA": str(tmp_path / "config.json"),
                   "ROMM_USERNAME": "wrong-user", "ROMM_PASSWORD": "wrong-password",
                   "ROMM_API_TOKEN": "ambient-romm"}
            service = ROMarr(env)
            for name, kind, url, token in (
                ("Romm", "romm", foreign_url, "romm-key"),
                ("Jelly", "jellyemu", jelly_url, "jf-key"),
            ):
                service.store.put_item("libraries", {
                    "type": kind, "name": name, "url": url, "api_key": token,
                    "path": str(tmp_path / name), "enable": True,
                })
            service.reload_libraries()
            targets = service._portal_targets()
            assert targets[jelly_url]["type"] == "jellyemu"
            assert targets[foreign_url]["type"] == "romm"
            assert targets[jelly_url]["username"] == targets[jelly_url]["password"] == ""

            # An ambient netrc is not allowed to override the Jellyfin API key.
            netrc = tmp_path / "netrc"
            netrc.write_text("machine 127.0.0.1 login ambient password wrong\n")
            netrc.chmod(0o600)
            monkeypatch.setenv("NETRC", str(netrc))
            library = JellyEmuLibrary(JellyEmuConfig(jelly_url, "jf-key"))
            assert library.reachable()
            with pytest.raises(requests.HTTPError, match="final server URL"):
                library._get("/System/Info-redirect")
            assert all(path != "/foreign-target" for path, _ in seen_romm)
            monkeypatch.delenv("NETRC")

            service._active_portal_url = foreign_url
            # /System/Info is routed to Jellyfin even with RomM as active portal.
            assert service.proxy_portal(path="/System/Info")[0] == 200
            # Same-origin web redirects work; cross-origin follow is disallowed.
            assert service.proxy_portal(url=jelly_url, path="/")[0] == 200
            assert service.proxy_portal(url=jelly_url, path="/unsafe", range_header="bytes=0-31")[0] == 502
            assert service.proxy_portal(url="http://localhost:1", path="/System/Info")[0] == 403
            assert all(path != "/foreign-target" for path, _ in seen_romm)
            assert service.proxy_portal(url=jelly_url, path="/System/Info?unauthed=1", with_credentials=False)[0] == 401
            service._env.pop("ROMM_USERNAME")
            service._env.pop("ROMM_PASSWORD")
            assert service.proxy_portal(url=foreign_url, path="/api/roms?portal-confirmed=1")[0] == 200
        finally:
            for s in (other, jelly):
                s.shutdown()
            for t in threads:
                t.join()

    assert len(seen_jelly) >= 6
    for path, headers in seen_jelly:
        if path == "/System/Info?unauthed=1":
            assert "Authorization" not in headers
            continue
        assert headers["Authorization"].startswith("MediaBrowser ")
        assert 'Token="jf-key"' in headers["Authorization"]
        assert "X-Api-Key" not in headers and "X-Emby-Token" not in headers
    path, headers = next(row for row in seen_romm if row[0] == "/api/roms?portal-confirmed=1")
    assert urlsplit(path).path == "/api/roms"
    assert headers["Authorization"] == "Bearer romm-key"
    assert headers["X-Api-Key"] == "romm-key"
    assert all("jf-key" not in str(headers) for _, headers in seen_romm)
