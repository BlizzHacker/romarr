"""Webex connector: the request the Webex messages API receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import webex
from romarr.notify import Message, Notifier

CONNECTOR = webex.CONNECTORS[0]
SEND = CONNECTOR.send
TEST = CONNECTOR.test
ROOM = "Y2lzY29zcGFyazovL3VzL1JPT00vYmJjZWIxYWQtNDNmMS0zYjU4LTkxNDctZjE0YmIwYzRkMTU0"
ZW = "\N{ZERO WIDTH SPACE}"


def cfg(**kw):
    return {"type": "webex", "name": "Webex", "token": "bot-t0ken", "room": ROOM, **kw}


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(webex, "API", server.url + "/v1")
        yield server


def test_posts_markdown_into_the_space(srv):
    srv.reply("POST", "/v1/messages", 200, {"id": "msg1", "roomId": ROOM})
    msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                  reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
    assert SEND(cfg(), msg)
    hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/v1/messages"
    assert hit.header("Authorization") == "Bearer bot-t0ken"
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {
        "roomId": ROOM,
        "markdown": "**Grabbed Chrono Trigger (USA)**\n\nSuper Nintendo\n\n"
                    "- +50 verified good dump [!]\n\n[Open in ROMarr](https://r.example/#queue)"}
    assert notify._last.reason == ""


def test_an_email_address_sends_a_direct_message(srv):
    assert SEND(cfg(room="ops@example.com"), Message("import", "Imported x"))
    body = srv.last.json
    assert body["toPersonEmail"] == "ops@example.com"
    assert "roomId" not in body


def test_mentions_and_links_are_defused(srv):
    title = "<@all> and <@personEmail:boss@example.com|Boss> see [x](https://evil.example)"
    SEND(cfg(), Message("grab", title))
    text = srv.last.json["markdown"]
    for raw in ("<@all>", "<@personEmail", "]("):
        assert raw not in text
    assert f"<{ZW}@all>" in text and f"]{ZW}(" in text


def test_long_markdown_stays_under_the_byte_limit(srv):
    SEND(cfg(), Message("grab", "Big", body="ü" * 9_000, url="https://r.example/"))
    text = srv.last.json["markdown"]
    assert len(text.encode()) <= webex.MAX_BYTES
    assert text.endswith("[Open in ROMarr](https://r.example/)")


def test_a_refused_token_reports_webexs_message(srv):
    srv.reply("POST", "/v1/messages", 401,
              {"message": "The request requires a valid access token set in the "
                          "Authorization request header.",
               "errors": [{"description": "invalid token"}], "trackingId": "ROUTER_1"})
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason
    assert "valid access token" in notify._last.reason
    assert notify._last.status == 401


def test_a_rate_limit_reports_the_status(srv):
    srv.reply("POST", "/v1/messages", 429, {"message": "Too many requests"})
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 429" in notify._last.reason


def test_missing_fields_are_named():
    assert not SEND(cfg(token=""), Message("grab", "x"))
    assert "access token" in notify._last.reason
    assert not SEND(cfg(room=""), Message("grab", "x"))
    assert "space ID" in notify._last.reason


def test_the_test_button_checks_the_token_then_posts(srv):
    srv.reply("GET", "/v1/people/me", 200, {"id": "p1", "displayName": "ROMarr Bot"})
    ok, detail = TEST(cfg())
    hits = [(h.method, h.path, h.header("Authorization")) for h in srv.requests]
    assert ok and detail == "Delivered as ROMarr Bot"
    assert hits == [("GET", "/v1/people/me", "Bearer bot-t0ken"),
                    ("POST", "/v1/messages", "Bearer bot-t0ken")]


def test_the_test_button_reports_a_refused_token(srv):
    srv.reply("GET", "/v1/people/me", 401, {"message": "Invalid access token"})
    ok, detail = TEST(cfg())
    assert not ok and "Invalid access token" in detail
    assert len(srv.requests) == 1


def test_a_down_api_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setattr(webex, "API", "http://127.0.0.1:9/v1")
    monkeypatch.setitem(connectors.SPECS, "webex", CONNECTOR.spec())
    out = Notifier([cfg()]).send(Message("grab", "x"))
    assert out == [{"name": "Webex", "ok": False}]
    assert "could not reach the server" in notify._last.reason


def test_the_api_is_https():
    assert webex.API == "https://webexapis.com/v1"
