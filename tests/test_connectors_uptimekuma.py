"""Uptime Kuma connector: the push request a Push monitor receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import uptimekuma
from romarr.notify import Message

SEND = uptimekuma.CONNECTORS[0].send
TEST = uptimekuma.CONNECTORS[0].test


def cfg(url, **kw):
    return {"type": "uptimekuma", "name": "Kuma", "url": url, **kw}


def test_a_grab_pushes_up_with_the_title_and_body_as_msg():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/push/", 200, {"ok": True})
        msg = Message("grab", "Grabbed Chrono Trigger (USA)",
                      body="Super Nintendo — from RetroWithin",
                      reasons=("+50 verified good dump [!]",))
        assert SEND(cfg(srv.url + "/api/push/AbC123?status=up&msg=OK&ping="), msg)
        hit = srv.last
    assert hit.method == "GET"
    assert hit.path == "/api/push/AbC123"
    assert hit.query == {"status": "up",
                         "msg": "Grabbed Chrono Trigger (USA) — Super Nintendo — from RetroWithin",
                         "ping": ""}


def test_failures_and_bad_dumps_push_down():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/push/", 200, {"ok": True})
        assert SEND(cfg(srv.url + "/api/push/tok"), Message("failure", "Failed Zelda", body="no seeders"))
        assert SEND(cfg(srv.url + "/api/push/tok"), Message("bad-dump", "Imported Mario"))
        assert SEND(cfg(srv.url + "/api/push/tok"), Message("update", "ROMarr 9 is available"))
        statuses = [h.query["status"] for h in srv.requests]
        first = srv.requests[0].query["msg"]
    assert statuses == ["down", "down", "up"]
    assert first == "Failed Zelda — no seeders"


def test_other_query_values_in_the_pasted_url_are_kept():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + "/api/push/tok?keep=1&status=down"), Message("grab", "x"))
        query = srv.last.query
    assert query["keep"] == "1" and query["status"] == "up"


def test_the_msg_is_cut_to_kumas_limit_on_one_line():
    with CaptureServer() as srv:
        SEND(cfg(srv.url + "/api/push/tok"), Message("grab", "T" * 300, body="line one\nline two"))
        msg = srv.last.query["msg"]
    assert len(msg) == uptimekuma.MSG_LIMIT
    assert msg.endswith("…") and "\n" not in msg


def test_an_unknown_or_paused_monitor_is_reported():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/push/", 404, {"ok": False, "msg": "Monitor not found or not active."})
        assert not SEND(cfg(srv.url + "/api/push/gone"), Message("grab", "x"))
    assert "HTTP 404" in notify._last.reason
    assert "not paused" in notify._last.reason


def test_a_refusal_inside_a_200_answer_is_reported():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/push/", 200, {"ok": False, "msg": "Duplicate push"})
        assert not SEND(cfg(srv.url + "/api/push/tok"), Message("grab", "x"))
    assert "Duplicate push" in notify._last.reason


def test_a_server_error_carries_the_status():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/push/", 502, "Bad Gateway")
        assert not SEND(cfg(srv.url + "/api/push/tok"), Message("grab", "x"))
    assert "HTTP 502" in notify._last.reason


def test_a_url_that_is_not_a_push_url_is_refused_without_a_request():
    with CaptureServer() as srv:
        assert not SEND(cfg(srv.url + "/dashboard/12"), Message("grab", "x"))
        assert not srv.requests
    assert "/api/push/" in notify._last.reason


def test_a_missing_or_non_http_url_is_refused():
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "push URL" in notify._last.reason
    assert not SEND(cfg("file:///etc/passwd"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_the_test_button_pushes_up():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/push/", 200, {"ok": True})
        ok, detail = TEST(cfg(srv.url + "/api/push/tok"))
        hit = srv.last
    assert ok and "up" in detail
    assert hit.query["status"] == "up" and "ROMarr test notification" in hit.query["msg"]


def test_the_test_button_explains_a_bad_url():
    ok, detail = TEST(cfg(""))
    assert not ok and detail == "Enter the Push URL first."
    ok, detail = TEST(cfg("https://kuma.example.org/"))
    assert not ok and "/api/push/" in detail


def test_a_down_kuma_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9/api/push/tok"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
