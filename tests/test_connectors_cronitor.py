"""Cronitor connector: the telemetry requests Cronitor receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import cronitor
from romarr.notify import Message

SEND = cronitor.CONNECTORS[0].send
TEST = cronitor.CONNECTORS[0].test


def cfg(**kw):
    return {"type": "cronitor", "name": "Cronitor", "key": "a1b2c3d4", "monitor": "romarr-events",
            **kw}


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(cronitor, "API", server.url)
        yield server


def test_the_real_api_host_is_cronitor_link():
    assert cronitor.API == "https://cronitor.link"


def test_a_grab_is_a_complete_event_with_the_message(srv):
    msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                  reasons=("+50 verified good dump [!]",))
    assert SEND(cfg(), msg)
    hit = srv.last
    assert hit.method == "GET"
    assert hit.path == "/p/a1b2c3d4/romarr-events"
    assert hit.query == {"state": "complete",
                         "message": "Grabbed Chrono Trigger (USA) — Super Nintendo — "
                                    "+50 verified good dump [!]"}


def test_failures_and_bad_dumps_are_fail_events(srv):
    SEND(cfg(), Message("failure", "Failed Zelda"))
    SEND(cfg(), Message("bad-dump", "Imported Mario"))
    SEND(cfg(), Message("upgrade", "Upgraded Metroid"))
    assert [h.query["state"] for h in srv.requests] == ["fail", "fail", "complete"]


def test_keys_are_quoted_as_single_path_segments(srv):
    SEND(cfg(key="k/../x", monitor="my job"), Message("grab", "x"))
    raw_paths = srv.last.path
    assert raw_paths == "/p/k%2F..%2Fx/my%20job"


def test_the_message_is_cut_to_cronitors_limit(srv):
    SEND(cfg(), Message("grab", "T" * 2500))
    message = srv.last.query["message"]
    assert len(message) == cronitor.MESSAGE_LIMIT and message.endswith("…")


def test_missing_keys_are_named():
    assert not SEND(cfg(key=""), Message("grab", "x"))
    assert "Telemetry API key" in notify._last.reason
    assert not SEND(cfg(monitor=" "), Message("grab", "x"))
    assert "monitor key" in notify._last.reason


def test_a_rate_limit_answer_carries_the_status(srv):
    srv.reply("GET", "/p/", 429, "Too Many Requests")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 429" in notify._last.reason


def test_the_test_button_sends_a_tick_not_a_completion(srv):
    ok, detail = TEST(cfg())
    hit = srv.last
    assert ok and "open the monitor" in detail
    assert hit.query["state"] == "tick"
    assert "ROMarr test" in hit.query["message"]


def test_the_test_button_names_a_missing_key():
    ok, detail = TEST(cfg(monitor=""))
    assert not ok and detail == "Enter the monitor key first."


def test_a_down_endpoint_fails_without_raising(monkeypatch):
    monkeypatch.setattr(cronitor, "API", "http://127.0.0.1:9")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
