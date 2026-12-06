"""Regression tests for HTML Cache-Control (#442) and stdlib gzip (#443)."""

from __future__ import annotations

import gzip
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from romarr.app import ROMarr, _accepts_gzip, make_handler


@pytest.fixture
def server(tmp_path):
    """Loopback ROMarr server with auth enabled and a known API key."""
    service = ROMarr({
        "ROMARR_DATA": str(tmp_path / "s.json"),
        "ROMARR_API_KEY": "testkey",
    })
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", service
    httpd.shutdown()
    httpd.server_close()


def _fetch(url: str, headers: dict[str, str] | None = None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


def _header(headers: dict[str, str], name: str) -> str:
    for k, v in headers.items():
        if k.lower() == name.lower():
            return v
    return ""


def test_accepts_gzip_parsing():
    assert _accepts_gzip("gzip, deflate, br") is True
    assert _accepts_gzip("br, gzip;q=0.8") is True
    assert _accepts_gzip("gzip;q=0") is False
    assert _accepts_gzip("gzip; q=0.0") is False
    assert _accepts_gzip("deflate, br") is False
    assert _accepts_gzip("") is False
    assert _accepts_gzip(None) is False


def test_html_responses_send_cache_control_no_store(server):
    base, _ = server

    # Unauthenticated sign-in page
    code, headers, _ = _fetch(f"{base}/")
    assert code == 200
    assert _header(headers, "Content-Type").startswith("text/html")
    assert _header(headers, "Cache-Control") == "no-store"

    # Authenticated SPA page
    code, headers, _ = _fetch(f"{base}/", headers={"X-Api-Key": "testkey"})
    assert code == 200
    assert _header(headers, "Content-Type").startswith("text/html")
    assert _header(headers, "Cache-Control") == "no-store"


def test_gzip_compresses_large_html_and_roundtrips(server):
    base, _ = server

    # Identity response (no Accept-Encoding)
    code_id, hdrs_id, body_id = _fetch(f"{base}/", headers={"X-Api-Key": "testkey"})
    assert code_id == 200
    assert _header(hdrs_id, "Content-Encoding") == ""
    assert len(body_id) > 10_000

    # Gzip response
    code_gz, hdrs_gz, body_gz = _fetch(
        f"{base}/",
        headers={"X-Api-Key": "testkey", "Accept-Encoding": "gzip, deflate"},
    )
    assert code_gz == 200
    assert _header(hdrs_gz, "Content-Encoding") == "gzip"
    assert "accept-encoding" in _header(hdrs_gz, "Vary").lower()
    assert int(_header(hdrs_gz, "Content-Length")) == len(body_gz)
    assert len(body_gz) < len(body_id) // 2
    assert gzip.decompress(body_gz) == body_id


def test_gzip_respects_q_zero_and_leaves_small_or_binary_untouched(server):
    base, _ = server

    # gzip;q=0 must stay identity
    code, hdrs, _ = _fetch(
        f"{base}/",
        headers={"X-Api-Key": "testkey", "Accept-Encoding": "gzip;q=0"},
    )
    assert code == 200
    assert _header(hdrs, "Content-Encoding") == ""

    # Small JSON (< 1 KB) stays identity
    code_h, hdrs_h, body_h = _fetch(
        f"{base}/api/health",
        headers={"Accept-Encoding": "gzip"},
    )
    assert code_h == 200
    assert len(body_h) < 1024
    assert _header(hdrs_h, "Content-Encoding") == ""
