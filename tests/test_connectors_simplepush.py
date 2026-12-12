"""Simplepush connector: the current API with a token, the legacy API with a key."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import simplepush
from romarr.notify import Message

SEND = simplepush.CONNECTORS[0].send
GRAB = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
               reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(simplepush, "API", server.url + "/v1")
        monkeypatch.setattr(simplepush, "LEGACY_API", server.url + "/legacy")
        server.reply("POST", "/v1/notifications", 200, {})
        server.reply("POST", "/legacy/send", 200, {"status": "OK"})
        yield server


def cfg(**kw):
    return {"type": "simplepush", "name": "Simplepush", **kw}


def test_a_token_uses_the_current_api_with_title_and_content(srv):
    assert SEND(cfg(token="sp_tok"), GRAB)
    hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/v1/notifications/json")
    assert hit.header("API-Token") == "sp_tok"
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {"title": "Grabbed Chrono Trigger (USA)",
                        "content": "Super Nintendo\n+50 verified good dump [!]"}


def test_a_token_and_a_key_send_to_that_topic(srv):
    assert SEND(cfg(token="sp_tok", key="HuxgBB", event="ignored"), GRAB)
    body = srv.last.json
    assert body["topic"] == "HuxgBB" and "event" not in body and "key" not in body


def test_a_key_alone_uses_the_legacy_api_as_a_form(srv):
    assert SEND(cfg(key="HuxgBB", event="romarr"), GRAB)
    hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/legacy/send")
    assert hit.header("Content-Type") == "application/x-www-form-urlencoded"
    assert hit.header("API-Token") == ""
    assert hit.form == {"key": "HuxgBB", "title": "Grabbed Chrono Trigger (USA)",
                        "msg": "Super Nintendo\n+50 verified good dump [!]",
                        "event": "romarr"}


def test_a_message_without_a_body_sends_its_title_as_the_text(srv):
    SEND(cfg(key="HuxgBB"), Message("update", "ROMarr 2.0 is available"))
    assert srv.last.form["msg"] == "ROMarr 2.0 is available" and "event" not in srv.last.form


def test_long_text_is_cut_inside_the_push_limit(srv):
    SEND(cfg(token="t"), Message("failure", "Failed x", body="é" * 4000))
    content = srv.last.json["content"]
    assert len(content.encode()) <= simplepush.TEXT_BYTES and content.endswith("…")


def test_neither_token_nor_key_is_named(srv):
    assert not SEND(cfg(), GRAB)
    assert "API token" in notify._last.reason and "key" in notify._last.reason
    assert not SEND(cfg(key="two words"), GRAB)
    assert "no spaces" in notify._last.reason
    assert srv.requests == []


def test_the_current_apis_error_code_reaches_the_reason(srv):
    srv.reply("POST", "/v1/notifications", 401,
              {"error": "authorization_error", "msg": "API token missing or wrong"})
    assert not SEND(cfg(token="bad"), GRAB)
    assert "HTTP 401" in notify._last.reason and "authorization_error" in notify._last.reason


def test_a_legacy_refusal_inside_a_200_answer_is_a_failure(srv):
    srv.reply("POST", "/legacy/send", 200,
              {"status": "BadRequest", "message": "Title or message too long"})
    assert not SEND(cfg(key="HuxgBB"), GRAB)
    assert "Title or message too long" in notify._last.reason


def test_a_legacy_server_error_names_the_status(srv):
    srv.reply("POST", "/legacy/send", 500, "oops")
    assert not SEND(cfg(key="HuxgBB"), GRAB)
    assert "HTTP 500" in notify._last.reason


def test_both_apis_are_https_and_a_down_api_does_not_raise(monkeypatch):
    assert simplepush.API.startswith("https://") and simplepush.LEGACY_API.startswith("https://")
    monkeypatch.setattr(simplepush, "API", "http://127.0.0.1:9/v1")
    assert not SEND(cfg(token="t"), GRAB)
    assert "could not reach" in notify._last.reason
