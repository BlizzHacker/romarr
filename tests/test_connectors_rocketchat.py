"""Rocket.Chat connector: the request an incoming webhook integration receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import rocketchat
from romarr.notify import Message, Notifier

CONNECTOR = rocketchat.CONNECTORS[0]
SEND = CONNECTOR.send
HOOK = "/hooks/6pzLh9x4oWQdCX3pG/abcDEFtoken"
ZW = "\N{ZERO WIDTH SPACE}"


def cfg(url, **kw):
    return {"type": "rocketchat", "name": "Rocket.Chat", "url": url, **kw}


def test_posts_the_message_to_the_integration():
    with CaptureServer() as srv:
        srv.reply("POST", "/hooks/", 200, {"success": True})
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url + HOOK, channel="#games", alias="ROMarr",
                        avatar="https://r.example/icon.png"), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == HOOK
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {
        "text": "*Grabbed Chrono Trigger (USA)*\nSuper Nintendo\n"
                "- +50 verified good dump [!]\n[Open in ROMarr](https://r.example/#queue)",
        "channel": "#games", "alias": "ROMarr", "avatar": "https://r.example/icon.png"}
    assert notify._last.reason == ""


def test_only_the_text_is_sent_when_nothing_else_is_set():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + HOOK), Message("import", "Imported x"))
        assert set(srv.last.json) == {"text"}


def test_mentions_and_links_are_defused():
    title = "@all @here ping [click](https://evil.example)"
    with CaptureServer() as srv:
        SEND(cfg(srv.url + HOOK), Message("grab", title, body="@admin <b>"))
        text = srv.last.json["text"]
    for raw in ("@all", "@here", "@admin", "](", "<b>"):
        assert raw not in text
    assert f"@{ZW}all" in text and f"]{ZW}(" in text and f"<{ZW}b>" in text


def test_long_text_is_clipped_to_one_message():
    with CaptureServer() as srv:
        SEND(cfg(srv.url + HOOK), Message("grab", "Big", body="z" * 9_000,
                                          url="https://r.example/"))
        text = srv.last.json["text"]
    assert len(text) <= rocketchat.MAX_CHARS
    assert text.endswith("[Open in ROMarr](https://r.example/)")


def test_a_script_error_reports_rocketchats_reason():
    with CaptureServer() as srv:
        srv.reply("POST", "/hooks/", 400, {"success": False, "error": "error-running-script"})
        assert not SEND(cfg(srv.url + HOOK), Message("grab", "x"))
    assert notify._last.reason == "the server answered HTTP 400 — error-running-script"
    assert notify._last.status == 400


def test_an_unsuccessful_answer_is_not_called_delivered():
    with CaptureServer() as srv:
        srv.reply("POST", "/hooks/", 200, {"success": False, "error": "Invalid integration"})
        assert not SEND(cfg(srv.url + HOOK), Message("grab", "x"))
    assert "Invalid integration" in notify._last.reason


def test_a_url_that_is_not_a_webhook_is_refused():
    assert not SEND(cfg("https://chat.example.com/channel/general"), Message("grab", "x"))
    assert "/hooks/" in notify._last.reason


def test_a_non_http_avatar_is_refused():
    assert not SEND(cfg("https://chat.example.com" + HOOK, avatar="javascript:alert(1)"),
                    Message("grab", "x"))
    assert "avatar" in notify._last.reason


def test_a_missing_url_is_named():
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "webhook URL" in notify._last.reason


def test_a_non_http_url_is_refused():
    assert not SEND(cfg("file:///hooks/a/b"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_a_down_server_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "rocketchat", CONNECTOR.spec())
    out = Notifier([cfg("http://127.0.0.1:9" + HOOK)]).send(Message("grab", "x"))
    assert out == [{"name": "Rocket.Chat", "ok": False}]
    assert "could not reach the server" in notify._last.reason
