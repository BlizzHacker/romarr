"""Pushcut connector: the request Pushcut's Web API receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import pushcut
from romarr.notify import Message

SEND = pushcut.CONNECTORS[0].send


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(pushcut, "API", server.url + "/v1")
        server.reply("POST", "/v1/notifications/", 200, {"id": "n1"})
        yield server


def cfg(**kw):
    return {"type": "pushcut", "name": "Pushcut", "key": "pc_key_1",
            "notification": "ROMarr Events", **kw}


def test_posts_title_text_and_a_tap_action_to_the_named_notification(srv):
    msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                  reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
    assert SEND(cfg(), msg)
    hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/v1/notifications/ROMarr%20Events")
    assert hit.header("API-Key") == "pc_key_1"
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {"title": "Grabbed Chrono Trigger (USA)",
                        "text": "Super Nintendo\n+50 verified good dump [!]",
                        "defaultAction": {"url": "https://r.example/#queue"}}


def test_a_name_with_a_slash_stays_one_path_segment_and_no_link_means_no_action(srv):
    SEND(cfg(notification="ROM/arr"), Message("update", "ROMarr 2.0 is available"))
    hit = srv.last
    assert hit.path == "/v1/notifications/ROM%2Farr"
    assert hit.json == {"title": "ROMarr 2.0 is available", "text": "ROMarr 2.0 is available"}


def test_long_text_is_cut_inside_apples_limit(srv):
    SEND(cfg(), Message("failure", "Failed x", body="ü" * 4000))
    text = srv.last.json["text"]
    assert len(text.encode()) <= pushcut.TEXT_BYTES and text.endswith("…")


def test_missing_fields_are_named(srv):
    assert not SEND(cfg(notification=""), Message("grab", "x"))
    assert "Notification Name" in notify._last.reason
    assert not SEND(cfg(key=""), Message("grab", "x"))
    assert "API Key" in notify._last.reason
    assert srv.requests == []


def test_an_unknown_notification_reports_pushcuts_answer(srv):
    srv.reply("POST", "/v1/notifications/", 404, {"error": "Invalid notification name."})
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 404" in notify._last.reason
    assert "Invalid notification name." in notify._last.reason


def test_a_refused_key_names_the_status(srv):
    srv.reply("POST", "/v1/notifications/", 401, "Unauthorized")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason


def test_the_api_is_https_and_a_down_api_does_not_raise(monkeypatch):
    assert pushcut.API == "https://api.pushcut.io/v1"
    monkeypatch.setattr(pushcut, "API", "http://127.0.0.1:9/v1")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
