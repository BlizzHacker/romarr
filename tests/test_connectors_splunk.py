"""Splunk connector: the HTTP Event Collector request and its answers."""

from __future__ import annotations

import time

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import splunk
from romarr.notify import Message

SEND = splunk.CONNECTORS[0].send
TEST = splunk.CONNECTORS[0].test
SUCCESS = {"text": "Success", "code": 0}


def cfg(url, **kw):
    return {"type": "splunk", "name": "Splunk", "url": url, "token": "11111111-2222-3333", **kw}


def grab():
    return Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                   reasons=("+50 verified good dump [!]",), platform="Super Nintendo")


def test_an_event_is_posted_with_the_splunk_token_and_envelope():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector/event", 200, SUCCESS)
        before = time.time()
        assert SEND(cfg(srv.url), grab())
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/services/collector/event"
    assert hit.header("Authorization") == "Splunk 11111111-2222-3333"
    body = hit.json
    assert before - 1 <= body["time"] <= time.time() + 1
    assert body["source"] == "romarr"
    assert "index" not in body and "sourcetype" not in body
    assert body["event"] == {"event": "grab", "title": "Grabbed Chrono Trigger (USA)",
                             "body": "Super Nintendo", "reasons": ["+50 verified good dump [!]"],
                             "platform": "Super Nintendo"}


def test_index_sourcetype_and_source_are_sent_when_set():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector/event", 200, SUCCESS)
        assert SEND(cfg(srv.url, index="games", sourcetype="_json", source="nas-romarr"), grab())
        body = srv.last.json
    assert (body["index"], body["sourcetype"], body["source"]) == ("games", "_json", "nas-romarr")


def test_a_pasted_collector_url_is_not_doubled():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector", 200, SUCCESS)
        assert SEND(cfg(srv.url + "/services/collector/event"), grab())
        assert SEND(cfg(srv.url + "/services/collector"), grab())
        paths = [h.path for h in srv.requests]
    assert paths == ["/services/collector/event", "/services/collector/event"]


def test_a_refused_token_is_named_with_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector/event", 403, {"text": "Invalid token", "code": 4})
        assert not SEND(cfg(srv.url), grab())
    assert "HEC token" in notify._last.reason
    assert "HTTP 403" in notify._last.reason and "Invalid token" in notify._last.reason


def test_a_wrong_index_is_reported():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector/event", 400, {"text": "Incorrect index", "code": 7})
        assert not SEND(cfg(srv.url, index="nope"), grab())
    assert "HTTP 400" in notify._last.reason and "Incorrect index" in notify._last.reason


def test_a_200_that_is_not_hec_is_not_delivered():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 200, "<html>Splunk Web login</html>")
        assert not SEND(cfg(srv.url), grab())
    assert "not as Splunk" in notify._last.reason


def test_a_non_zero_code_is_not_delivered():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector/event", 200, {"text": "Server is busy", "code": 9})
        assert not SEND(cfg(srv.url), grab())
    assert "Server is busy" in notify._last.reason and "code 9" in notify._last.reason


def test_a_server_error_carries_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector/event", 503, {"text": "Server is busy", "code": 9})
        assert not SEND(cfg(srv.url), grab())
    assert "HTTP 503" in notify._last.reason


def test_missing_fields_and_non_http_urls_are_refused():
    assert not SEND(cfg("http://127.0.0.1:9", token=""), grab())
    assert "token" in notify._last.reason
    assert not SEND(cfg(""), grab())
    assert "address" in notify._last.reason
    assert not SEND(cfg("file:///etc/passwd"), grab())
    assert "http://" in notify._last.reason


def test_the_test_button_sends_an_event_named_test():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector/event", 200, SUCCESS)
        ok, detail = TEST(cfg(srv.url, source="nas"))
        body = srv.last.json
    assert ok and "source=nas" in detail
    assert body["event"]["event"] == "test"
    assert body["event"]["title"] == "ROMarr test notification"


def test_the_test_button_reports_a_refused_token():
    with CaptureServer() as srv:
        srv.reply("POST", "/services/collector/event", 401, {"text": "Token is required", "code": 2})
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "HTTP 401" in detail


def test_a_down_collector_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9"), grab())
    assert "could not reach" in notify._last.reason
