"""Navidrome / Subsonic connector: the API calls the music server receives."""

from __future__ import annotations

import hashlib

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import subsonic
from romarr.notify import Message

send = subsonic.CONNECTORS[0].send
check = subsonic.CONNECTORS[0].test

OK = {"subsonic-response": {"status": "ok", "version": "1.16.1", "type": "navidrome",
                            "serverVersion": "0.53.3 (13af8ed4)", "openSubsonic": True}}


def failed(code: int, message: str) -> dict:
    """A Subsonic refusal: HTTP 200 with status "failed" in the body."""
    return {"subsonic-response": {"status": "failed", "version": "1.16.1",
                                  "error": {"code": code, "message": message}}}


@pytest.fixture(scope="module")
def server():
    """One local server for the module; starting one per test costs half a second."""
    with CaptureServer() as srv:
        yield srv


@pytest.fixture
def srv(server):
    """The module's server answering every call like Navidrome does."""
    server.requests.clear()
    server.routes.clear()
    server.reply("GET", "/rest/", 200, OK)
    return server


def login(url: str, **kw) -> dict:
    return {"type": "subsonic", "url": url, "user": "alice", "password": "p&ss=wörd", **kw}


def test_token_matches_the_example_in_the_subsonic_api_docs():
    params = subsonic.credentials({"user": "admin", "password": "sesame"}, salt="c19b2d")
    assert params == {"u": "admin", "t": "26719a1196d2a940705a59634eb18eab", "s": "c19b2d"}


def test_an_import_starts_a_scan_with_a_salted_token(srv):
    assert send(login(srv.url), Message("import", "Imported Chrono Trigger OST"))
    hit = srv.last
    assert (hit.method, hit.path, hit.body) == ("GET", "/rest/startScan.view", b"")
    query = dict(hit.query)
    salt, token = query.pop("s"), query.pop("t")
    assert query == {"u": "alice", "v": "1.15.0", "c": "ROMarr", "f": "json"}
    assert len(salt) >= 6
    assert token == hashlib.md5(("p&ss=wörd" + salt).encode()).hexdigest()
    assert "p&ss" not in hit.path and "wörd" not in str(hit.query)


def test_every_request_gets_a_fresh_salt(srv):
    assert send(login(srv.url), Message("import", "x"))
    assert send(login(srv.url), Message("upgrade", "x"))
    first, second = srv.requests
    assert first.query["s"] != second.query["s"]
    assert first.query["t"] != second.query["t"]


def test_an_api_key_is_sent_alone(srv):
    assert send(login(srv.url, key="k-123"), Message("import", "x"))
    assert srv.last.query == {"apiKey": "k-123", "v": "1.15.0", "c": "ROMarr", "f": "json"}


def test_an_api_key_alone_is_enough(srv):
    assert send({"url": srv.url, "key": "k-123"}, Message("import", "x"))
    assert srv.last.path == "/rest/startScan.view"


def test_a_server_under_a_path_keeps_it(srv):
    srv.reply("GET", "/music/rest/", 200, OK)
    assert send(login(srv.url + "/music/"), Message("import", "x"))
    assert srv.last.path == "/music/rest/startScan.view"


@pytest.mark.parametrize("event", ["grab", "failure", "bad-dump", "update"])
def test_events_that_change_no_files_make_no_request(srv, event):
    assert send(login(srv.url), Message(event, "x"))
    assert srv.requests == []


@pytest.mark.parametrize("cfg,words", [
    ({"user": "alice", "password": "x"}, "needs its URL"),
    ({"url": "URL", "password": "x"}, "enter the username (or an API key instead)"),
    ({"url": "URL", "user": "alice"}, "enter the password (or an API key instead)"),
])
def test_missing_settings_are_named_before_anything_is_sent(srv, cfg, words):
    cfg = {k: srv.url if v == "URL" else v for k, v in cfg.items()}
    assert not send(cfg, Message("import", "x"))
    assert srv.requests == []
    assert words in notify._last.reason


def test_a_non_http_url_is_refused(srv):
    assert not send(login("ftp://music.local"), Message("import", "x"))
    assert srv.requests == []
    assert "http://" in notify._last.reason


def test_a_wrong_password_is_caught_in_the_body_not_the_status(srv):
    srv.reply("GET", "/rest/", 200, failed(40, "Wrong username or password"))
    assert not send(login(srv.url), Message("import", "x"))
    assert notify._last.reason == "the server refused startScan (error 40): Wrong username or password"


def test_an_account_that_may_not_scan_is_told_to_use_an_admin(srv):
    srv.reply("GET", "/rest/", 200, failed(50, "User not authorized for the given operation"))
    assert not send(login(srv.url), Message("import", "x"))
    assert "error 50" in notify._last.reason and "admin account" in notify._last.reason


def test_a_server_too_old_for_startscan_is_explained(srv):
    srv.reply("GET", "/rest/", 200, failed(30, "Incompatible Subsonic REST protocol version."))
    assert not send(login(srv.url), Message("import", "x"))
    assert "1.15.0" in notify._last.reason and "update the server" in notify._last.reason


def test_something_that_is_not_subsonic_is_explained(srv):
    srv.reply("GET", "/rest/", 200, "<html>Welcome to nginx</html>")
    assert not send(login(srv.url), Message("import", "x"))
    assert "not a Subsonic API response" in notify._last.reason


def test_a_server_error_reports_the_http_status(srv):
    srv.reply("GET", "/rest/", 502, "Bad Gateway")
    assert not send(login(srv.url), Message("import", "x"))
    assert "HTTP 502" in notify._last.reason


def test_the_test_button_pings_without_scanning(srv):
    ok, detail = check(login(srv.url))
    assert ok, detail
    assert [hit.path for hit in srv.requests] == ["/rest/ping.view"]
    assert detail.startswith("Connected to navidrome 0.53.3 (13af8ed4) (Subsonic API 1.16.1) "
                             "as alice.")


def test_the_test_button_with_an_api_key(srv):
    ok, detail = check({"url": srv.url, "key": "k-123"})
    assert ok and "with the API key" in detail
    assert srv.last.query["apiKey"] == "k-123" and "u" not in srv.last.query


def test_the_test_button_reports_a_refused_login(srv):
    srv.reply("GET", "/rest/", 200, failed(40, "Wrong username or password"))
    ok, detail = check(login(srv.url))
    assert not ok
    assert detail == "The server refused ping (error 40): Wrong username or password."


def test_the_test_button_names_a_missing_password(srv):
    ok, detail = check({"url": srv.url, "user": "alice"})
    assert not ok and detail == "Enter the password (or an API key instead)."
    assert srv.requests == []


def test_a_down_server_fails_without_raising():
    assert not send(login("http://127.0.0.1:9"), Message("import", "x"))
    assert "could not reach" in notify._last.reason
    ok, detail = check(login("http://127.0.0.1:9"))
    assert not ok and detail.startswith("The music server did not answer: could not reach")
