"""Komga connector: the requests Komga receives."""

from __future__ import annotations

import base64

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import komga
from romarr.notify import Message

send = komga.CONNECTORS[0].send
check = komga.CONNECTORS[0].test

LIBRARIES = [{"id": "0B4RP4K2Z9W7Q", "name": "Game Manuals", "root": "/data/manuals"},
             {"id": "0B4RP4K3A1B2C", "name": "Comics", "root": "/data/comics"}]
ADMIN = {"id": "u1", "email": "admin@example.org", "roles": ["ADMIN", "FILE_DOWNLOAD"]}


@pytest.fixture(scope="module")
def server():
    """One local server for the module; starting one per test costs half a second."""
    with CaptureServer() as srv:
        yield srv


@pytest.fixture
def srv(server):
    """The module's server answering like Komga does."""
    server.requests.clear()
    server.routes.clear()
    server.reply("GET", "/api/v1/libraries", 200, LIBRARIES)
    server.reply("POST", "/api/v1/libraries/", 202, "")
    server.reply("GET", "/api/v2/users/me", 200, ADMIN)
    return server


def calls(srv: CaptureServer) -> list[tuple[str, str]]:
    return [(hit.method, hit.path) for hit in srv.requests]


def keyed(url: str, **kw) -> dict:
    return {"type": "komga", "url": url, "key": "komga-key", **kw}


def test_an_import_scans_every_library_with_the_api_key(srv):
    assert send(keyed(srv.url), Message("import", "Imported Metroid manual"))
    assert calls(srv) == [("GET", "/api/v1/libraries"),
                          ("POST", "/api/v1/libraries/0B4RP4K2Z9W7Q/scan"),
                          ("POST", "/api/v1/libraries/0B4RP4K3A1B2C/scan")]
    for hit in srv.requests:
        assert hit.header("X-API-Key") == "komga-key"
        assert hit.header("Authorization") == ""
    assert srv.last.query == {} and srv.last.body == b""


def test_basic_auth_with_email_and_password(srv):
    cfg = {"url": srv.url, "user": "admin@example.org", "password": "s3cret:pw"}
    assert send(cfg, Message("upgrade", "x"))
    expected = base64.b64encode(b"admin@example.org:s3cret:pw").decode()
    assert all(hit.header("Authorization") == f"Basic {expected}" for hit in srv.requests)
    assert all(hit.header("X-API-Key") == "" for hit in srv.requests)


def test_only_the_chosen_libraries_are_scanned(srv):
    assert send(keyed(srv.url, library="game manuals, 0B4RP4K2Z9W7Q"), Message("import", "x"))
    assert calls(srv) == [("GET", "/api/v1/libraries"),
                          ("POST", "/api/v1/libraries/0B4RP4K2Z9W7Q/scan")]


def test_an_unknown_library_names_the_real_ones_and_scans_nothing(srv):
    assert not send(keyed(srv.url, library="Manuals"), Message("import", "x"))
    assert calls(srv) == [("GET", "/api/v1/libraries")]
    assert notify._last.reason == ("Komga has no library 'Manuals'; its libraries are: "
                                   "Game Manuals, Comics")


@pytest.mark.parametrize("event", ["grab", "failure", "bad-dump", "update"])
def test_events_that_change_no_files_make_no_request(srv, event):
    assert send(keyed(srv.url), Message(event, "x"))
    assert srv.requests == []


@pytest.mark.parametrize("cfg,words", [
    ({"key": "k"}, "Komga needs its server URL"),
    ({"url": "URL", "password": "pw"}, "the email of a Komga admin account"),
    ({"url": "URL", "user": "a@b.c"}, "the password of a Komga admin account"),
])
def test_missing_settings_are_named_before_anything_is_sent(srv, cfg, words):
    cfg = {k: srv.url if v == "URL" else v for k, v in cfg.items()}
    assert not send(cfg, Message("import", "x"))
    assert srv.requests == []
    assert words in notify._last.reason


def test_a_non_http_url_is_refused(srv):
    assert not send(keyed("file:///srv/komga"), Message("import", "x"))
    assert srv.requests == []
    assert "http://" in notify._last.reason


def test_a_refused_key_is_reported(srv):
    srv.reply("GET", "/api/v1/libraries", 401, "")
    assert not send(keyed(srv.url), Message("import", "x"))
    assert notify._last.reason == ("Komga refused the API key or login while listing "
                                   "libraries (HTTP 401)")


def test_a_non_admin_is_told_why_the_scan_was_refused(srv):
    srv.reply("POST", "/api/v1/libraries/", 403, "")
    assert not send(keyed(srv.url), Message("import", "x"))
    assert calls(srv) == [("GET", "/api/v1/libraries"),
                          ("POST", "/api/v1/libraries/0B4RP4K2Z9W7Q/scan")]
    assert "HTTP 403" in notify._last.reason and "admin" in notify._last.reason


def test_a_server_error_reports_the_http_status(srv):
    srv.reply("POST", "/api/v1/libraries/", 500, {"message": "Internal Server Error"})
    assert not send(keyed(srv.url), Message("import", "x"))
    assert "HTTP 500" in notify._last.reason


def test_something_that_is_not_komga_is_explained(srv):
    srv.reply("GET", "/api/v1/libraries", 200, "<html>login</html>")
    assert not send(keyed(srv.url), Message("import", "x"))
    assert "not a list of Komga libraries" in notify._last.reason


def test_no_visible_libraries_is_a_failure(srv):
    srv.reply("GET", "/api/v1/libraries", 200, [])
    assert not send(keyed(srv.url), Message("import", "x"))
    assert "no libraries" in notify._last.reason


def test_the_test_button_checks_the_account_and_libraries_without_scanning(srv):
    ok, detail = check(keyed(srv.url))
    assert ok, detail
    assert calls(srv) == [("GET", "/api/v2/users/me"), ("GET", "/api/v1/libraries")]
    assert detail == ("Connected to Komga as admin@example.org. After an import it scans "
                      "all 2 libraries (Game Manuals, Comics).")


def test_the_test_button_names_the_chosen_libraries(srv):
    ok, detail = check(keyed(srv.url, library="Comics"))
    assert ok and detail.endswith("it scans Comics.")
    ok, detail = check(keyed(srv.url, library="Nope"))
    assert not ok and "'Nope'" in detail
    assert all(hit.method == "GET" for hit in srv.requests)


def test_the_test_button_catches_an_account_that_is_not_an_admin(srv):
    srv.reply("GET", "/api/v2/users/me", 200, {"email": "kid@example.org", "roles": ["PAGE_STREAMING"]})
    ok, detail = check(keyed(srv.url))
    assert not ok and "kid@example.org is not an admin" in detail
    assert calls(srv) == [("GET", "/api/v2/users/me")]


def test_the_test_button_copes_with_a_komga_without_the_account_endpoint(srv):
    srv.reply("GET", "/api/v2/users/me", 404, "")
    ok, detail = check(keyed(srv.url))
    assert ok and detail.startswith("Connected to Komga. After an import")


def test_the_test_button_reports_a_refused_login(srv):
    srv.reply("GET", "/api/v2/users/me", 401, "")
    ok, detail = check(keyed(srv.url))
    assert not ok
    assert detail == "Komga refused the API key or login while signing in (HTTP 401)."


def test_a_down_server_fails_without_raising():
    assert not send(keyed("http://127.0.0.1:9"), Message("import", "x"))
    assert "could not reach" in notify._last.reason
    ok, detail = check(keyed("http://127.0.0.1:9"))
    assert not ok and detail.startswith("Komga did not answer: could not reach")
