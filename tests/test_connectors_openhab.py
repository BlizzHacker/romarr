"""openHAB connector: the commands openHAB's REST API receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import openhab
from romarr.notify import Message

SEND = openhab.CONNECTORS[0].send
TEST = openhab.CONNECTORS[0].test


def cfg(url, **kw):
    return {"type": "openhab", "name": "openHAB", "url": url, "token": "oh.romarr.abc",
            "item": "ROMarr_Last", **kw}


def test_posts_the_title_as_a_plain_text_command():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url), Message("import", "Imported Pokémon Red (USA)", body="Game Boy"))
        hits = list(srv.requests)
    assert len(hits) == 1
    hit = hits[0]
    assert hit.method == "POST"
    assert hit.path == "/rest/items/ROMarr_Last"
    assert hit.header("Authorization") == "Bearer oh.romarr.abc"
    assert hit.header("Content-Type") == "text/plain; charset=utf-8"
    assert hit.body == "Imported Pokémon Red (USA)".encode("utf-8")


def test_the_event_item_gets_the_event_name_first():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, event_item="ROMarr_Event"), Message("bad-dump", "Imported Sonic"))
        hits = [(h.path, h.text) for h in srv.requests]
    assert hits == [("/rest/items/ROMarr_Event", "bad-dump"), ("/rest/items/ROMarr_Last", "Imported Sonic")]


def test_without_a_token_no_authorization_header_is_sent():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url, token=""), Message("grab", "x"))
        assert srv.last.header("Authorization") == ""


def test_the_rest_root_pasted_as_the_address_still_works():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + "/rest/"), Message("grab", "x"))
        assert srv.last.path == "/rest/items/ROMarr_Last"


def test_missing_fields_are_named():
    assert not SEND(cfg("http://127.0.0.1:9", item=""), Message("grab", "x"))
    assert "item name" in notify._last.reason
    assert not SEND({"type": "openhab", "item": "ROMarr_Last"}, Message("grab", "x"))
    assert "server URL" in notify._last.reason


def test_a_label_instead_of_an_item_name_is_refused_without_a_request():
    with CaptureServer() as srv:
        for bad in ("ROMarr Last", "1st_Item", "ROMarr-Last", "../items"):
            assert not SEND(cfg(srv.url, item=bad), Message("grab", "x"))
            assert "not an openHAB item name" in notify._last.reason
        assert not SEND(cfg(srv.url, event_item="Event Item"), Message("grab", "x"))
        assert srv.requests == []


def test_a_non_http_address_is_refused():
    for url in ("file:///etc/passwd", "ftp://openhab", "openhab:8080"):
        assert not SEND(cfg(url), Message("grab", "x"))
        assert "http://" in notify._last.reason


def test_a_missing_item_is_reported_with_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/rest/items/", 404, {"error": {"message": "Item ROMarr_Last does not exist!"}})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 404" in notify._last.reason
    assert "no item named ROMarr_Last" in notify._last.reason
    assert notify._last.status == 404


def test_a_refused_token_points_at_api_security():
    with CaptureServer() as srv:
        srv.reply("POST", "/rest/items/", 401, "")
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason and "Implicit User Role" in notify._last.reason


def test_a_failed_event_item_stops_before_the_title():
    with CaptureServer() as srv:
        srv.reply("POST", "/rest/items/ROMarr_Event", 500, "boom")
        assert not SEND(cfg(srv.url, event_item="ROMarr_Event"), Message("grab", "x"))
        paths = [h.path for h in srv.requests]
    assert paths == ["/rest/items/ROMarr_Event"]
    assert "HTTP 500" in notify._last.reason


def test_the_test_button_checks_the_items_then_sends_a_test_command():
    with CaptureServer() as srv:
        srv.reply("GET", "/rest/items/", 200, {"name": "ROMarr_Last", "type": "String", "state": "NULL"})
        ok, detail = TEST(cfg(srv.url, event_item="ROMarr_Event"))
        hits = [(h.method, h.path, h.text) for h in srv.requests]
    assert ok, detail
    assert hits == [
        ("GET", "/rest/items/ROMarr_Event", ""), ("GET", "/rest/items/ROMarr_Last", ""),
        ("POST", "/rest/items/ROMarr_Event", "test"),
        ("POST", "/rest/items/ROMarr_Last", "ROMarr test notification"),
    ]


def test_the_test_button_refuses_an_item_that_is_not_a_string():
    with CaptureServer() as srv:
        srv.reply("GET", "/rest/items/", 200, {"name": "ROMarr_Last", "type": "Number:Temperature"})
        ok, detail = TEST(cfg(srv.url))
        methods = [h.method for h in srv.requests]
    assert not ok and "Number:Temperature" in detail and "String item" in detail
    assert methods == ["GET"]


def test_the_test_button_reports_a_missing_item():
    with CaptureServer() as srv:
        srv.reply("GET", "/rest/items/", 404, {"error": {"message": "Item not found"}})
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "HTTP 404" in detail and "ROMarr_Last" in detail


def test_the_test_button_refuses_something_that_is_not_openhab():
    with CaptureServer() as srv:
        srv.reply("GET", "/", 200, "<html>router login</html>")
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "openHAB's REST API" in detail


def test_an_unreachable_server_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
