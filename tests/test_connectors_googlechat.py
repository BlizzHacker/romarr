"""Google Chat connector: the request a space's incoming webhook receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import googlechat
from romarr.notify import Message, Notifier

CONNECTOR = googlechat.CONNECTORS[0]
SEND = CONNECTOR.send
HOOK = "/v1/spaces/AAAAbcd/messages"
ZW = "\N{ZERO WIDTH SPACE}"


def cfg(url, **kw):
    return {"type": "googlechat", "name": "Chat", "url": url, **kw}


def test_posts_text_in_chat_syntax_to_the_space():
    with CaptureServer() as srv:
        srv.reply("POST", HOOK, 200, {"name": "spaces/AAAAbcd/messages/1"})
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url + HOOK + "?key=k3y&token=t0k"), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == HOOK
    assert hit.query == {"key": "k3y", "token": "t0k"}
    assert hit.header("Content-Type") == "application/json; charset=UTF-8"
    assert hit.json == {"text": "*Grabbed Chrono Trigger (USA)*\nSuper Nintendo\n"
                                "• +50 verified good dump [!]\n"
                                "<https://r.example/#queue|Open in ROMarr>"}


def test_a_thread_key_keeps_messages_in_one_thread():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + HOOK + "?key=k3y&token=t0k", thread="romarr"),
                    Message("import", "Imported x"))
        hit = srv.last
    assert hit.json["thread"] == {"threadKey": "romarr"}
    assert hit.query == {"key": "k3y", "token": "t0k",
                         "messageReplyOption": "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"}


def test_mentions_and_links_in_text_are_defused():
    title = "<users/all> look <https://evil.example|here>"
    with CaptureServer() as srv:
        SEND(cfg(srv.url + HOOK + "?key=k&token=t"), Message("grab", title, body="<users/123>"))
        text = srv.last.json["text"]
    assert "<users/all>" not in text and "<https://evil" not in text and "<users/123>" not in text
    assert f"<{ZW}users/all>" in text and f"<{ZW}users/123>" in text


def test_a_link_cannot_break_out_of_its_label():
    with CaptureServer() as srv:
        SEND(cfg(srv.url + HOOK + "?key=k&token=t"),
             Message("grab", "x", url="https://r.example/a|b>c d"))
        text = srv.last.json["text"]
    assert text.endswith("<https://r.example/a%7Cb%3Ec%20d|Open in ROMarr>")


def test_long_text_stays_under_the_message_limit():
    with CaptureServer() as srv:
        SEND(cfg(srv.url + HOOK + "?key=k&token=t"),
             Message("grab", "Big", body="ゲーム" * 20_000, url="https://r.example/"))
        text = srv.last.json["text"]
    assert len(text.encode()) <= googlechat.TEXT_BYTES
    assert text.endswith("\n<https://r.example/|Open in ROMarr>")


def test_googles_error_is_shortened_to_its_message():
    with CaptureServer() as srv:
        srv.reply("POST", HOOK, 400, {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                                "message": "Invalid JSON payload received."}})
        assert not SEND(cfg(srv.url + HOOK + "?key=k&token=t"), Message("grab", "x"))
    assert notify._last.reason == "Google Chat answered HTTP 400 — Invalid JSON payload received."
    assert notify._last.status == 400


def test_a_plain_server_error_keeps_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", HOOK, 503, "unavailable")
        assert not SEND(cfg(srv.url + HOOK + "?key=k&token=t"), Message("grab", "x"))
    assert "HTTP 503" in notify._last.reason


def test_a_url_without_its_token_is_refused():
    assert not SEND(cfg("https://chat.googleapis.com/v1/spaces/AAAA/messages?key=k"),
                    Message("grab", "x"))
    assert "token" in notify._last.reason


def test_a_missing_url_is_named():
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "webhook URL" in notify._last.reason


def test_a_non_http_url_is_refused():
    assert not SEND(cfg("file:///etc/passwd?token=t"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_a_down_server_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "googlechat", CONNECTOR.spec())
    out = Notifier([cfg("http://127.0.0.1:9" + HOOK + "?key=k&token=t")]).send(Message("grab", "x"))
    assert out == [{"name": "Chat", "ok": False}]
    assert "could not reach the server" in notify._last.reason
