"""Mattermost connector: the request an incoming webhook receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import mattermost
from romarr.notify import Message, Notifier

CONNECTOR = mattermost.CONNECTORS[0]
SEND = CONNECTOR.send
ZW = "\N{ZERO WIDTH SPACE}"


def cfg(url, **kw):
    return {"type": "mattermost", "name": "Mattermost", "url": url, **kw}


def test_posts_markdown_to_the_webhook():
    with CaptureServer() as srv:
        srv.reply("POST", "/hooks/", 200, "ok")
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url + "/hooks/xbt8pq3n", channel="#town-square",
                        username="ROMarr", icon_url="https://r.example/icon.png"), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/hooks/xbt8pq3n"
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {
        "text": "**Grabbed Chrono Trigger (USA)**\nSuper Nintendo\n"
                "- +50 verified good dump [!]\n[Open in ROMarr](https://r.example/#queue)",
        "channel": "town-square", "username": "ROMarr",
        "icon_url": "https://r.example/icon.png"}
    assert notify._last.reason == ""


def test_only_the_text_is_sent_when_nothing_else_is_set():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + "/hooks/x"), Message("import", "Imported x"))
        assert set(srv.last.json) == {"text"}


def test_mentions_and_links_are_defused():
    title = "@channel @here look [here](https://evil.example) <!everyone>"
    with CaptureServer() as srv:
        SEND(cfg(srv.url + "/hooks/x"), Message("grab", title, reasons=("@all",)))
        text = srv.last.json["text"]
    for raw in ("@channel", "@here", "@all", "](", "<!everyone>"):
        assert raw not in text
    assert f"@{ZW}channel" in text and f"]{ZW}(" in text and f"<{ZW}!everyone>" in text


def test_long_text_stays_in_one_post():
    with CaptureServer() as srv:
        SEND(cfg(srv.url + "/hooks/x"), Message("grab", "Big", body="y" * 40_000,
                                                 url="https://r.example/"))
        text = srv.last.json["text"]
    assert len(text) <= mattermost.MAX_CHARS
    assert text.endswith("[Open in ROMarr](https://r.example/)")


def test_a_refused_post_reports_mattermosts_reason():
    with CaptureServer() as srv:
        srv.reply("POST", "/hooks/", 400, {"id": "web.incoming_webhook.channel.app_error",
                                           "message": "Couldn't find the channel.",
                                           "status_code": 400})
        assert not SEND(cfg(srv.url + "/hooks/x", channel="nope"), Message("grab", "x"))
    assert notify._last.reason == "the server answered HTTP 400 — Couldn't find the channel."
    assert notify._last.status == 400


def test_a_url_that_is_not_a_webhook_is_refused():
    assert not SEND(cfg("https://chat.example.com/team/channels/town-square"),
                    Message("grab", "x"))
    assert "/hooks/" in notify._last.reason


def test_a_non_http_icon_is_refused():
    assert not SEND(cfg("https://chat.example.com/hooks/x", icon_url="file:///etc/passwd"),
                    Message("grab", "x"))
    assert "icon URL" in notify._last.reason


def test_a_missing_url_is_named():
    assert not SEND(cfg(" "), Message("grab", "x"))
    assert "webhook URL" in notify._last.reason


def test_a_non_http_url_is_refused():
    assert not SEND(cfg("ftp://chat.example.com/hooks/x"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_a_down_server_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "mattermost", CONNECTOR.spec())
    out = Notifier([cfg("http://127.0.0.1:9/hooks/x")]).send(Message("grab", "x"))
    assert out == [{"name": "Mattermost", "ok": False}]
    assert "could not reach the server" in notify._last.reason
