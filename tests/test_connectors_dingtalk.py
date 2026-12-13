"""DingTalk connector: the request a custom robot's webhook receives."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import urllib.parse

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import dingtalk
from romarr.notify import Message, Notifier

CONNECTOR = dingtalk.CONNECTORS[0]
SEND = CONNECTOR.send
ZW = "\N{ZERO WIDTH SPACE}"
SENT = {"errcode": 0, "errmsg": "ok"}


def cfg(url, **kw):
    return {"type": "dingtalk", "name": "DingTalk", "url": url, **kw}


def hook(srv):
    return srv.url + "/robot/send?access_token=t0k3n"


def dingtalk_sign(timestamp: str, secret: str) -> str:
    """DingTalk's documented recipe, before URL encoding, written out again."""
    string_to_sign = "{}\n{}".format(timestamp, secret)
    hmac_code = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"),
                         digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def test_posts_a_markdown_message():
    with CaptureServer() as srv:
        srv.reply("POST", "/robot/send", 200, SENT)
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(hook(srv)), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/robot/send"
    assert hit.query == {"access_token": "t0k3n"}
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {
        "msgtype": "markdown",
        "markdown": {"title": "Grabbed Chrono Trigger (USA)",
                     "text": "**Grabbed Chrono Trigger (USA)**\n\nSuper Nintendo\n\n"
                             "- +50 verified good dump [!]\n\n"
                             "Sent by ROMarr · [Open](https://r.example/#queue)"},
        "at": {"isAtAll": False}}
    assert notify._last.reason == ""


def test_a_signing_secret_adds_timestamp_and_sign_to_the_query():
    with CaptureServer() as srv:
        assert SEND(cfg(hook(srv), secret="SECabc123"), Message("import", "Imported x"))
        query = srv.last.query
    assert query["access_token"] == "t0k3n"
    assert abs(int(query["timestamp"]) / 1000 - time.time()) < 60
    assert query["sign"] == dingtalk_sign(query["timestamp"], "SECabc123")


def test_the_sign_is_url_encoded_and_replaces_an_old_one():
    url = dingtalk.signed("https://oapi.dingtalk.com/robot/send?access_token=t"
                          "&timestamp=1&sign=old", "SECabc123", now=1_700_000_000)
    expected = urllib.parse.quote_plus(dingtalk_sign("1700000000000", "SECabc123"))
    assert url == ("https://oapi.dingtalk.com/robot/send?access_token=t"
                   f"&timestamp=1700000000000&sign={expected}")


def test_markup_links_and_images_are_defused():
    title = "![x](https://tracker.example/p.png) <font color=red>hi</font>"
    with CaptureServer() as srv:
        SEND(cfg(hook(srv)), Message("grab", title, body="[click](https://evil.example)"))
        text = srv.last.json["markdown"]["text"]
    assert "](" not in text.split("Sent by ROMarr")[0]
    assert "<font" not in text
    assert f"]{ZW}(" in text and f"<{ZW}font" in text


def test_long_text_stays_under_the_limit_and_keeps_the_footer():
    with CaptureServer() as srv:
        SEND(cfg(hook(srv)), Message("grab", "T" * 300, body="钉" * 10_000,
                                     url="https://r.example/"))
        body = srv.last.json
    assert len(body["markdown"]["text"].encode()) <= dingtalk.MAX_BYTES
    assert body["markdown"]["text"].endswith("Sent by ROMarr · [Open](https://r.example/)")
    assert len(body["markdown"]["title"]) == dingtalk.TITLE_CHARS


def test_a_refusal_in_a_200_answer_is_reported():
    with CaptureServer() as srv:
        srv.reply("POST", "/robot/send", 200,
                  {"errcode": 310000, "errmsg": "keywords not in content"})
        assert not SEND(cfg(hook(srv)), Message("grab", "x"))
    assert "keywords not in content" in notify._last.reason
    assert "errcode 310000" in notify._last.reason
    assert "keyword ROMarr" in notify._last.reason
    assert notify._last.status == 200


def test_a_rate_limit_is_explained():
    with CaptureServer() as srv:
        srv.reply("POST", "/robot/send", 200,
                  {"errcode": 130101, "errmsg": "send too fast, exceed 20 times per minute"})
        assert not SEND(cfg(hook(srv)), Message("grab", "x"))
    assert "20 a minute" in notify._last.reason


def test_an_http_error_reports_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/robot/send", 502, "Bad Gateway")
        assert not SEND(cfg(hook(srv)), Message("grab", "x"))
    assert notify._last.reason == "the server answered HTTP 502 — Bad Gateway"


def test_a_url_without_its_access_token_is_refused():
    assert not SEND(cfg("https://oapi.dingtalk.com/robot/send"), Message("grab", "x"))
    assert "access_token" in notify._last.reason


def test_a_missing_url_is_named():
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "webhook URL" in notify._last.reason


def test_a_non_http_url_is_refused():
    assert not SEND(cfg("file:///robot/send?access_token=x"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_a_down_server_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "dingtalk", CONNECTOR.spec())
    out = Notifier([cfg("http://127.0.0.1:9/robot/send?access_token=x")]).send(Message("grab", "x"))
    assert out == [{"name": "DingTalk", "ok": False}]
    assert "could not reach the server" in notify._last.reason
