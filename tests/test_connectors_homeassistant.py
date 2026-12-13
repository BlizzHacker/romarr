"""Home Assistant connector: the requests Home Assistant's REST API receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import homeassistant
from romarr.connectors._base import as_dict
from romarr.notify import Message

SEND = homeassistant.CONNECTORS[0].send
TEST = homeassistant.CONNECTORS[0].test


def cfg(url, **kw):
    return {"type": "homeassistant", "name": "HA", "url": url, "token": "llat-abc", **kw}


def imported():
    return Message("import", "Imported Chrono Trigger (USA)",
                   body="Super Nintendo — verified against DAT as Chrono Trigger (USA)",
                   reasons=("+50 verified good dump [!]",), url="https://r.example/#history",
                   platform="snes", external_request_id="req-7", assets=("cover.png",))


def test_fires_the_romarr_event_with_the_structured_event_as_data():
    msg = imported()
    with CaptureServer() as srv:
        srv.reply("POST", "/api/events/", 200, {"message": "Event romarr_import fired."})
        assert SEND(cfg(srv.url), msg)
        hits = list(srv.requests)
    assert len(hits) == 1
    hit = hits[0]
    assert hit.method == "POST"
    assert hit.path == "/api/events/romarr_import"
    assert hit.header("Authorization") == "Bearer llat-abc"
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == as_dict(msg)
    assert hit.json["platform"] == "snes" and hit.json["assets"] == ["cover.png"]


def test_dashes_in_the_event_name_become_underscores():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url), Message("bad-dump", "Imported Sonic (World)"))
        assert srv.last.path == "/api/events/romarr_bad_dump"
    assert homeassistant.event_type("bad-dump") == "romarr_bad_dump"
    assert homeassistant.event_type("Weird Event!") == "romarr_weirdevent"


def test_with_an_entity_the_state_is_the_title_and_the_attributes_are_the_event():
    msg = imported()
    with CaptureServer() as srv:
        srv.reply("POST", "/api/states/", 201, {"entity_id": "sensor.romarr"})
        assert SEND(cfg(srv.url, entity="sensor.romarr"), msg)
        hits = list(srv.requests)
    assert [h.path for h in hits] == ["/api/events/romarr_import", "/api/states/sensor.romarr"]
    state = hits[1].json
    assert state == {"state": "Imported Chrono Trigger (USA)", "attributes": as_dict(msg)}
    assert hits[1].header("Authorization") == "Bearer llat-abc"


def test_a_long_title_is_cut_to_home_assistants_255_characters():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, entity="sensor.romarr"), Message("grab", "Grabbed " + "x" * 400))
        state = srv.last.json["state"]
    assert len(state) == 255 and state.endswith("…")


def test_an_upper_case_entity_is_lower_cased_and_a_bad_one_is_refused():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, entity="Sensor.ROMarr"), Message("grab", "x"))
        assert srv.last.path == "/api/states/sensor.romarr"
        before = len(srv.requests)
        for bad in ("romarr", "sensor.rom arr", "sensor._romarr", "sensor.rom__arr", "a.b.c"):
            assert not SEND(cfg(srv.url, entity=bad), Message("grab", "x"))
            assert "entity id like sensor.romarr" in notify._last.reason
        assert len(srv.requests) == before


def test_the_api_root_pasted_as_the_address_still_works():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + "/api/"), Message("grab", "x"))
        assert srv.last.path == "/api/events/romarr_grab"


def test_missing_fields_are_named():
    assert not SEND(cfg("http://127.0.0.1:9", token=""), Message("grab", "x"))
    assert "long-lived access token" in notify._last.reason
    assert not SEND({"type": "homeassistant", "token": "t"}, Message("grab", "x"))
    assert "server URL" in notify._last.reason


def test_a_non_http_address_is_refused():
    for url in ("file:///etc/passwd", "ftp://ha.local", "homeassistant.local:8123"):
        assert not SEND(cfg(url), Message("grab", "x"))
        assert "http://" in notify._last.reason


def test_a_server_error_is_reported_with_its_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/events/", 500, "500 Internal Server Error")
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 500" in notify._last.reason
    assert notify._last.status == 500


def test_a_refused_token_says_the_user_must_be_an_administrator():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/events/", 401, "401: Unauthorized")
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason
    assert "administrator" in notify._last.reason


def test_a_failed_state_update_says_the_event_was_already_fired():
    with CaptureServer() as srv:
        srv.reply("POST", "/api/states/", 400, {"message": "Invalid entity ID specified."})
        assert not SEND(cfg(srv.url, entity="sensor.romarr"), Message("grab", "x"))
    assert "HTTP 400" in notify._last.reason
    assert "Invalid entity ID specified." in notify._last.reason
    assert "event was fired" in notify._last.reason


def test_the_test_button_checks_the_api_then_fires_romarr_test():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/", 200, {"message": "API running."})
        ok, detail = TEST(cfg(srv.url, entity="sensor.romarr"))
        hits = list(srv.requests)
    assert ok, detail
    assert "romarr_test" in detail and "sensor.romarr" in detail
    assert [(h.method, h.path) for h in hits] == [
        ("GET", "/api/"), ("POST", "/api/events/romarr_test"), ("POST", "/api/states/sensor.romarr")]
    assert hits[0].header("Authorization") == "Bearer llat-abc"
    assert hits[1].json["event"] == "test"
    assert hits[2].json["state"] == "ROMarr test notification"


def test_the_test_button_refuses_something_that_is_not_home_assistant():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/", 200, {"status": "ok"})
        ok, detail = TEST(cfg(srv.url))
        methods = [h.method for h in srv.requests]
    assert not ok and "API running." in detail
    assert methods == ["GET"]


def test_the_test_button_reports_a_refused_token():
    with CaptureServer() as srv:
        srv.reply("GET", "/api/", 401, "401: Unauthorized")
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "HTTP 401" in detail and "token" in detail


def test_an_unreachable_server_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
