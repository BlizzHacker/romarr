"""ioBroker connector: the simple-api requests ioBroker receives."""

from __future__ import annotations

import base64

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import iobroker
from romarr.notify import Message

SEND = iobroker.CONNECTORS[0].send
TEST = iobroker.CONNECTORS[0].test


def cfg(url, **kw):
    return {"type": "iobroker", "name": "ioBroker", "url": url, "state": "0_userdata.0.romarr", **kw}


def test_sets_the_state_to_the_title_and_body_as_a_string():
    msg = Message("import", "Imported 1942 (Japan)", body="Famicom — verified")
    with CaptureServer() as srv:
        srv.reply("GET", "/set/", 200, {"id": "0_userdata.0.romarr", "value": "x"})
        assert SEND(cfg(srv.url), msg)
        hits = list(srv.requests)
    assert len(hits) == 1
    hit = hits[0]
    assert hit.method == "GET"
    assert hit.path == "/set/0_userdata.0.romarr"
    assert hit.query == {"value": "Imported 1942 (Japan) — Famicom — verified", "type": "string"}
    assert "ack" not in hit.query
    assert hit.header("Authorization") == ""


def test_a_login_goes_in_a_basic_header_not_the_url():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, user="admin", password="iobroker"), Message("grab", "x"))
        hit = srv.last
    assert hit.header("Authorization") == "Basic " + base64.b64encode(b"admin:iobroker").decode()
    assert "user" not in hit.query and "pass" not in hit.query


def test_special_characters_are_percent_encoded():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, state="javascript.0.ROMarr#1"), Message("grab", "A & B / C?"))
        hit = srv.last
    assert hit.path == "/set/javascript.0.ROMarr%231"
    assert hit.query["value"] == "A & B / C?"


def test_a_long_title_is_cut_with_an_ellipsis():
    shown = iobroker.text(Message("grab", "Grabbed " + "z" * 500))
    assert len(shown) == 255 and shown.endswith("…")


def test_a_missing_state_is_reported_with_its_status():
    with CaptureServer() as srv:
        srv.reply("GET", "/set/", 404, {"error": "datapoint \"0_userdata.0.romarr\" not found"})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 404" in notify._last.reason
    assert "create it first" in notify._last.reason
    assert notify._last.status == 404


def test_a_refused_login_asks_for_user_and_password():
    with CaptureServer() as srv:
        srv.reply("GET", "/set/", 401, "Unauthorized")
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason and "authentication" in notify._last.reason


def test_missing_and_invalid_fields_are_named():
    assert not SEND(cfg("http://127.0.0.1:9", state=""), Message("grab", "x"))
    assert "state ID" in notify._last.reason
    assert not SEND({"type": "iobroker", "state": "a.b"}, Message("grab", "x"))
    assert "simple-api URL" in notify._last.reason
    with CaptureServer() as srv:
        for bad in ("0_userdata.0.rom arr", "0_userdata.0.*"):
            assert not SEND(cfg(srv.url, state=bad), Message("grab", "x"))
            assert "full ID" in notify._last.reason
        assert srv.requests == []


def test_a_non_http_address_is_refused():
    for url in ("file:///etc/passwd", "ftp://iobroker", "iobroker:8087"):
        assert not SEND(cfg(url), Message("grab", "x"))
        assert "http://" in notify._last.reason


def test_the_test_button_reads_the_state_then_writes_a_test_value():
    with CaptureServer() as srv:
        srv.reply("GET", "/get/", 200, {"_id": "0_userdata.0.romarr", "type": "state",
                                       "common": {"type": "string", "name": "ROMarr"}, "val": ""})
        ok, detail = TEST(cfg(srv.url))
        hits = [(h.path, h.query.get("value", "")) for h in srv.requests]
    assert ok, detail
    assert hits[0] == ("/get/0_userdata.0.romarr", "")
    assert hits[1][0] == "/set/0_userdata.0.romarr"
    assert hits[1][1].startswith("ROMarr test notification")


def test_the_test_button_refuses_a_number_state():
    with CaptureServer() as srv:
        srv.reply("GET", "/get/", 200, {"common": {"type": "number"}, "val": 3})
        ok, detail = TEST(cfg(srv.url))
        paths = [h.path for h in srv.requests]
    assert not ok and "number state" in detail
    assert paths == ["/get/0_userdata.0.romarr"]


def test_the_test_button_reports_a_missing_state():
    with CaptureServer() as srv:
        srv.reply("GET", "/get/", 404, {"error": "not found"})
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "HTTP 404" in detail and "0_userdata.0.romarr" in detail


def test_an_unreachable_server_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
