"""IFTTT connector: the Webhooks request IFTTT receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import ifttt
from romarr.connectors._base import deliver_test
from romarr.notify import Message

SEND = ifttt.CONNECTORS[0].send


def cfg(**kw):
    return {"type": "ifttt", "name": "IFTTT", "key": "dKx_9-AbC", "event": "romarr", **kw}


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(ifttt, "API", server.url)
        server.reply("POST", "/trigger/", 200, "Congratulations! You've fired the romarr event",
                     content_type="text/plain")
        yield server


def test_posts_the_three_values_as_json(srv):
    msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo — from RetroWithin",
                  reasons=("+50 verified good dump [!]", "+40 region usa"),
                  url="https://romarr.example/#queue")
    assert SEND(cfg(), msg)
    hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/trigger/romarr/with/key/dKx_9-AbC"
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {
        "value1": "Grabbed Chrono Trigger (USA)",
        "value2": "Super Nintendo — from RetroWithin\n+50 verified good dump [!]\n+40 region usa",
        "value3": "https://romarr.example/#queue",
    }


def test_the_settings_page_url_is_accepted_as_the_key(srv):
    assert SEND(cfg(key="https://maker.ifttt.com/use/dKx_9-AbC"), Message("import", "x"))
    assert srv.last.path == "/trigger/romarr/with/key/dKx_9-AbC"


def test_the_event_name_is_one_escaped_path_segment(srv):
    assert SEND(cfg(event="rom arr?x"), Message("import", "x"))
    assert srv.last.path == "/trigger/rom%20arr%3Fx/with/key/dKx_9-AbC"
    assert srv.last.query == {}


def test_missing_and_malformed_fields_are_named_without_a_request(srv):
    assert not SEND(cfg(key=""), Message("grab", "x"))
    assert "Webhooks key" in notify._last.reason
    assert not SEND(cfg(event=""), Message("grab", "x"))
    assert "event name" in notify._last.reason
    assert not SEND(cfg(key="abc/def?x=1"), Message("grab", "x"))
    assert "not a Webhooks key" in notify._last.reason
    assert not SEND(cfg(event="a/b"), Message("grab", "x"))
    assert "cannot contain /" in notify._last.reason
    assert srv.requests == []


def test_a_refused_key_is_reported_with_its_status(srv):
    srv.reply("POST", "/trigger/", 401, {"errors": [{"message": "You sent an invalid key."}]})
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason and "regenerate" in notify._last.reason
    assert notify._last.status == 401


def test_a_server_error_is_reported_with_its_status(srv):
    srv.reply("POST", "/trigger/", 503, "Service Unavailable")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 503" in notify._last.reason


def test_the_key_never_appears_in_the_reason(srv):
    srv.reply("POST", "/trigger/", 500, "boom")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "dKx_9-AbC" not in notify._last.reason


def test_only_https_ifttt_is_used_by_default():
    assert ifttt.API == "https://maker.ifttt.com"


def test_an_unreachable_endpoint_fails_without_raising(monkeypatch):
    monkeypatch.setattr(ifttt, "API", "http://127.0.0.1:9")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "could not reach" in notify._last.reason


def test_the_test_button_sends_a_test_message_through_send(srv):
    # IFTTT has no read-only call to check a key, so the connector has no test():
    # the editor's Test button sends the test message through send(), as here.
    assert ifttt.CONNECTORS[0].test is None
    ok, detail = deliver_test(SEND, cfg())
    assert ok and detail == "Delivered"
    assert srv.last.json["value1"] == "ROMarr test notification"
