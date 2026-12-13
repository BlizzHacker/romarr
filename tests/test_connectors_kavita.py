"""Kavita connector: scans after imports, and falls back to the plugin sign-in."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import kavita
from romarr.notify import Message

SEND = kavita.CONNECTORS[0].send
TEST = kavita.CONNECTORS[0].test
LIBS = [{"id": 1, "name": "Game Manuals"}, {"id": 2, "name": "Comics"}]


def cfg(url, **kw):
    return {"url": url, "key": "k-123", **kw}


def test_an_import_scans_every_library_with_the_key_header():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url), Message("import", "Zelda manual"))
        hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/api/Library/scan-all")
    assert hit.header("x-api-key") == "k-123"


def test_chosen_libraries_are_matched_by_name_and_scanned_one_by_one():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/Library/libraries", 200, LIBS)
        assert SEND(cfg(srv.url, library="game manuals"), Message("upgrade", "x"))
        scans = [h for h in srv.requests if h.path == "/api/Library/scan"]
    assert [h.query["libraryId"] for h in scans] == ["1"]


def test_an_unknown_library_names_the_real_ones():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/Library/libraries", 200, LIBS)
        assert not SEND(cfg(srv.url, library="Nope"), Message("import", "x"))
    assert "Game Manuals" in notify._last.reason


def test_grabs_and_failures_make_no_request():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url), Message("grab", "x"))
        assert SEND(cfg(srv.url), Message("failure", "x"))
        assert not srv.requests


def test_an_older_kavita_gets_the_plugin_sign_in():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/Library/scan-all", 401, {})
        srv.reply("POST", "/api/Plugin/authenticate", 200, {"token": "jwt"})
        # The retried scan with the bearer token is answered by the same 401
        # route, so the connector must give up after one sign-in, not loop.
        assert not SEND(cfg(srv.url), Message("import", "x"))
        paths = [h.path for h in srv.requests]
        auth = srv.requests[-1].header("Authorization")
    assert paths == ["/api/Library/scan-all", "/api/Plugin/authenticate", "/api/Library/scan-all"]
    assert auth == "Bearer jwt"


def test_a_pasted_opds_url_gives_its_key():
    assert kavita.auth_key({"key": "http://k:5000/api/opds/abc-123"}) == "abc-123"


def test_the_test_button_lists_libraries_and_never_scans():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/Library/libraries", 200, LIBS)
        ok, detail = TEST(cfg(srv.url))
        methods = {h.method for h in srv.requests}
    assert ok and "Game Manuals" in detail
    assert methods == {"GET"}


def test_a_refused_key_says_where_to_find_a_new_one():
    with CaptureServer() as srv:
        srv.reply("*", "/api/", 401, {})
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "3rd Party Clients" in detail


def test_a_non_http_address_is_refused():
    assert not SEND(cfg("file:///etc"), Message("import", "x"))
