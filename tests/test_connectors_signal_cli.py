"""Signal connector: the request a signal-cli-rest-api receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import signal_cli
from romarr.notify import Message

SEND = signal_cli.CONNECTORS[0].send
TEST = signal_cli.CONNECTORS[0].test
GROUP = "group.ckRzaEd4VmRzNnJaASAEsasa"


def cfg(url, **kw):
    return {"type": "signal", "name": "Signal", "url": url, "number": "+4915112345678",
            "recipients": f"+44 7700 900123, {GROUP}", **kw}


def test_posts_v2_send_with_sender_recipients_and_plain_text():
    with CaptureServer() as srv:
        srv.reply("POST", "/v2/send", 201, {"timestamp": "1700000000000"})
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url + "/"), msg)
        hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/v2/send")
    assert hit.header("Content-Type") == "application/json"
    body = hit.json
    assert body["number"] == "+4915112345678"
    assert body["recipients"] == ["+447700900123", GROUP]
    assert body["text_mode"] == "normal"
    assert body["message"] == ("Grabbed Chrono Trigger (USA)\nSuper Nintendo\n"
                               "+50 verified good dump [!]\nhttps://r.example/#queue")


def test_formatting_marks_in_a_title_stay_literal_and_long_text_is_cut():
    with CaptureServer() as srv:
        SEND(cfg(srv.url), Message("import", "**Bold** ~Game~", body="x" * 5000))
        body = srv.last.json
    assert body["text_mode"] == "normal"
    assert body["message"].startswith("**Bold** ~Game~")
    assert len(body["message"]) == signal_cli.LIMIT and body["message"].endswith("…")


def test_recipients_split_on_commas_semicolons_and_lines_without_duplicates():
    with CaptureServer() as srv:
        SEND(cfg(srv.url, recipients="+15551234567; +15551234567\n" + GROUP + ","),
             Message("grab", "x"))
        assert srv.last.json["recipients"] == ["+15551234567", GROUP]


def test_numbers_without_country_code_are_refused_with_the_fix():
    assert not SEND(cfg("http://127.0.0.1:9", recipients="07700 900123"), Message("grab", "x"))
    assert "+ and the country code" in notify._last.reason
    assert not SEND(cfg("http://127.0.0.1:9", number="015112345678"), Message("grab", "x"))
    assert "sender number" in notify._last.reason


def test_missing_fields_are_named():
    assert not SEND(cfg("http://127.0.0.1:9", recipients=""), Message("grab", "x"))
    assert "Recipients" in notify._last.reason
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "signal-cli-rest-api URL" in notify._last.reason


def test_a_non_http_server_is_refused():
    assert not SEND(cfg("file:///etc/passwd"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_the_apis_error_text_and_status_reach_the_reason():
    with CaptureServer() as srv:
        srv.reply("POST", "/v2/send", 400,
                  {"error": "Failed to send message: Unregistered user +447700900123"})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 400" in notify._last.reason
    assert "Unregistered user" in notify._last.reason


def test_the_test_button_checks_the_server_and_account_then_sends():
    with CaptureServer() as srv:
        srv.reply("GET", "/v1/about", 200, {"versions": ["v1", "v2"], "build": 2,
                                            "mode": "json-rpc", "version": "0.92",
                                            "capabilities": {}})
        srv.reply("GET", "/v1/accounts", 200, ["+4915112345678"])
        srv.reply("POST", "/v2/send", 201, {"timestamp": "1"})
        ok, detail = TEST(cfg(srv.url))
        calls = [(h.method, h.path) for h in srv.requests]
    assert ok and "json-rpc" in detail
    assert calls == [("GET", "/v1/about"), ("GET", "/v1/accounts"), ("POST", "/v2/send")]


def test_the_test_button_spots_a_sender_the_server_does_not_hold():
    with CaptureServer() as srv:
        srv.reply("GET", "/v1/about", 200, {"mode": "normal"})
        srv.reply("GET", "/v1/accounts", 200, ["+15550000000"])
        ok, detail = TEST(cfg(srv.url))
        sent = [h for h in srv.requests if h.method == "POST"]
    assert not ok and "no account for the sender number" in detail
    assert sent == []


def test_the_test_button_reports_a_server_that_is_not_there():
    ok, detail = TEST(cfg("http://127.0.0.1:9"))
    assert not ok and "did not answer" in detail
