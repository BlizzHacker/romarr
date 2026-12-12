"""Datadog connector: the v2 event a Datadog intake receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import datadog
from romarr.notify import Message

SEND = datadog.CONNECTORS[0].send
TEST = datadog.CONNECTORS[0].test


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(datadog, "INTAKE", server.url)
        monkeypatch.setattr(datadog, "API", server.url)
        yield server


def test_posts_an_alert_event_with_tags(srv):
    msg = Message("failure", "Failed @team Zelda", body="No seeders",
                  reasons=("tried 3 indexers",), platform="Nintendo 64",
                  url="https://r.example/#history")
    assert SEND({"key": "abc"}, msg)
    hit = srv.last
    assert hit.method == "POST" and hit.path == "/api/v2/events"
    assert hit.header("DD-API-KEY") == "abc"
    attrs = hit.json["data"]["attributes"]
    assert attrs["category"] == "alert"
    assert attrs["attributes"]["status"] == "error"
    assert "romarr" in attrs["tags"] and "event:failure" in attrs["tags"]
    assert "platform:nintendo_64" in attrs["tags"]
    assert "@team" not in attrs["title"]          # mentions are defused
    assert "No seeders" in attrs["message"] and "tried 3 indexers" in attrs["message"]


def test_bad_dump_is_a_warning_and_imports_are_ok(srv):
    SEND({"key": "abc"}, Message("bad-dump", "x"))
    SEND({"key": "abc"}, Message("import", "y"))
    statuses = [h.json["data"]["attributes"]["attributes"]["status"] for h in srv.requests]
    assert statuses == ["warn", "ok"]


def test_an_unknown_site_is_refused_before_any_request(srv):
    assert not SEND({"key": "abc", "site": "evil.example"}, Message("grab", "x"))
    assert "unknown Datadog site" in notify._last.reason
    assert not srv.requests


@pytest.mark.parametrize("raw,expected", [
    ("", "datadoghq.com"), ("datadoghq.eu", "datadoghq.eu"),
    ("https://app.datadoghq.eu/", "datadoghq.eu"), ("US5.datadoghq.com", "us5.datadoghq.com")])
def test_site_accepts_the_parameter_or_the_app_address(raw, expected):
    assert datadog.site({"site": raw}) == expected


def test_missing_key_is_named():
    assert not SEND({}, Message("grab", "x"))
    assert "API key" in notify._last.reason


def test_the_test_button_validates_without_posting(srv):
    srv.reply("GET", "/api/v1/validate", 200, {"valid": True})
    ok, detail = TEST({"key": "abc"})
    assert ok and detail == "Datadog accepted the API key on datadoghq.com"
    assert [h.method for h in srv.requests] == ["GET"]


def test_the_test_button_explains_a_refused_key(srv):
    srv.reply("GET", "/api/v1/validate", 403, {"errors": ["Forbidden"]})
    ok, detail = TEST({"key": "abc"})
    assert not ok and "refused the API key" in detail
