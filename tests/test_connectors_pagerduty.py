"""PagerDuty connector: only failures page, and the test pages nobody."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import pagerduty
from romarr.notify import Message

SEND = pagerduty.CONNECTORS[0].send
TEST = pagerduty.CONNECTORS[0].test
KEY = "a" * 32


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        server.reply("POST", "/v2/", 202, {"status": "success"})
        monkeypatch.setattr(pagerduty, "API", server.url)
        monkeypatch.setattr(pagerduty, "API_EU", server.url + "/eu")
        yield server


def test_a_failure_triggers_an_alert(srv):
    msg = Message("failure", "Failed Chrono Trigger", body="checksum mismatch",
                  platform="SNES", url="https://r.example/#history")
    assert SEND({"key": KEY}, msg)
    hit = srv.last
    assert hit.path == "/v2/enqueue"
    body = hit.json
    assert body["routing_key"] == KEY and body["event_action"] == "trigger"
    assert body["payload"]["severity"] == "error"
    assert body["payload"]["summary"] == "Failed Chrono Trigger: checksum mismatch"
    assert body["payload"]["component"] == "SNES"
    assert body["links"][0]["href"] == "https://r.example/#history"


def test_the_same_title_shares_one_alert(srv):
    SEND({"key": KEY}, Message("failure", "Same"))
    SEND({"key": KEY}, Message("bad-dump", "Same"))
    keys = {h.json["dedup_key"] for h in srv.requests}
    assert len(keys) == 1
    assert srv.requests[1].json["payload"]["severity"] == "warning"


@pytest.mark.parametrize("event", ["grab", "import", "upgrade", "update"])
def test_other_events_page_nobody(srv, event):
    assert SEND({"key": KEY}, Message(event, "x"))
    assert not srv.requests


def test_eu_region_uses_the_eu_host(srv):
    SEND({"key": KEY, "region": "eu"}, Message("failure", "x"))
    assert srv.last.path == "/eu/v2/enqueue"


@pytest.mark.parametrize("cfg,words", [
    ({}, "Integration Key"), ({"key": "short"}, "32-character"),
    ({"key": KEY, "region": "mars"}, "region")])
def test_bad_settings_are_explained(srv, cfg, words):
    assert not SEND(cfg, Message("failure", "x"))
    assert words in notify._last.reason
    assert not srv.requests


def test_the_test_button_sends_a_change_event_not_a_trigger(srv):
    ok, detail = TEST({"key": KEY})
    assert ok and "pages nobody" in detail
    assert [h.path for h in srv.requests] == ["/v2/change/enqueue"]


def test_a_ruleset_key_is_only_shape_checked(srv):
    ok, _ = TEST({"key": "R" + "b" * 31})
    assert ok and not srv.requests
