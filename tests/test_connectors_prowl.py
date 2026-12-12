"""Prowl connector: the form Prowl's public API receives, and its XML answers."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import prowl
from romarr.notify import Message

SEND = prowl.CONNECTORS[0].send
KEY = "0123456789abcdef0123456789abcdef01234567"
KEY2 = "fedcba9876543210fedcba9876543210fedcba98"
SUCCESS = ('<?xml version="1.0" encoding="UTF-8"?>\n<prowl>\n'
           '<success code="200" remaining="999" resetdate="1700003600" />\n</prowl>')


def error(code, text):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<prowl>\n'
            f'<error code="{code}">{text}</error>\n</prowl>')


@pytest.fixture
def srv(monkeypatch):
    with CaptureServer() as server:
        monkeypatch.setattr(prowl, "API", server.url + "/publicapi")
        server.reply("POST", "/publicapi/add", 200, SUCCESS, "text/xml")
        yield server


def cfg(**kw):
    return {"type": "prowl", "name": "Prowl", "key": KEY, **kw}


def test_posts_the_add_form_with_application_event_and_description(srv):
    msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                  reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
    assert SEND(cfg(priority="1"), msg)
    hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/publicapi/add")
    assert hit.header("Content-Type") == "application/x-www-form-urlencoded"
    assert hit.form == {"apikey": KEY, "application": "ROMarr",
                        "event": "Grabbed Chrono Trigger (USA)",
                        "description": "Super Nintendo\n+50 verified good dump [!]",
                        "priority": "1", "url": "https://r.example/#queue"}


def test_several_keys_go_comma_separated_and_priority_defaults_to_normal(srv):
    assert SEND(cfg(key=f"{KEY}, {KEY2}"), Message("import", "Imported Metroid"))
    form = srv.last.form
    assert form["apikey"] == f"{KEY},{KEY2}"
    assert form["priority"] == "0"
    assert "description" not in form and "url" not in form


def test_prowls_byte_limits_are_kept_and_a_too_long_link_is_left_out(srv):
    msg = Message("grab", "é" * 2000, body="ü" * 20000, url="https://r.example/" + "a" * 600)
    assert SEND(cfg(), msg)
    form = srv.last.form
    assert len(form["event"].encode()) <= prowl.EVENT_BYTES
    assert len(form["description"].encode()) <= prowl.DESCRIPTION_BYTES
    assert form["event"].endswith("…") and "�" not in form["event"]
    assert "url" not in form


def test_an_error_answer_reports_prowls_code_text_and_a_hint(srv):
    srv.reply("POST", "/publicapi/add", 401, error(401, "Invalid API key(s)."), "text/xml")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "code 401" in notify._last.reason
    assert "Invalid API key(s)." in notify._last.reason
    assert "check the API key" in notify._last.reason
    assert notify._last.status == 401


def test_the_hourly_limit_is_explained(srv):
    srv.reply("POST", "/publicapi/add", 406, error(406, "Not acceptable."), "text/xml")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "code 406" in notify._last.reason and "for the hour" in notify._last.reason


def test_a_non_xml_server_error_still_names_the_status(srv):
    srv.reply("POST", "/publicapi/add", 502, "<html>Bad gateway</html>", "text/html")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 502" in notify._last.reason


def test_an_answer_with_an_entity_declaration_is_not_expanded(srv):
    bomb = ('<?xml version="1.0"?><!DOCTYPE p [<!ENTITY a "aaaaaaaaaa">]>'
            '<prowl><error code="400">&a;&a;</error></prowl>')
    srv.reply("POST", "/publicapi/add", 400, bomb, "text/xml")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "HTTP 400" in notify._last.reason and "aaaa" not in notify._last.reason


def test_a_missing_or_malformed_key_is_refused_before_sending(srv):
    for key in ("", "abc", KEY + "0", "g" * 40):
        assert not SEND(cfg(key=key), Message("grab", "x"))
        assert "API key" in notify._last.reason
    assert srv.requests == []


def test_a_priority_outside_minus_two_to_two_is_refused(srv):
    for priority in ("3", "-3", "high", "1.5"):
        assert not SEND(cfg(priority=priority), Message("grab", "x"))
        assert "-2 to 2" in notify._last.reason
    assert srv.requests == []


def test_the_api_is_https_and_a_down_api_does_not_raise(monkeypatch):
    assert prowl.API.startswith("https://")
    monkeypatch.setattr(prowl, "API", "http://127.0.0.1:9/publicapi")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "could not reach Prowl" in notify._last.reason


def test_a_non_http_api_address_is_never_opened(monkeypatch):
    monkeypatch.setattr(prowl, "API", "file:///etc")
    assert not SEND(cfg(), Message("grab", "x"))
    assert "could not reach Prowl" in notify._last.reason
