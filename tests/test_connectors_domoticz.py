"""Domoticz connector: the JSON API calls Domoticz receives."""

from __future__ import annotations

import base64

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import domoticz
from romarr.notify import Message

SEND = domoticz.CONNECTORS[0].send
TEST = domoticz.CONNECTORS[0].test

OK = {"status": "OK", "title": "Update Device"}


def cfg(url, **kw):
    return {"type": "domoticz", "name": "Domoticz", "url": url, "user": "romarr",
            "password": "pa:ss", "idx": "42", **kw}


def test_updates_the_text_device_with_title_and_body():
    msg = Message("import", "Imported Chrono Trigger (USA)", body="Super Nintendo — verified")
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, OK)
        assert SEND(cfg(srv.url), msg)
        hits = list(srv.requests)
    assert len(hits) == 1
    hit = hits[0]
    assert hit.method == "GET" and hit.path == "/json.htm"
    assert hit.query == {"type": "command", "param": "udevice", "idx": "42", "nvalue": "0",
                         "svalue": "Imported Chrono Trigger (USA) — Super Nintendo — verified"}
    assert hit.header("Authorization") == "Basic " + base64.b64encode(b"romarr:pa:ss").decode()


def test_spaces_are_percent_encoded_not_plus_signs():
    # Domoticz's own web server reads %20 as a space; a + could stay a plus sign.
    url = domoticz._url("http://domoticz:8080", param="udevice", svalue="A+B & C/D")
    assert url == ("http://domoticz:8080/json.htm?type=command&param=udevice"
                   "&svalue=A%2BB%20%26%20C%2FD")
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, OK)
        assert SEND(cfg(srv.url), Message("grab", "Grabbed A+B & C"))
        assert srv.last.query["svalue"] == "Grabbed A+B & C"


def test_without_a_user_no_authorization_header_is_sent():
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, OK)
        assert SEND(cfg(srv.url, user="", password=""), Message("grab", "x"))
        assert srv.last.header("Authorization") == ""


def test_long_text_is_cut_and_multiline_bodies_become_one_line():
    body = "line one\nline two\n\n   line three"
    assert domoticz.text(Message("failure", "Failed X", body=body)) == \
        "Failed X — line one — line two — line three"
    long = domoticz.text(Message("grab", "Grabbed " + "y" * 600))
    assert len(long) == 255 and long.endswith("…")


def test_log_adds_a_log_message_with_an_error_level_for_failures():
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, OK)
        assert SEND(cfg(srv.url, log="yes"), Message("failure", "Failed Sonic", body="CRC mismatch"))
        assert SEND(cfg(srv.url, log="yes"), Message("import", "Imported Sonic"))
        queries = [h.query for h in srv.requests]
    assert [q["param"] for q in queries] == ["udevice", "addlogmessage", "udevice", "addlogmessage"]
    assert queries[1] == {"type": "command", "param": "addlogmessage",
                          "message": "ROMarr: Failed Sonic — CRC mismatch", "level": "4"}
    assert queries[3]["level"] == "2"


def test_an_err_status_is_a_failure_even_with_http_200():
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, {"status": "ERR", "message": "Device not found"})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "status ERR" in notify._last.reason and "Device not found" in notify._last.reason


def test_an_answer_that_is_not_domoticz_json_is_a_failure():
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, "<html>login</html>")
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "not with Domoticz's JSON" in notify._last.reason


def test_a_refused_login_explains_basic_auth_over_http():
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 401, "Unauthorized")
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason
    assert "Allow Basic Authentication over plain HTTP" in notify._last.reason
    assert notify._last.status == 401


def test_a_server_error_reports_its_status():
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 500, "boom")
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 500" in notify._last.reason


def test_missing_and_invalid_fields_are_named_without_a_request():
    assert not SEND(cfg("http://127.0.0.1:9", idx=""), Message("grab", "x"))
    assert "device idx" in notify._last.reason
    assert not SEND({"type": "domoticz", "idx": "4"}, Message("grab", "x"))
    assert "server URL" in notify._last.reason
    with CaptureServer() as srv:
        assert not SEND(cfg(srv.url, idx="Kitchen text"), Message("grab", "x"))
        assert "Idx column" in notify._last.reason
        assert srv.requests == []


def test_a_non_http_address_is_refused():
    for url in ("file:///etc/passwd", "ftp://domoticz", "domoticz:8080"):
        assert not SEND(cfg(url), Message("grab", "x"))
        assert "http://" in notify._last.reason


def test_the_test_button_checks_version_and_device_then_sends():
    # Every call goes to /json.htm, so one answer carries what each call reads:
    # getversion its version, getdevices its result, udevice its status.
    answer = {"status": "OK", "title": "GetVersion", "version": "2024.7",
              "result": [{"idx": "42", "Name": "ROMarr", "Type": "General", "SubType": "Text"}]}
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, answer)
        ok, detail = TEST(cfg(srv.url))
        queries = [h.query for h in srv.requests]
    assert ok, detail
    assert "ROMarr" in detail and "2024.7" in detail
    assert [q["param"] for q in queries] == ["getversion", "getdevices", "udevice"]
    assert queries[1] == {"type": "command", "param": "getdevices", "rid": "42"}
    assert queries[2]["svalue"].startswith("ROMarr test notification")


def test_the_test_button_refuses_a_device_that_is_not_text():
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, {"status": "OK", "title": "Devices", "result": [
            {"idx": "42", "Name": "Lamp", "Type": "Light/Switch", "SubType": "Switch"}]})
        ok, detail = TEST(cfg(srv.url))
        params = [h.query["param"] for h in srv.requests]
    assert not ok and "Light/Switch" in detail and "Text" in detail
    assert "udevice" not in params


def test_the_test_button_reports_an_unknown_idx():
    with CaptureServer() as srv:
        srv.reply("GET", "/json.htm", 200, {"status": "OK", "title": "Devices"})
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "no device with idx 42" in detail


def test_an_unreachable_server_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
