"""Navidrome / Subsonic connector: the API calls the music server receives."""

from __future__ import annotations

from urllib.parse import parse_qs

import pytest
from connector_harness import CaptureServer, RawServer

from romarr import notify
from romarr.connectors import subsonic
from romarr.notify import Message

send = subsonic.CONNECTORS[0].send
check = subsonic.CONNECTORS[0].test

OK = {"subsonic-response": {"status": "ok", "version": "1.16.1", "type": "navidrome",
                            "serverVersion": "0.65.0", "openSubsonic": True}}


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
    server.reply("POST", "/rest/", 200, OK)
    return server


def login(url: str, **kw) -> dict:
    return {"type": "subsonic", "url": url, "key": "k-123", **kw}


def test_an_import_starts_a_scan_without_credentials_in_the_url(srv):
    assert send(login(srv.url, user="legacy", password="unused"), Message("import", "Imported soundtrack"))
    hit = srv.last
    assert (hit.method, hit.path, hit.query) == ("POST", "/rest/startScan.view", {})
    assert parse_qs(hit.body.decode()) == {
        "apiKey": ["k-123"], "v": ["1.15.0"], "c": ["ROMarr"], "f": ["json"],
    }


def test_a_redirect_is_not_followed():
    with CaptureServer() as other:
        response = (f"HTTP/1.1 307 Temporary Redirect\r\n"
                    f"Location: {other.url}/receive\r\n"
                    "Content-Length: 0\r\nConnection: close\r\n\r\n").encode()
        with RawServer(script=lambda data: response if b"apiKey=k-123" in data else None) as source:
            assert not send(login(f"http://127.0.0.1:{source.port}"), Message("import", "x"))
            assert "307" in notify._last.reason
        assert not other.requests


def test_an_unencrypted_remote_server_is_refused_before_sending(srv):
    assert not send(login("http://192.0.2.1:4533"), Message("import", "x"))
    assert "https://" in notify._last.reason
    assert not srv.requests


def test_a_server_under_a_path_keeps_it(srv):
    srv.reply("POST", "/music/rest/", 200, OK)
    assert send(login(srv.url + "/music/"), Message("import", "x"))
    assert srv.last.path == "/music/rest/startScan.view"


@pytest.mark.parametrize("event", ["grab", "failure", "bad-dump", "update"])
def test_events_that_change_no_files_make_no_request(srv, event):
    assert send(login(srv.url), Message(event, "x"))
    assert srv.requests == []


@pytest.mark.parametrize("cfg,words", [
    ({"key": "k-123"}, "needs its URL"),
    ({"url": "URL", "password": "x"}, "enter an OpenSubsonic API key"),
])
def test_missing_settings_are_named_before_anything_is_sent(srv, cfg, words):
    cfg = {k: srv.url if v == "URL" else v for k, v in cfg.items()}
    assert not send(cfg, Message("import", "x"))
    assert srv.requests == []
    assert words in notify._last.reason


def test_a_non_http_url_is_refused(srv):
    assert not send(login("ftp://music.local"), Message("import", "x"))
    assert srv.requests == []
    assert "HTTPS" in notify._last.reason


def test_a_refused_key_is_caught_in_the_body(srv):
    srv.reply("POST", "/rest/", 200, failed(44, "The API key is not valid"))
    assert not send(login(srv.url), Message("import", "x"))
    assert notify._last.reason == "the server refused startScan (error 44): The API key is not valid"


def test_an_account_that_may_not_scan_is_told_to_use_an_admin(srv):
    srv.reply("POST", "/rest/", 200, failed(50, "User not authorized for the given operation"))
    assert not send(login(srv.url), Message("import", "x"))
    assert "error 50" in notify._last.reason and "admin account" in notify._last.reason


def test_a_server_too_old_for_startscan_is_explained(srv):
    srv.reply("POST", "/rest/", 200, failed(30, "Incompatible Subsonic REST protocol version."))
    assert not send(login(srv.url), Message("import", "x"))
    assert "1.15.0" in notify._last.reason and "update the server" in notify._last.reason


def test_something_that_is_not_subsonic_is_explained(srv):
    srv.reply("POST", "/rest/", 200, "<html>Welcome to nginx</html>")
    assert not send(login(srv.url), Message("import", "x"))
    assert "not a Subsonic API response" in notify._last.reason


def test_a_server_error_reports_the_http_status(srv):
    srv.reply("POST", "/rest/", 502, "Bad Gateway")
    assert not send(login(srv.url), Message("import", "x"))
    assert "HTTP 502" in notify._last.reason


def test_the_test_button_pings_without_scanning(srv):
    ok, detail = check(login(srv.url))
    assert ok, detail
    assert [hit.path for hit in srv.requests] == ["/rest/ping.view"]
    assert detail.startswith("Connected to navidrome 0.65.0 (Subsonic API 1.16.1) with the API key.")


def test_the_test_button_with_an_api_key(srv):
    ok, detail = check({"url": srv.url, "key": "k-123"})
    assert ok and "with the API key" in detail
    assert parse_qs(srv.last.body.decode())["apiKey"] == ["k-123"]
    assert srv.last.query == {}


def test_the_test_button_reports_a_refused_login(srv):
    srv.reply("POST", "/rest/", 200, failed(44, "The API key is not valid"))
    ok, detail = check(login(srv.url))
    assert not ok
    assert detail == "The server refused ping (error 44): The API key is not valid."


def test_the_test_button_names_a_missing_key(srv):
    ok, detail = check({"url": srv.url, "user": "alice"})
    assert not ok and detail == "Enter an OpenSubsonic API key."
    assert srv.requests == []


def test_a_down_server_fails_without_raising():
    assert not send(login("http://127.0.0.1:9"), Message("import", "x"))
    assert "could not reach" in notify._last.reason
    ok, detail = check(login("http://127.0.0.1:9"))
    assert not ok and detail.startswith("The music server did not answer: could not reach")
