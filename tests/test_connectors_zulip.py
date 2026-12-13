"""Zulip connector: the request a Zulip server receives."""

from __future__ import annotations

import base64
import json

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import zulip
from romarr.notify import Message, Notifier

CONNECTOR = zulip.CONNECTORS[0]
SEND = CONNECTOR.send
TEST = CONNECTOR.test
ZW = "\N{ZERO WIDTH SPACE}"
SENT = {"result": "success", "msg": "", "id": 42}


def cfg(url, **kw):
    return {"type": "zulip", "name": "Zulip", "url": url,
            "user": "romarr-bot@example.zulipchat.com", "key": "k3yk3y", "stream": "games",
            **kw}


def basic():
    pair = b"romarr-bot@example.zulipchat.com:k3yk3y"
    return "Basic " + base64.b64encode(pair).decode()


def test_posts_into_a_channel_topic():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/v1/messages", 200, SENT)
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url + "/", topic="downloads"), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/api/v1/messages"
    assert hit.header("Authorization") == basic()
    assert hit.header("Content-Type") == "application/x-www-form-urlencoded"
    assert hit.form == {
        "type": "stream", "to": "games", "topic": "downloads",
        "content": "**Grabbed Chrono Trigger (USA)**\nSuper Nintendo\n"
                   "- +50 verified good dump [!]\n[Open in ROMarr](https://r.example/#queue)"}
    assert notify._last.reason == ""


def test_the_topic_defaults_to_romarr_and_is_clipped():
    with CaptureServer() as srv:
        SEND(cfg(srv.url, stream="#games"), Message("import", "x"))
        SEND(cfg(srv.url, topic="t" * 100), Message("import", "x"))
        first, second = srv.requests
    assert first.form["to"] == "games" and first.form["topic"] == "ROMarr"
    assert len(second.form["topic"]) == zulip.MAX_TOPIC


def test_direct_messages_go_to_a_json_list_of_recipients():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, to="9, alice@example.com;"), Message("grab", "x"))
        form = srv.last.form
    assert form["type"] == "direct"
    assert json.loads(form["to"]) == [9, "alice@example.com"]
    assert "topic" not in form


def test_mentions_and_links_are_defused():
    title = "@**all** @*admins* see [x](https://evil.example)"
    with CaptureServer() as srv:
        SEND(cfg(srv.url), Message("grab", title, reasons=("@**everyone**",)))
        content = srv.last.form["content"]
    for raw in ("@**all**", "@*admins*", "@**everyone**", "]("):
        assert raw not in content
    assert f"@{ZW}**all**" in content and f"]{ZW}(" in content


def test_long_content_is_clipped_to_zulips_limit():
    with CaptureServer() as srv:
        SEND(cfg(srv.url), Message("grab", "Big", body="w" * 20_000, url="https://r.example/"))
        content = srv.last.form["content"]
    assert len(content) <= zulip.MAX_MESSAGE
    assert content.endswith("[Open in ROMarr](https://r.example/)")


def test_a_refused_message_reports_zulips_reason():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/v1/messages", 400,
                  {"result": "error", "msg": "Channel 'nope' does not exist",
                   "code": "STREAM_DOES_NOT_EXIST", "stream": "nope"})
        assert not SEND(cfg(srv.url, stream="nope"), Message("grab", "x"))
    assert notify._last.reason == "the server answered HTTP 400 — Channel 'nope' does not exist"
    assert notify._last.status == 400


def test_an_error_result_is_not_called_delivered():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/v1/messages", 200, {"result": "error", "msg": "Not allowed"})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "Not allowed" in notify._last.reason


def test_missing_fields_are_named():
    assert not SEND(cfg("https://z.example", key=""), Message("grab", "x"))
    assert "API key" in notify._last.reason
    assert not SEND(cfg("https://z.example", user=""), Message("grab", "x"))
    assert "bot email address" in notify._last.reason
    assert not SEND(cfg("https://z.example", stream=""), Message("grab", "x"))
    assert "channel" in notify._last.reason


def test_a_non_http_server_is_refused():
    assert not SEND(cfg("file:///etc/passwd"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_the_test_button_checks_the_bot_then_posts():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/v1/users/me", 200,
                  {"result": "success", "msg": "", "full_name": "ROMarr Bot", "is_bot": True})
        srv.reply("POST", "/api/v1/messages", 200, SENT)
        ok, detail = TEST(cfg(srv.url))
        hits = [(h.method, h.path, h.header("Authorization")) for h in srv.requests]
    assert ok and detail == "Delivered as ROMarr Bot"
    assert hits == [("GET", "/api/v1/users/me", basic()),
                    ("POST", "/api/v1/messages", basic())]


def test_the_test_button_works_for_an_incoming_webhook_bot():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/v1/users/me", 400,
                  {"result": "error", "code": "BAD_REQUEST",
                   "msg": "This API is not available to incoming webhook bots."})
        srv.reply("POST", "/api/v1/messages", 200, SENT)
        ok, detail = TEST(cfg(srv.url))
    assert ok and detail == "Delivered"


def test_the_test_button_reports_a_refused_key():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/v1/users/me", 401,
                  {"result": "error", "msg": "Invalid API key", "code": "INVALID_API_KEY"})
        ok, detail = TEST(cfg(srv.url))
        count = len(srv.requests)
    assert not ok and "Invalid API key" in detail
    assert count == 1


def test_the_test_button_names_a_missing_field_through_notify(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "zulip", CONNECTOR.spec())
    ok, detail = notify.send_test({"type": "zulip", "url": "https://z.example"})
    assert not ok and detail == "Enter the Bot Email first."


def test_a_down_server_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "zulip", CONNECTOR.spec())
    out = Notifier([cfg("http://127.0.0.1:9")]).send(Message("grab", "x"))
    assert out == [{"name": "Zulip", "ok": False}]
    assert "could not reach the server" in notify._last.reason
