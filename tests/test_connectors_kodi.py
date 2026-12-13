"""Kodi connector: the JSON-RPC calls Kodi receives."""

from __future__ import annotations

import base64

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import kodi
from romarr.notify import Message

send = kodi.CONNECTORS[0].send
check = kodi.CONNECTORS[0].test

OK = {"jsonrpc": "2.0", "id": "romarr", "result": "OK"}
PONG = {"jsonrpc": "2.0", "id": "romarr", "result": "pong"}


@pytest.fixture(scope="module")
def server():
    """One local server for the module; starting one per test costs half a second."""
    with CaptureServer() as srv:
        yield srv


@pytest.fixture
def srv(server):
    """The module's server answering every call like Kodi does."""
    server.requests.clear()
    server.routes.clear()
    server.reply("POST", "/jsonrpc", 200, OK)
    return server


def methods(srv: CaptureServer) -> list[str]:
    """The JSON-RPC method of every request, in order."""
    return [hit.json["method"] for hit in srv.requests]


class _PerMethod(list):
    """Routes chosen by the JSON-RPC method of the request being answered."""

    def __init__(self, srv: CaptureServer, answers: dict) -> None:
        super().__init__()
        self.srv, self.answers = srv, answers

    def __iter__(self):
        status, body = self.answers.get(self.srv.requests[-1].json["method"], (200, OK))
        return iter(CaptureServer().reply("*", "/", status, body).routes)


def test_an_import_becomes_a_notification(srv):
    message = Message("import", "Imported Chrono Trigger (USA)", body="SNES · 4 MB",
                      reasons=("+40 verified dump",))
    assert send({"url": srv.url}, message)
    hit = srv.last
    assert (hit.method, hit.path, hit.query) == ("POST", "/jsonrpc", {})
    assert hit.header("Content-Type") == "application/json"
    assert hit.header("Authorization") == ""
    assert hit.json == {
        "jsonrpc": "2.0", "id": "romarr", "method": "GUI.ShowNotification",
        "params": {"title": "ROMarr: Imported Chrono Trigger (USA)",
                   "message": "SNES · 4 MB · +40 verified dump", "image": "info"}}


@pytest.mark.parametrize("event,image", [("failure", "error"), ("bad-dump", "warning"),
                                         ("grab", "info"), ("update", "info")])
def test_the_icon_follows_the_event(srv, event, image):
    assert send({"url": srv.url, "scan": "both"}, Message(event, "Something happened"))
    assert srv.last.json["params"]["image"] == image


@pytest.mark.parametrize("event", ["grab", "failure", "bad-dump", "update"])
def test_events_that_change_no_files_never_scan(srv, event):
    assert send({"url": srv.url, "scan": "both"}, Message(event, "x"))
    assert methods(srv) == ["GUI.ShowNotification"]


@pytest.mark.parametrize("scan,calls", [
    ("", []), ("none", []), ("video", ["VideoLibrary.Scan"]),
    ("Audio", ["AudioLibrary.Scan"]), ("both", ["VideoLibrary.Scan", "AudioLibrary.Scan"]),
])
def test_import_and_upgrade_run_the_chosen_scans(srv, scan, calls):
    for event in ("import", "upgrade"):
        srv.requests.clear()
        assert send({"url": srv.url, "scan": scan}, Message(event, "x"))
        assert methods(srv) == ["GUI.ShowNotification", *calls]
    for hit in srv.requests[1:]:
        assert hit.json == {"jsonrpc": "2.0", "id": "romarr", "method": hit.json["method"]}


def test_basic_auth_is_sent_when_kodi_has_a_password(srv):
    assert send({"url": srv.url, "user": "kodi", "password": "pa:ss wörd"}, Message("import", "x"))
    expected = base64.b64encode("kodi:pa:ss wörd".encode()).decode()
    assert srv.last.header("Authorization") == f"Basic {expected}"


def test_a_url_ending_in_jsonrpc_is_not_doubled(srv):
    assert send({"url": srv.url + "/jsonrpc/"}, Message("import", "x"))
    assert srv.last.path == "/jsonrpc"


def test_formatting_codes_are_shown_not_obeyed(srv):
    message = Message("import", "Zelda [!] [b1] [B]Gold[/B] [COLOR red]x[/COLOR]",
                      body="line one\nline two [CR] [I]tilted[/I] [T+Eng]")
    assert send({"url": srv.url}, message)
    params = srv.last.json["params"]
    assert params["title"] == "ROMarr: Zelda [!] [b1] (B)Gold(/B) (COLOR red)x(/COLOR)"
    assert params["message"] == "line one line two (CR) (I)tilted(/I) [T+Eng]"


def test_long_text_is_cut_to_fit_the_popup(srv):
    message = Message("import", "T" * 300, body="b" * 400, reasons=("r" * 50,))
    assert send({"url": srv.url}, message)
    params = srv.last.json["params"]
    assert len(params["title"]) == kodi.MAX_TITLE and params["title"].endswith("…")
    assert params["title"].startswith("ROMarr: TTT")
    assert len(params["message"]) == kodi.MAX_TEXT and params["message"].endswith("…")


def test_titles_already_naming_romarr_are_not_prefixed_and_empty_text_is_filled(srv):
    assert send({"url": srv.url}, Message("update", "ROMarr 2.1 is available"))
    params = srv.last.json["params"]
    assert params["title"] == "ROMarr 2.1 is available"
    assert params["message"] == "ROMarr"


def test_missing_url_is_named_and_nothing_is_sent(srv):
    assert not send({"user": "kodi"}, Message("import", "x"))
    assert srv.requests == []
    assert "web server URL" in notify._last.reason


def test_a_non_http_url_is_refused(srv):
    assert not send({"url": "file:///etc/passwd"}, Message("import", "x"))
    assert srv.requests == []
    assert "http://" in notify._last.reason


def test_an_unknown_scan_choice_is_refused_before_anything_is_sent(srv):
    assert not send({"url": srv.url, "scan": "music"}, Message("import", "x"))
    assert srv.requests == []
    assert "none, video, audio or both" in notify._last.reason


def test_a_wrong_password_says_where_to_find_the_right_one(srv):
    srv.reply("POST", "/jsonrpc", 401, "Unauthorized")
    assert not send({"url": srv.url, "user": "kodi", "password": "nope"}, Message("import", "x"))
    assert "HTTP 401" in notify._last.reason
    assert "Settings > Services > Control" in notify._last.reason


def test_a_server_error_reports_the_http_status(srv):
    srv.reply("POST", "/jsonrpc", 500, "boom")
    assert not send({"url": srv.url}, Message("import", "x"))
    assert "HTTP 500" in notify._last.reason


def test_a_json_rpc_error_is_reported_and_stops_before_any_scan(srv):
    srv.reply("POST", "/jsonrpc", 200, {"jsonrpc": "2.0", "id": "romarr",
                                         "error": {"code": -32602, "message": "Invalid params."}})
    assert not send({"url": srv.url, "scan": "both"}, Message("import", "x"))
    assert methods(srv) == ["GUI.ShowNotification"]
    assert notify._last.reason == "Kodi refused GUI.ShowNotification: error -32602 — Invalid params."


def test_a_failed_scan_is_reported(srv, monkeypatch):
    refused = {"jsonrpc": "2.0", "id": "romarr",
               "error": {"code": -32100, "message": "Failed to execute method."}}
    monkeypatch.setattr(srv, "routes", _PerMethod(srv, {"VideoLibrary.Scan": (200, refused)}))
    assert not send({"url": srv.url, "scan": "both"}, Message("import", "x"))
    assert methods(srv) == ["GUI.ShowNotification", "VideoLibrary.Scan"]
    assert "VideoLibrary.Scan" in notify._last.reason and "-32100" in notify._last.reason


def test_something_that_is_not_kodi_is_explained(srv):
    srv.reply("POST", "/jsonrpc", 200, "<html>router login</html>")
    assert not send({"url": srv.url}, Message("import", "x"))
    assert "not Kodi JSON-RPC" in notify._last.reason


def test_the_test_button_pings_and_shows_a_notification_without_scanning(srv, monkeypatch):
    monkeypatch.setattr(srv, "routes", _PerMethod(srv, {"JSONRPC.Ping": (200, PONG)}))
    ok, detail = check({"url": srv.url, "scan": "both"})
    assert ok, detail
    assert methods(srv) == ["JSONRPC.Ping", "GUI.ShowNotification"]
    assert srv.requests[0].json == {"jsonrpc": "2.0", "id": "romarr", "method": "JSONRPC.Ping"}
    assert srv.last.json["params"]["title"] == "ROMarr test notification"
    assert "video and music libraries" in detail


def test_the_test_button_says_when_no_scan_is_set(srv):
    ok, detail = check({"url": srv.url})
    assert ok and "notifications only" in detail


def test_the_test_button_reports_a_refused_password(srv):
    srv.reply("POST", "/jsonrpc", 401, "")
    ok, detail = check({"url": srv.url})
    assert not ok
    assert detail.startswith("Kodi refused the username or password (HTTP 401)")
    assert methods(srv) == ["JSONRPC.Ping"]


def test_the_test_button_explains_a_server_that_is_not_kodi(srv):
    srv.reply("POST", "/jsonrpc", 200, "<html>router login</html>")
    ok, detail = check({"url": srv.url})
    assert not ok and detail.startswith("The answer was not Kodi JSON-RPC")


def test_the_test_button_reports_an_unreachable_kodi():
    ok, detail = check({"url": "http://127.0.0.1:9"})
    assert not ok and detail.startswith("Kodi did not answer: could not reach")


def test_the_test_button_names_a_missing_url():
    ok, detail = check({})
    assert not ok and detail == "Kodi needs its web server URL."


def test_a_down_kodi_fails_without_raising():
    assert not send({"url": "http://127.0.0.1:9"}, Message("import", "x"))
    assert "could not reach" in notify._last.reason
