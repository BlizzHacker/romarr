"""Pushbullet connector: the request Pushbullet's API receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import pushbullet
from romarr.notify import Message

SEND = pushbullet.CONNECTORS[0].send


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(pushbullet, "API", server.url)
        yield server


def cfg(**kw):
    return {"type": "pushbullet", "name": "Pushbullet", "token": "o.abc123", **kw}


def test_a_message_with_a_link_is_a_link_push_to_every_device(srv):
    srv.reply("POST", "/v2/pushes", 200, {"iden": "ujz", "active": True})
    msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                  reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
    assert SEND(cfg(), msg)
    hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/v2/pushes")
    assert hit.header("Access-Token") == "o.abc123"
    assert hit.header("Content-Type") == "application/json"
    push = hit.json
    assert push["type"] == "link"
    assert push["url"] == "https://r.example/#queue"
    assert push["title"] == "Grabbed Chrono Trigger (USA)"
    assert push["body"] == "Super Nintendo\n+50 verified good dump [!]"
    assert len(push["guid"]) == 32
    assert "device_iden" not in push and "channel_tag" not in push


def test_without_a_link_it_is_a_note_and_every_push_has_its_own_guid(srv):
    SEND(cfg(), Message("import", "Imported Metroid", body="NES"))
    SEND(cfg(), Message("import", "Imported Zelda"))
    first, second = (hit.json for hit in srv.requests)
    assert first["type"] == "note" and "url" not in first
    assert "body" not in second
    assert first["guid"] != second["guid"]


def test_a_device_or_a_channel_is_the_one_target(srv):
    SEND(cfg(device="ujpah72o0sjAoRtnM0jc"), Message("grab", "x"))
    SEND(cfg(channel="romarr-news"), Message("grab", "x"))
    assert srv.requests[0].json["device_iden"] == "ujpah72o0sjAoRtnM0jc"
    assert srv.requests[1].json["channel_tag"] == "romarr-news"
    assert "channel_tag" not in srv.requests[0].json


def test_both_targets_at_once_are_refused_before_sending(srv):
    assert not SEND(cfg(device="a", channel="b"), Message("grab", "x"))
    assert "not both" in notify._last.reason
    assert srv.requests == []


def test_a_missing_token_is_named():
    assert not SEND(cfg(token=" "), Message("grab", "x"))
    assert "access token" in notify._last.reason


def test_a_refused_token_reports_pushbullets_own_message(srv):
    srv.reply("POST", "/v2/pushes", 401,
              {"error": {"code": "invalid_access_token", "type": "invalid_request",
                         "message": "Access token is missing or invalid.",
                         "cat": "~(=^‥^)"}})
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason
    assert "Access token is missing or invalid." in notify._last.reason
    assert "cat" not in notify._last.reason
    assert notify._last.status == 401


def test_a_server_error_without_a_body_still_names_the_status(srv):
    srv.reply("POST", "/v2/pushes", 503, "upstream down")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 503" in notify._last.reason


def test_the_api_is_https_and_a_down_api_does_not_raise(monkeypatch):
    assert pushbullet.API.startswith("https://")
    monkeypatch.setattr(pushbullet, "API", "http://127.0.0.1:9")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
