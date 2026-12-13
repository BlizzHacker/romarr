"""LINE connector: the push request the Messaging API receives."""

from __future__ import annotations

import uuid

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import line
from romarr.notify import Message

SEND = line.CONNECTORS[0].send
USER = "U4af4980629be9e3ec6d6f4c1e4c3a2b5"


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(line, "API", server.url)
        server.reply("POST", "/v2/bot/message/push", 200,
                     {"sentMessages": [{"id": "461230966842064897", "quoteToken": "q"}]})
        yield server


def cfg(**kw):
    return {"type": "line", "name": "LINE", "token": "chan-token", "to": USER, **kw}


def test_pushes_one_text_message_with_a_bearer_token_and_retry_key(srv):
    msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                  reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
    assert SEND(cfg(), msg)
    hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/v2/bot/message/push")
    assert hit.header("Authorization") == "Bearer chan-token"
    assert hit.header("Content-Type") == "application/json"
    assert uuid.UUID(hit.header("X-Line-Retry-Key"))
    assert hit.json == {"to": USER, "messages": [{
        "type": "text",
        "text": "Grabbed Chrono Trigger (USA)\nSuper Nintendo\n"
                "+50 verified good dump [!]\nhttps://r.example/#queue"}]}


def test_every_push_has_its_own_retry_key_and_groups_are_accepted(srv):
    SEND(cfg(), Message("grab", "a"))
    SEND(cfg(to="C" + "0" * 32), Message("grab", "b"))
    first, second = srv.requests
    assert first.header("X-Line-Retry-Key") != second.header("X-Line-Retry-Key")
    assert second.json["to"] == "C" + "0" * 32


def test_text_is_cut_at_5000_utf16_units_without_splitting_an_emoji(srv):
    SEND(cfg(), Message("failure", "Failed", body="🎮" * 3000))
    text = srv.last.json["messages"][0]["text"]
    assert len(text.encode("utf-16-le")) // 2 <= line.TEXT_UNITS
    assert text.endswith("…") and "�" not in text


def test_a_line_id_or_name_is_refused_with_where_to_find_the_real_id(srv):
    for to in ("@romarr", "U123", "romarr-user", "X" + "0" * 32):
        assert not SEND(cfg(to=to), Message("grab", "x"))
        assert "not the LINE ID" in notify._last.reason
    assert srv.requests == []


def test_missing_fields_are_named():
    assert not SEND(cfg(token=""), Message("grab", "x"))
    assert "Channel Access Token" in notify._last.reason
    assert not SEND(cfg(to=""), Message("grab", "x"))
    assert "Send To" in notify._last.reason


def test_lines_error_message_and_status_reach_the_reason(srv):
    srv.reply("POST", "/v2/bot/message/push", 400,
              {"message": "Failed to send messages", "details": []})
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 400" in notify._last.reason and "Failed to send messages" in notify._last.reason


def test_the_monthly_limit_is_reported(srv):
    srv.reply("POST", "/v2/bot/message/push", 429, {"message": "You have reached your monthly limit."})
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 429" in notify._last.reason and "monthly limit" in notify._last.reason


def test_the_api_is_https_and_a_down_api_does_not_raise(monkeypatch):
    assert line.API == "https://api.line.me"
    monkeypatch.setattr(line, "API", "http://127.0.0.1:9")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
