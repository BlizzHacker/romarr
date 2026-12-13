"""Plex connector: the requests a Plex Media Server receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import plex
from romarr.notify import Message

SEND = plex.CONNECTORS[0].send
TEST = plex.CONNECTORS[0].test

ROOT = {"MediaContainer": {"friendlyName": "Living Room", "version": "1.41.3.9314",
                           "machineIdentifier": "abc"}}
SECTIONS = {"MediaContainer": {"size": 3, "title1": "Plex Library", "Directory": [
    {"key": "1", "title": "Movies", "type": "movie"},
    {"key": "4", "title": "Game Soundtracks", "type": "artist"},
    {"key": "7", "title": "Trailers", "type": "movie"},
]}}


@pytest.fixture(scope="module")
def server():
    """One local server for the module; starting one per test costs half a second."""
    with CaptureServer() as srv:
        yield srv


@pytest.fixture
def srv(server):
    """The module's server with no recorded requests and no routes."""
    server.requests.clear()
    server.routes.clear()
    return server


def cfg(url, **kw):
    """A saved Plex connection pointing at `url`."""
    return {"type": "plex", "name": "Plex", "url": url, "token": "plex-token", **kw}


def plex_routes(srv: CaptureServer) -> CaptureServer:
    """Answer like a Plex server: root, the section list and every refresh."""
    srv.reply("GET", "/", 200, ROOT)
    srv.reply("GET", "/library/sections", 200, SECTIONS)
    srv.reply("*", "/library/sections/", 200, "")
    return srv


def calls(srv: CaptureServer) -> list[tuple[str, str]]:
    """Method and path of every request, in order."""
    return [(hit.method, hit.path) for hit in srv.requests]


def test_an_import_refreshes_every_section_when_none_is_chosen(srv):
    plex_routes(srv)
    assert SEND(cfg(srv.url), Message("import", "Imported Chrono Trigger (USA)"))
    assert calls(srv) == [("GET", "/library/sections"),
                          ("GET", "/library/sections/1/refresh"),
                          ("GET", "/library/sections/4/refresh"),
                          ("GET", "/library/sections/7/refresh")]
    for hit in srv.requests:
        assert hit.header("X-Plex-Token") == "plex-token"
        assert hit.header("X-Plex-Product") == "ROMarr"
        assert hit.header("X-Plex-Client-Identifier") == "romarr"
        assert hit.header("Accept") == "application/json"
        assert hit.query == {}            # the token travels in a header, not the URL
        assert hit.body == b""


def test_sections_are_chosen_by_title_or_number(srv):
    plex_routes(srv)
    assert SEND(cfg(srv.url, section="game soundtracks, 7, Game Soundtracks"),
                Message("upgrade", "Upgraded Chrono Trigger (USA)"))
    assert calls(srv) == [("GET", "/library/sections"),
                          ("GET", "/library/sections/4/refresh"),
                          ("GET", "/library/sections/7/refresh")]


def test_an_unknown_section_names_the_real_ones_and_refreshes_nothing(srv):
    plex_routes(srv)
    assert not SEND(cfg(srv.url, section="Soundtracks"), Message("import", "x"))
    assert calls(srv) == [("GET", "/library/sections")]
    assert "'Soundtracks'" in notify._last.reason
    assert "Game Soundtracks" in notify._last.reason


@pytest.mark.parametrize("event", ["grab", "failure", "bad-dump", "update"])
def test_events_that_change_no_files_make_no_request(srv, event):
    plex_routes(srv)
    assert SEND(cfg(srv.url), Message(event, "Grabbed Chrono Trigger (USA)"))
    assert srv.requests == []


def test_a_missing_token_is_named_before_anything_is_sent(srv):
    assert not SEND({"type": "plex", "url": srv.url}, Message("import", "x"))
    assert srv.requests == []
    assert "X-Plex-Token" in notify._last.reason


def test_a_non_http_url_is_refused():
    assert not SEND(cfg("file:///etc/passwd"), Message("import", "x"))
    assert "http://" in notify._last.reason


def test_a_server_error_reports_the_http_status(srv):
    srv.reply("GET", "/library/sections", 500, {"error": "database locked"})
    assert not SEND(cfg(srv.url), Message("import", "x"))
    assert "HTTP 500" in notify._last.reason
    assert notify._last.status == 500


def test_a_refused_token_says_what_to_fix(srv):
    srv.reply("GET", "/library/sections", 401,
              "<html><body><h1>401 Unauthorized</h1></body></html>")
    assert not SEND(cfg(srv.url), Message("import", "x"))
    assert "HTTP 401" in notify._last.reason
    assert "X-Plex-Token" in notify._last.reason
    assert "<html>" not in notify._last.reason


def test_a_server_that_refuses_get_is_asked_with_post(srv):
    plex_routes(srv)
    srv.reply("GET", "/library/sections/4/refresh", 405, "")
    assert SEND(cfg(srv.url, section="4"), Message("import", "x"))
    assert calls(srv) == [("GET", "/library/sections"),
                          ("GET", "/library/sections/4/refresh"),
                          ("POST", "/library/sections/4/refresh")]


def test_a_failed_refresh_reports_the_status(srv):
    plex_routes(srv)
    srv.reply("*", "/library/sections/4/refresh", 503, "busy")
    assert not SEND(cfg(srv.url, section="4"), Message("import", "x"))
    assert "HTTP 503" in notify._last.reason


def test_an_answer_that_is_not_plex_is_explained(srv):
    srv.reply("GET", "/library/sections", 200, "<html>router login</html>")
    assert not SEND(cfg(srv.url), Message("import", "x"))
    assert "32400" in notify._last.reason


def test_the_test_button_reads_the_server_without_scanning(srv):
    plex_routes(srv)
    ok, detail = TEST(cfg(srv.url, section="Game Soundtracks"))
    assert ok, detail
    assert "Living Room" in detail and "1.41.3.9314" in detail
    assert "Game Soundtracks" in detail
    assert calls(srv) == [("GET", "/"), ("GET", "/library/sections")]
    assert not any("refresh" in hit.path for hit in srv.requests)


def test_the_test_button_counts_every_section_when_none_is_chosen(srv):
    plex_routes(srv)
    ok, detail = TEST(cfg(srv.url))
    assert ok and "all 3 sections" in detail


def test_the_test_button_reports_an_unknown_section(srv):
    plex_routes(srv)
    ok, detail = TEST(cfg(srv.url, section="Nope"))
    assert not ok
    assert "'Nope'" in detail and "Movies" in detail


def test_the_test_button_reports_a_refused_token(srv):
    srv.reply("GET", "/", 401, "Unauthorized")
    ok, detail = TEST(cfg(srv.url))
    assert not ok and "HTTP 401" in detail and "X-Plex-Token" in detail


def test_the_test_button_names_a_missing_field():
    ok, detail = TEST({"type": "plex", "token": "t"})
    assert not ok and "server URL" in detail


def test_a_down_server_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9"), Message("import", "x"))
    assert "could not reach" in notify._last.reason
