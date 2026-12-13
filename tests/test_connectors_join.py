"""Join connector: the push link Join's API receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import join
from romarr.notify import Message

SEND = join.CONNECTORS[0].send
PATH = "/_ah/api/messaging/v1/sendPush"


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(join, "API", server.url + "/_ah/api/messaging/v1")
        server.reply("GET", PATH, 200, {"success": True})
        yield server


def cfg(**kw):
    return {"type": "join", "name": "Join", "key": "a1b2c3d4e5", **kw}


def test_sends_a_titled_push_to_every_device_in_the_query_string(srv):
    msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                  reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
    assert SEND(cfg(), msg)
    hit = srv.last
    assert (hit.method, hit.path, hit.body) == ("GET", PATH, b"")
    assert hit.query == {"apikey": "a1b2c3d4e5", "deviceId": "group.all",
                         "title": "Grabbed Chrono Trigger (USA)",
                         "text": "Super Nintendo\n+50 verified good dump [!]",
                         "url": "https://r.example/#queue"}


def test_one_device_is_device_id_and_several_are_device_ids(srv):
    SEND(cfg(device="abc123"), Message("grab", "x"))
    SEND(cfg(device="abc123, def456 ,group.phone"), Message("grab", "x"))
    one, several = (hit.query for hit in srv.requests)
    assert one["deviceId"] == "abc123" and "deviceIds" not in one
    assert several["deviceIds"] == "abc123,def456,group.phone" and "deviceId" not in several


def test_reserved_characters_survive_and_the_text_is_kept_short(srv):
    SEND(cfg(), Message("import", "Imported Sonic & Knuckles + 100% #1", body="y" * 5000))
    query = srv.last.query
    assert query["title"] == "Imported Sonic & Knuckles + 100% #1"
    assert len(query["text"]) == join.TEXT_CHARS and query["text"].endswith("…")


def test_a_message_without_a_body_uses_the_title_as_text(srv):
    SEND(cfg(), Message("update", "ROMarr 2.0 is available"))
    assert srv.last.query["text"] == "ROMarr 2.0 is available"


def test_a_refusal_inside_a_200_answer_is_a_failure_with_joins_reason(srv):
    srv.reply("GET", PATH, 200, {"success": False, "errorMessage": "No device to send message to",
                                 "userAuthError": False})
    assert not SEND(cfg(device="nope"), Message("grab", "x"))
    assert "No device to send message to" in notify._last.reason


def test_a_server_error_names_the_status(srv):
    srv.reply("GET", PATH, 500, {"error": {"message": "backend error"}})
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 500" in notify._last.reason


def test_a_missing_key_is_named(srv):
    assert not SEND(cfg(key=""), Message("grab", "x"))
    assert "API key" in notify._last.reason
    assert srv.requests == []


def test_the_api_is_https_and_a_down_api_does_not_raise(monkeypatch):
    assert join.API.startswith("https://")
    monkeypatch.setattr(join, "API", "http://127.0.0.1:9")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
