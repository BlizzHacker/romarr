"""Bark connector: the request a bark-server receives."""

from __future__ import annotations

import pytest
from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import bark
from romarr.notify import Message

SEND = bark.CONNECTORS[0].send
OK = {"code": 200, "message": "success", "timestamp": 1700000000}


def cfg(url="", **kw):
    return {"type": "bark", "name": "Bark", "url": url, "key": "AbCdEf123", **kw}


def test_posts_json_to_push_with_the_device_key_in_the_body():
    with CaptureServer() as srv:
        srv.reply("POST", "/push", 200, OK)
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url, group="Retro", sound="minuet"), msg)
        hit = srv.last
    assert (hit.method, hit.path) == ("POST", "/push")
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {"device_key": "AbCdEf123", "title": "Grabbed Chrono Trigger (USA)",
                        "body": "Super Nintendo\n+50 verified good dump [!]",
                        "group": "Retro", "sound": "minuet",
                        "url": "https://r.example/#queue"}


def test_an_empty_server_uses_the_public_one(monkeypatch):
    with CaptureServer() as srv:
        monkeypatch.setattr(bark, "API", srv.url)
        assert SEND(cfg(), Message("import", "Imported Metroid"))
        push = srv.last.json
    assert srv.last.path == "/push"
    assert push["group"] == "ROMarr"
    assert push["body"] == "Imported Metroid" and "title" not in push
    assert "sound" not in push and "url" not in push


def test_the_default_public_server_is_https():
    assert bark.API == "https://api.day.app"


def test_the_whole_address_from_the_app_can_be_pasted():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + "/AbCdEf123/"), Message("grab", "x"))
        assert srv.last.path == "/push"


def test_long_text_is_cut_inside_apples_limit_without_breaking_characters():
    with CaptureServer() as srv:
        SEND(cfg(srv.url), Message("grab", "ゲーム" * 200, body="ポケモン" * 2000))
        push = srv.last.json
    assert len(push["title"].encode()) <= bark.TITLE_BYTES
    assert len(push["body"].encode()) <= bark.BODY_BYTES
    assert push["body"].endswith("…") and "�" not in push["body"]


def test_a_missing_key_is_named():
    assert not SEND(cfg(key=""), Message("grab", "x"))
    assert "device key" in notify._last.reason


def test_a_non_http_server_is_refused():
    assert not SEND(cfg("ftp://bark.example.com"), Message("grab", "x"))
    assert "http://" in notify._last.reason


@pytest.mark.parametrize("status", [400, 500])
def test_a_server_error_names_the_status_and_barks_message(status):
    with CaptureServer() as srv:
        srv.reply("POST", "/push", status,
                  {"code": status, "message": "failed to get device token", "timestamp": 1})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert f"HTTP {status}" in notify._last.reason
    assert "failed to get device token" in notify._last.reason


def test_a_refusal_inside_a_200_answer_is_still_a_failure():
    with CaptureServer() as srv:
        srv.reply("POST", "/push", 200, {"code": 400, "message": "device key is empty"})
        assert not SEND(cfg(srv.url), Message("grab", "x"))
    assert "code 400" in notify._last.reason and "device key is empty" in notify._last.reason


def test_a_down_server_does_not_raise():
    assert not SEND(cfg("http://127.0.0.1:9"), Message("grab", "x"))
    assert "could not reach" in notify._last.reason
