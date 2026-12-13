"""Emby and Jellyfin connectors: the requests each server receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import emby_jellyfin
from romarr.notify import Message

KINDS = {c.type: c for c in emby_jellyfin.CONNECTORS}
EMBY, JELLYFIN = KINDS["emby"], KINDS["jellyfin"]

FOLDERS = [
    {"Name": "Movies", "ItemId": "f00d", "CollectionType": "movies", "Locations": ["/media/movies"]},
    {"Name": "Game Soundtracks", "ItemId": "abc123", "CollectionType": "music",
     "Locations": ["/media/ost"]},
]
INFO = {"ServerName": "Basement", "Version": "10.10.3", "Id": "x"}
REFRESH_QUERY = {"Recursive": "true", "ImageRefreshMode": "Default",
                 "MetadataRefreshMode": "Default", "ReplaceAllImages": "false",
                 "ReplaceAllMetadata": "false"}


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


def cfg(kind, url, **kw):
    """A saved connection of `kind` pointing at `url`."""
    return {"type": kind, "name": kind.title(), "url": url, "key": f"{kind}-key", **kw}


def calls(srv: CaptureServer) -> list[tuple[str, str]]:
    """Method and path of every request, in order."""
    return [(hit.method, hit.path) for hit in srv.requests]


def test_jellyfin_scans_everything_with_the_recommended_authorization_header(srv):
    srv.reply("POST", "/Library/Refresh", 204, "")
    assert JELLYFIN.send(cfg("jellyfin", srv.url), Message("import", "Imported x"))
    hit = srv.last
    assert (hit.method, hit.path, hit.query) == ("POST", "/Library/Refresh", {})
    assert hit.header("Authorization") == 'MediaBrowser Token="jellyfin-key"'
    assert hit.header("X-Emby-Token") == ""   # deprecated, off by default since Jellyfin 12
    assert hit.body == b""


def test_emby_scans_everything_under_the_emby_prefix_with_its_token_header(srv):
    assert EMBY.send(cfg("emby", srv.url), Message("upgrade", "Upgraded x"))
    hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/emby/Library/Refresh")
    assert hit.header("X-Emby-Token") == "emby-key"
    assert hit.header("Authorization") == ""


def test_an_emby_url_that_already_ends_in_emby_is_not_doubled(srv):
    assert EMBY.send(cfg("emby", srv.url + "/emby/"), Message("import", "x"))
    assert calls(srv) == [("POST", "/emby/Library/Refresh")]


def test_jellyfin_scans_only_the_chosen_library(srv):
    srv.reply("GET", "/Library/VirtualFolders", 200, FOLDERS)
    srv.reply("POST", "/Items/", 204, "")
    assert JELLYFIN.send(cfg("jellyfin", srv.url, library="game soundtracks"),
                         Message("import", "x"))
    assert calls(srv) == [("GET", "/Library/VirtualFolders"),
                          ("POST", "/Items/abc123/Refresh")]
    assert srv.last.query == REFRESH_QUERY
    assert all(h.header("Authorization") == 'MediaBrowser Token="jellyfin-key"'
               for h in srv.requests)


def test_emby_lists_libraries_with_the_query_endpoint(srv):
    srv.reply("GET", "/emby/Library/VirtualFolders/Query", 200,
              {"Items": FOLDERS, "TotalRecordCount": 2})
    assert EMBY.send(cfg("emby", srv.url, library="Movies, abc123"), Message("import", "x"))
    assert calls(srv) == [("GET", "/emby/Library/VirtualFolders/Query"),
                          ("POST", "/emby/Items/f00d/Refresh"),
                          ("POST", "/emby/Items/abc123/Refresh")]
    assert srv.last.query == REFRESH_QUERY
    assert srv.last.header("X-Emby-Token") == "emby-key"


def test_an_older_emby_without_the_query_endpoint_is_asked_the_old_way(srv):
    srv.reply("GET", "/emby/Library/VirtualFolders", 200, FOLDERS)
    srv.reply("GET", "/emby/Library/VirtualFolders/Query", 404, "Not found")
    assert EMBY.send(cfg("emby", srv.url, library="Movies"), Message("import", "x"))
    assert calls(srv) == [("GET", "/emby/Library/VirtualFolders/Query"),
                          ("GET", "/emby/Library/VirtualFolders"),
                          ("POST", "/emby/Items/f00d/Refresh")]


@pytest.mark.parametrize("kind", ["emby", "jellyfin"])
def test_an_unknown_library_names_the_real_ones_and_scans_nothing(srv, kind):
    srv.reply("GET", "/", 200, FOLDERS)
    assert not KINDS[kind].send(cfg(kind, srv.url, library="Soundtracks"),
                                Message("import", "x"))
    assert all(hit.method == "GET" for hit in srv.requests)
    assert "'Soundtracks'" in notify._last.reason
    assert "Game Soundtracks" in notify._last.reason


@pytest.mark.parametrize("kind", ["emby", "jellyfin"])
@pytest.mark.parametrize("event", ["grab", "failure", "bad-dump", "update"])
def test_events_that_change_no_files_make_no_request(srv, kind, event):
    assert KINDS[kind].send(cfg(kind, srv.url), Message(event, "Grabbed x"))
    assert srv.requests == []


@pytest.mark.parametrize("kind", ["emby", "jellyfin"])
def test_a_missing_key_is_named_before_anything_is_sent(srv, kind):
    assert not KINDS[kind].send({"type": kind, "url": srv.url}, Message("import", "x"))
    assert srv.requests == []
    assert "API key" in notify._last.reason


@pytest.mark.parametrize("kind", ["emby", "jellyfin"])
def test_a_non_http_url_is_refused(kind):
    assert not KINDS[kind].send(cfg(kind, "ftp://media.local"), Message("import", "x"))
    assert "http://" in notify._last.reason


def test_a_server_error_reports_the_http_status(srv):
    srv.reply("POST", "/Library/Refresh", 500, {"message": "scan already running"})
    assert not JELLYFIN.send(cfg("jellyfin", srv.url), Message("import", "x"))
    assert "HTTP 500" in notify._last.reason
    assert "scan already running" in notify._last.reason


@pytest.mark.parametrize("kind", ["emby", "jellyfin"])
def test_a_refused_key_says_what_to_fix(srv, kind):
    srv.reply("*", "/", 401, "")
    assert not KINDS[kind].send(cfg(kind, srv.url), Message("import", "x"))
    assert "refused the API key" in notify._last.reason
    assert "HTTP 401" in notify._last.reason


def test_a_failed_library_scan_reports_the_status(srv):
    srv.reply("GET", "/Library/VirtualFolders", 200, FOLDERS)
    srv.reply("POST", "/Items/", 403, "")
    assert not JELLYFIN.send(cfg("jellyfin", srv.url, library="Movies"), Message("import", "x"))
    assert "HTTP 403" in notify._last.reason


def test_a_key_cannot_break_out_of_the_authorization_header(srv):
    assert JELLYFIN.send(cfg("jellyfin", srv.url, key='abc", Client="evil'),
                         Message("import", "x"))
    assert srv.last.header("Authorization") == 'MediaBrowser Token="abc%22%2C%20Client%3D%22evil"'


@pytest.mark.parametrize("kind,prefix", [("emby", "/emby"), ("jellyfin", "")])
def test_the_test_button_reads_system_info_without_scanning(srv, kind, prefix):
    srv.reply("GET", f"{prefix}/System/Info", 200, INFO)
    ok, detail = KINDS[kind].test(cfg(kind, srv.url))
    assert ok, detail
    assert "Basement" in detail and "10.10.3" in detail and "every library" in detail
    assert calls(srv) == [("GET", f"{prefix}/System/Info")]


def test_the_test_button_checks_the_chosen_libraries(srv):
    srv.reply("GET", "/Library/VirtualFolders", 200, FOLDERS)
    srv.reply("GET", "/System/Info", 200, INFO)
    ok, detail = JELLYFIN.test(cfg("jellyfin", srv.url, library="Game Soundtracks"))
    assert ok and "Game Soundtracks" in detail
    assert calls(srv) == [("GET", "/System/Info"), ("GET", "/Library/VirtualFolders")]

    srv.requests.clear()
    ok, detail = JELLYFIN.test(cfg("jellyfin", srv.url, library="Nope"))
    assert not ok and "'Nope'" in detail and "Movies" in detail
    assert all(hit.method == "GET" for hit in srv.requests)


def test_the_test_button_explains_a_404(srv):
    srv.reply("GET", "/", 404, "Not found")
    ok, detail = EMBY.test(cfg("emby", srv.url))
    assert not ok and "HTTP 404" in detail and "Emby" in detail


def test_the_test_button_reports_a_refused_key(srv):
    srv.reply("GET", "/System/Info", 401, "")
    ok, detail = JELLYFIN.test(cfg("jellyfin", srv.url))
    assert not ok and "HTTP 401" in detail and "API key" in detail


def test_a_down_server_fails_without_raising():
    assert not EMBY.send(cfg("emby", "http://127.0.0.1:9"), Message("import", "x"))
    assert "could not reach" in notify._last.reason
