"""InfluxDB connector: the write request and the line protocol it carries."""

from __future__ import annotations

import time

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import influxdb
from romarr.notify import Message

SEND = influxdb.CONNECTORS[0].send
TEST = influxdb.CONNECTORS[0].test


def cfg(url, **kw):
    return {"type": "influxdb", "name": "InfluxDB", "url": url, "token": "tok-123",
            "org": "home", "bucket": "romarr", **kw}


def test_an_event_is_one_point_written_with_the_token():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/v2/write", 204, "")
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", platform="Super Nintendo")
        before = int(time.time())
        assert SEND(cfg(srv.url), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/api/v2/write"
    assert hit.query == {"org": "home", "bucket": "romarr", "precision": "s"}
    assert hit.header("Authorization") == "Token tok-123"
    assert hit.header("Content-Type") == "text/plain; charset=utf-8"
    point, stamp = hit.text.rsplit(" ", 1)
    assert point == ('romarr_event,event=grab,platform=Super\\ Nintendo '
                     'title="Grabbed Chrono Trigger (USA)",count=1i')
    assert before <= int(stamp) <= int(time.time())


def test_tag_and_string_values_are_escaped():
    msg = Message("bad-dump", 'Imported "Mario" C:\\roms\nline two', platform="Sega, Inc=Mega Drive\\")
    text = influxdb.line("romarr_event", msg, 1765530000)
    assert text == ('romarr_event,event=bad-dump,platform=Sega\\,\\ Inc\\=Mega\\ Drive\\\\ '
                    'title="Imported \\"Mario\\" C:\\\\roms line two",count=1i 1765530000')
    assert "\n" not in text


def test_an_empty_platform_leaves_the_tag_out():
    text = influxdb.line("romarr_event", Message("update", "ROMarr 9 is available"), 1)
    assert text == 'romarr_event,event=update title="ROMarr 9 is available",count=1i 1'


def test_an_empty_org_is_not_sent():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/v2/write", 204, "")
        assert SEND(cfg(srv.url, org=""), Message("grab", "x"))
        query = srv.last.query
    assert query == {"bucket": "romarr", "precision": "s"}


def test_a_refused_token_is_named_with_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/v2/write", 401, {"code": "unauthorized", "message": "unauthorized access"})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "token" in notify._last.reason and "HTTP 401" in notify._last.reason


def test_a_missing_bucket_reports_influxdbs_message():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/v2/write", 404, {"code": "not found", "message": 'bucket "romarr" not found'})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 404" in notify._last.reason and 'bucket "romarr" not found' in notify._last.reason


def test_missing_fields_and_non_http_urls_are_refused():
    assert not SEND(cfg("http://127.0.0.1:9", bucket=""), Message("grab", "x"))
    assert "bucket" in notify._last.reason
    assert not SEND(cfg("http://127.0.0.1:9", token=""), Message("grab", "x"))
    assert "API token" in notify._last.reason
    assert not SEND(cfg("file:///etc/passwd"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_the_test_button_pings_then_writes_to_its_own_measurement():
    with CaptureServer() as srv:
        srv.reply("GET", "/ping", 204, "")
        srv.reply("POST", "/api/v2/write", 204, "")
        ok, detail = TEST(cfg(srv.url))
        hits = [(h.method, h.path) for h in srv.requests]
        body = srv.last.text
        ping_auth = srv.requests[0].header("Authorization")
    assert ok and "romarr_test" in detail
    assert hits == [("GET", "/ping"), ("POST", "/api/v2/write")]
    assert ping_auth == "Token tok-123"
    assert body.startswith('romarr_test,event=test title="ROMarr test notification",count=1i ')


def test_the_test_button_stops_when_influxdb_does_not_answer():
    with CaptureServer() as srv:
        srv.reply("GET", "/ping", 503, "")
        ok, detail = TEST(cfg(srv.url))
        hits = [h.path for h in srv.requests]
    assert not ok and "HTTP 503" in detail
    assert hits == ["/ping"]


def test_the_test_button_reports_a_refused_write():
    with CaptureServer() as srv:
        srv.reply("GET", "/ping", 204, "")
        srv.reply("POST", "/api/v2/write", 401, {"code": "unauthorized", "message": "unauthorized access"})
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "refused the test write" in detail and "HTTP 401" in detail


def test_a_down_server_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
