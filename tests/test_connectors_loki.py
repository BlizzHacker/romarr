"""Grafana Loki connector: the push request Loki receives."""

from __future__ import annotations

import base64
import json
import time

from connector_harness import CaptureServer

from romarr import notify
from romarr.connectors import loki
from romarr.notify import Message

SEND = loki.CONNECTORS[0].send
TEST = loki.CONNECTORS[0].test


def cfg(url, **kw):
    return {"type": "loki", "name": "Loki", "url": url, **kw}


def grab():
    return Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo — from RetroWithin",
                   reasons=("+50 verified good dump [!]", "+40 region usa"),
                   url="https://r.example/#queue", platform="Super Nintendo")


def test_an_event_is_one_labelled_stream_with_a_nanosecond_stamp():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 204, "")
        before = time.time_ns()
        assert SEND(cfg(srv.url), grab())
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/loki/api/v1/push"
    assert hit.header("Content-Type") == "application/json"
    assert hit.header("Authorization") == "" and hit.header("X-Scope-OrgID") == ""
    (stream,) = hit.json["streams"]
    assert stream["stream"] == {"app": "romarr", "event": "grab"}
    ((stamp, line),) = stream["values"]
    assert isinstance(stamp, str) and before <= int(stamp) <= time.time_ns()
    assert json.loads(line) == {"level": "info", "title": "Grabbed Chrono Trigger (USA)",
                                "body": "Super Nintendo — from RetroWithin",
                                "reasons": "+50 verified good dump [!]; +40 region usa",
                                "platform": "Super Nintendo", "url": "https://r.example/#queue"}


def test_failures_and_bad_dumps_carry_their_level():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 204, "")
        SEND(cfg(srv.url), Message("failure", "Failed Zelda"))
        SEND(cfg(srv.url), Message("bad-dump", "Imported Mario"))
        lines = [json.loads(h.json["streams"][0]["values"][0][1]) for h in srv.requests]
        labels = [h.json["streams"][0]["stream"]["event"] for h in srv.requests]
    assert [x["level"] for x in lines] == ["error", "warning"]
    assert labels == ["failure", "bad-dump"]
    assert lines[0] == {"level": "error", "title": "Failed Zelda"}     # empty values left out


def test_a_full_push_url_is_used_as_given():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 204, "")
        assert SEND(cfg(srv.url + "/loki/api/v1/push/"), grab())
        path = srv.last.path
    assert path == "/loki/api/v1/push"


def test_basic_auth_and_tenant_headers():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 204, "")
        assert SEND(cfg(srv.url, user="123456", password="glc_secret", tenant="team-a"), grab())
        hit = srv.last
    expected = base64.b64encode(b"123456:glc_secret").decode()
    assert hit.header("Authorization") == f"Basic {expected}"
    assert hit.header("X-Scope-OrgID") == "team-a"


def test_a_bearer_token():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 204, "")
        assert SEND(cfg(srv.url, token="abc.def"), grab())
        auth = srv.last.header("Authorization")
    assert auth == "Bearer abc.def"


def test_settings_that_do_not_fit_are_refused_without_a_request():
    with CaptureServer() as srv:
        assert not SEND(cfg(srv.url, user="u", password="p", token="t"), grab())
        assert "not both" in notify._last.reason
        assert not SEND(cfg(srv.url, password="p"), grab())
        assert "both the user and the password" in notify._last.reason
        assert not SEND(cfg(srv.url, tenant="a|b"), grab())
        assert "tenant id" in notify._last.reason
        assert not SEND(cfg(srv.url, tenant=".."), grab())
        assert not srv.requests


def test_a_blocked_tenant_answering_260_is_not_delivered():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 260, "")
        assert not SEND(cfg(srv.url), grab())
    assert "HTTP 260" in notify._last.reason


def test_a_multi_tenant_loki_without_a_tenant_says_so():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 401, "no org id")
        assert not SEND(cfg(srv.url), grab())
    assert "tenant id" in notify._last.reason and "HTTP 401" in notify._last.reason


def test_a_server_error_carries_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 500, "boom")
        assert not SEND(cfg(srv.url), grab())
    assert "HTTP 500" in notify._last.reason


def test_missing_and_non_http_urls_are_refused():
    assert not SEND(cfg(""), grab())
    assert "address" in notify._last.reason
    assert not SEND(cfg("file:///etc/passwd"), grab())
    assert "http://" in notify._last.reason


def test_the_test_button_pushes_an_event_labelled_test():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 204, "")
        ok, detail = TEST(cfg(srv.url))
        stream = srv.last.json["streams"][0]
    assert ok and 'event="test"' in detail
    assert stream["stream"] == {"app": "romarr", "event": "test"}
    assert json.loads(stream["values"][0][1])["title"] == "ROMarr test notification"


def test_the_test_button_reports_a_refusal():
    with CaptureServer() as srv:
        srv.reply("POST", "/loki/api/v1/push", 403, {"message": "access denied"})
        ok, detail = TEST(cfg(srv.url))
    assert not ok and "HTTP 403" in detail


def test_a_down_loki_fails_without_raising():
    assert not SEND(cfg("http://127.0.0.1:9"), grab())
    assert "could not reach" in notify._last.reason
