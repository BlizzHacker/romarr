"""Matrix connector: the request a homeserver receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.notify import Message, Notifier

SEND = connectors.CONNECTORS["matrix"].send
TEST = connectors.CONNECTORS["matrix"].test


def cfg(url, **kw):
    return {"type": "matrix", "name": "Matrix", "url": url, "token": "syt_abc",
            "room": "!room:example.org", **kw}


def test_posts_a_formatted_message_into_the_room():
    with CaptureServer() as srv:
        srv.reply("PUT", "/_matrix/client/v3/rooms/", 200, {"event_id": "$e"})
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url), msg)
        hit = srv.last
    assert hit.method == "PUT"
    assert hit.path.startswith("/_matrix/client/v3/rooms/%21room%3Aexample.org/send/m.room.message/")
    assert hit.header("Authorization") == "Bearer syt_abc"
    body = hit.json
    assert body["msgtype"] == "m.text"
    assert "Chrono Trigger" in body["body"] and "+50 verified" in body["body"]
    assert "<b>Grabbed Chrono Trigger (USA)</b>" in body["formatted_body"]
    assert body["format"] == "org.matrix.custom.html"


def test_every_message_gets_its_own_transaction_id():
    with CaptureServer() as srv:
        SEND(cfg(srv.url), Message("grab", "a"))
        SEND(cfg(srv.url), Message("grab", "b"))
        paths = [h.path for h in srv.requests]
    assert paths[0] != paths[1]


def test_notice_mode_and_html_is_escaped():
    with CaptureServer() as srv:
        SEND(cfg(srv.url, msgtype="notice"), Message("import", "<script>x</script>"))
        body = srv.last.json
    assert body["msgtype"] == "m.notice"
    assert "<script>" not in body["formatted_body"]


def test_a_room_alias_is_refused_with_a_reason():
    assert not SEND(cfg("http://127.0.0.1:9", room="#games:example.org"), Message("grab", "x"))
    assert "internal id" in notify._last.reason


def test_a_non_http_homeserver_is_refused():
    assert not SEND(cfg("file:///etc/passwd"), Message("grab", "x"))


def test_the_test_button_checks_the_token_then_posts():
    with CaptureServer() as srv:
        srv.reply("GET", "/_matrix/client/v3/account/whoami", 200, {"user_id": "@romarr:example.org"})
        ok, detail = TEST(cfg(srv.url))
        methods = [h.method for h in srv.requests]
    assert ok and "@romarr:example.org" in detail
    assert methods == ["GET", "PUT"]


def test_the_test_button_reports_a_refused_token():
    with CaptureServer() as srv:
        srv.reply("GET", "/_matrix/client/v3/account/whoami", 401,
                  {"errcode": "M_UNKNOWN_TOKEN", "error": "Invalid access token"})
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "Invalid access token" in detail


def test_a_down_homeserver_does_not_raise_through_the_notifier():
    out = Notifier([cfg("http://127.0.0.1:9")]).send(Message("grab", "x"))
    assert out == [{"name": "Matrix", "ok": False}]
