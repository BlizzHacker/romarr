"""Hubitat connector: the Maker API requests a Hubitat hub receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import hubitat
from romarr.notify import Message

SEND = hubitat.CONNECTORS[0].send
TEST = hubitat.CONNECTORS[0].test


def cfg(url, **kw):
    return {"type": "hubitat", "name": "Hubitat",
            "url": f"{url}/apps/api/12/devices?access_token=abcd-1234", **kw}


def test_sets_a_hub_variable_in_the_path():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, variable="ROMarr"), Message("import", "Imported Chrono Trigger (USA)"))
        hits = list(srv.requests)
    assert len(hits) == 1
    hit = hits[0]
    assert hit.method == "GET"
    assert hit.path == "/apps/api/12/hubvariables/ROMarr/Imported%20Chrono%20Trigger%20%28USA%29"
    assert hit.query == {"access_token": "abcd-1234"}


def test_sends_a_device_command_with_the_text_as_its_argument():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, device="34"), Message("failure", "Failed Sonic", body="CRC mismatch"))
        hit = srv.last
    assert hit.path == "/apps/api/12/devices/34/deviceNotification/Failed%20Sonic%20%E2%80%94%20CRC%20mismatch"
    assert hit.query == {"access_token": "abcd-1234"}


def test_variable_and_device_both_get_the_event_in_that_order():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, variable="Last ROMarr", device="7", command="speak"),
                    Message("grab", "Grabbed Zelda"))
        paths = [h.path for h in srv.requests]
    assert paths == ["/apps/api/12/hubvariables/Last%20ROMarr/Grabbed%20Zelda",
                     "/apps/api/12/devices/7/speak/Grabbed%20Zelda"]


def test_commas_and_slashes_cannot_split_the_argument():
    shown = hubitat.text(Message("grab", "Grabbed Zelda, The / Link\\Past"))
    assert shown == "Grabbed Zelda - The - Link - Past"
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, device="7"), Message("grab", "A,B/C"))
        last_segment = srv.last.path.rsplit("/", 1)[1]
    assert last_segment == "A%20-%20B%20-%20C"


def test_text_is_cut_to_255_characters():
    shown = hubitat.text(Message("grab", "Grabbed " + "q" * 400))
    assert len(shown) == 255 and shown.endswith("…")


def test_a_cloud_url_keeps_its_hub_id():
    with CaptureServer() as srv:
        url = f"{srv.url}/api/0d1e2f3a-4b5c-6d7e-8f90-a1b2c3d4e5f6/apps/99/devices/all?access_token=tok"
        assert SEND({"type": "hubitat", "url": url, "device": "5"}, Message("grab", "x"))
        hit = srv.last
    assert hit.path == "/api/0d1e2f3a-4b5c-6d7e-8f90-a1b2c3d4e5f6/apps/99/devices/5/deviceNotification/x"
    assert hit.query == {"access_token": "tok"}


def test_a_url_without_the_app_path_or_token_is_refused_with_a_reason():
    cases = {
        "http://127.0.0.1:9/devices?access_token=a": "/apps/api/",
        "http://127.0.0.1:9/apps/api/12/devices": "access_token",
        "file:///apps/api/12/devices?access_token=a": "HTTPS",
        "http://hub.example/apps/api/12/devices?access_token=a": "HTTPS",
        "": "Maker API app page",
    }
    for url, words in cases.items():
        assert not SEND({"type": "hubitat", "url": url, "device": "1"}, Message("grab", "x"))
        assert words in notify._last.reason


def test_a_device_or_variable_is_needed_and_validated():
    with CaptureServer() as srv:
        assert not SEND(cfg(srv.url), Message("grab", "x"))
        assert "hub variable name, a device id" in notify._last.reason
        assert not SEND(cfg(srv.url, device="Kitchen"), Message("grab", "x"))
        assert "device id is a number" in notify._last.reason
        assert not SEND(cfg(srv.url, device="7", command="speak/../off"), Message("grab", "x"))
        assert "not a device command name" in notify._last.reason
        assert srv.requests == []


def test_a_refused_token_is_reported_with_its_status():
    with CaptureServer() as srv:
        srv.reply("GET", "/apps/api/12/", 401, {"error": True, "type": "AccessDenied"})
        assert not SEND(cfg(srv.url, device="7"), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason and "access token" in notify._last.reason
    assert notify._last.status == 401


def test_a_missing_variable_is_reported_with_its_status():
    with CaptureServer() as srv:
        srv.reply("GET", "/apps/api/12/hubvariables/", 404, "Not found")
        assert not SEND(cfg(srv.url, variable="Nope"), Message("grab", "x"))
    assert "HTTP 404" in notify._last.reason and "Nope" in notify._last.reason


def test_the_token_never_appears_in_the_reason():
    with CaptureServer() as srv:
        srv.reply("GET", "/apps/api/12/", 500, "boom")
        assert not SEND(cfg(srv.url, device="7"), Message("grab", "x"))
    assert "HTTP 500" in notify._last.reason
    assert "abcd-1234" not in notify._last.reason


def test_the_test_button_lists_devices_checks_the_variable_then_sends():
    with CaptureServer() as srv:
        srv.reply("GET", "/apps/api/12/devices", 200, [{"id": "7", "name": "Phone", "label": "Phone"}])
        srv.reply("GET", "/apps/api/12/hubvariables/", 200, {"name": "ROMarr", "type": "string"})
        ok, detail = TEST(cfg(srv.url, variable="ROMarr", device="7"))
        paths = [h.path for h in srv.requests]
    assert ok, detail
    assert "hub variable ROMarr" in detail and "deviceNotification on device 7" in detail
    # Title and body joined by an em dash; the body's comma became " - ".
    shown = ("ROMarr%20test%20notification%20%E2%80%94%20"
             "If%20you%20can%20read%20this%20-%20the%20connection%20works.")
    assert paths == ["/apps/api/12/devices", "/apps/api/12/hubvariables/ROMarr",
                     "/apps/api/12/hubvariables/ROMarr/" + shown,
                     "/apps/api/12/devices/7/deviceNotification/" + shown]


def test_the_test_button_names_a_device_maker_api_does_not_expose():
    with CaptureServer() as srv:
        srv.reply("GET", "/apps/api/12/devices", 200, [{"id": "1", "name": "Lamp"}])
        ok, detail = TEST(cfg(srv.url, device="7"))
        paths = [h.path for h in srv.requests]
    assert not ok and "Device 7" in detail and "Select it in the Maker API app" in detail
    assert paths == ["/apps/api/12/devices"]


def test_the_test_button_reports_a_variable_that_is_not_allowed():
    with CaptureServer() as srv:
        srv.reply("GET", "/apps/api/12/devices", 200, [])
        srv.reply("GET", "/apps/api/12/hubvariables/", 404, "Not found")
        ok, detail = TEST(cfg(srv.url, variable="ROMarr"))
    assert not ok and "HTTP 404" in detail and "Allow the variable" in detail


def test_an_unreachable_hub_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9", device="7"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
