"""Healthchecks.io connector: the pings a Healthchecks server receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import healthchecks
from romarr.notify import Message

SEND = healthchecks.CONNECTORS[0].send
TEST = healthchecks.CONNECTORS[0].test
UUID = "3f1a7317-8e96-437c-a17d-b0d550b51e86"


def cfg(url, **kw):
    return {"type": "healthchecks", "name": "HC", "url": url, **kw}


def test_a_grab_is_a_success_ping_with_the_event_as_body():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK")
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",))
        assert SEND(cfg(f"{srv.url}/{UUID}"), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == f"/{UUID}"
    assert hit.header("Content-Type") == "text/plain; charset=utf-8"
    assert hit.text == "Grabbed Chrono Trigger (USA)\nSuper Nintendo\n+50 verified good dump [!]"


def test_failures_and_bad_dumps_ping_fail():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK")
        assert SEND(cfg(f"{srv.url}/{UUID}"), Message("failure", "Failed Zelda"))
        assert SEND(cfg(f"{srv.url}/{UUID}"), Message("bad-dump", "Imported Mario"))
        assert SEND(cfg(f"{srv.url}/{UUID}"), Message("import", "Imported Metroid"))
        paths = [h.path for h in srv.requests]
    assert paths == [f"/{UUID}/fail", f"/{UUID}/fail", f"/{UUID}"]


def test_slug_urls_on_a_self_hosted_instance_keep_their_query():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK")
        url = f"{srv.url}/ping/fj9XWM6Ns8vLGTmnPGk9g/romarr?create=1"
        assert SEND(cfg(url), Message("failure", "Failed Zelda"))
        hit = srv.last
    assert hit.path == "/ping/fj9XWM6Ns8vLGTmnPGk9g/romarr/fail"
    assert hit.query == {"create": "1"}


def test_a_uuid_url_pasted_with_an_endpoint_suffix_is_trimmed():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK")
        assert SEND(cfg(f"{srv.url}/{UUID}/start"), Message("grab", "x"))
        assert SEND(cfg(f"{srv.url}/{UUID}/fail"), Message("failure", "x"))
        assert SEND(cfg(f"{srv.url}/{UUID}/0"), Message("grab", "x"))
        paths = [h.path for h in srv.requests]
    assert paths == [f"/{UUID}", f"/{UUID}/fail", f"/{UUID}"]


def test_a_slug_named_like_an_endpoint_is_left_alone():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK")
        assert SEND(cfg(f"{srv.url}/pingkey/log"), Message("grab", "x"))
        path = srv.last.path
    assert path == "/pingkey/log"


def test_the_body_is_cut_to_the_limit_on_a_whole_character():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK")
        SEND(cfg(f"{srv.url}/{UUID}"), Message("grab", "é" * 6000))
        body = srv.last.body
    assert len(body) <= healthchecks.BODY_LIMIT
    text = body.decode("utf-8")            # still valid UTF-8
    assert text.endswith("…") and text.startswith("éé")


def test_an_unknown_check_answered_ok_not_found_is_not_delivered():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK (not found)")
        assert not SEND(cfg(f"{srv.url}/{UUID}"), Message("grab", "x"))
    assert "no check" in notify._last.reason


def test_a_rate_limited_ping_is_not_delivered():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK (rate limited)")
        assert not SEND(cfg(f"{srv.url}/{UUID}"), Message("grab", "x"))
    assert "rate-limited" in notify._last.reason


def test_a_server_error_carries_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 500, "boom")
        assert not SEND(cfg(f"{srv.url}/{UUID}"), Message("grab", "x"))
    assert "HTTP 500" in notify._last.reason


def test_missing_bare_and_non_http_urls_are_refused():
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "ping URL" in notify._last.reason
    assert not SEND(cfg("https://hc-ping.com"), Message("grab", "x"))
    assert "UUID" in notify._last.reason
    assert not SEND(cfg("ftp://hc-ping.com/" + UUID), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_the_test_button_logs_without_changing_the_check():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "OK")
        ok, detail = TEST(cfg(f"{srv.url}/{UUID}/fail"))
        paths = [h.path for h in srv.requests]
        body = srv.last.text
    assert ok and "without changing" in detail
    assert paths == [f"/{UUID}/log"]
    assert "ROMarr test notification" in body


def test_the_test_button_reports_an_unknown_check():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 404, "not found")
        ok, detail = TEST(cfg(f"{srv.url}/{UUID}"))
    assert not ok and "no check" in detail


def test_a_down_server_fails_without_raising():
    assert not SEND(cfg(f"http://127.0.0.1:9/{UUID}"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
