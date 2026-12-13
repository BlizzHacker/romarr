"""Feishu / Lark connector: the request a custom bot's webhook receives."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import lark
from romarr.notify import Message, Notifier

CONNECTOR = lark.CONNECTORS[0]
SEND = CONNECTOR.send
HOOK = "/open-apis/bot/v2/hook/0f4a2c1e-7b3d-4e8f-9a6b-5c2d1e0f3a4b"
ZW = "\N{ZERO WIDTH SPACE}"
SENT = {"code": 0, "data": {}, "msg": "success"}


def cfg(url, **kw):
    return {"type": "lark", "name": "Lark", "url": url, **kw}


def feishu_sign(timestamp: str, secret: str) -> str:
    """Feishu's documented recipe, written out again for the test."""
    string_to_sign = "{}\n{}".format(timestamp, secret)
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def test_posts_a_rich_text_message():
    with CaptureServer() as srv:
        srv.reply("POST", HOOK, 200, SENT)
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url + HOOK), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == HOOK
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {"msg_type": "post", "content": {"post": {"zh_cn": {
        "title": "Grabbed Chrono Trigger (USA)",
        "content": [
            [{"tag": "text", "text": "Super Nintendo"}],
            [{"tag": "text", "text": "• +50 verified good dump [!]"}],
            [{"tag": "text", "text": "Sent by ROMarr"}, {"tag": "text", "text": " · "},
             {"tag": "a", "text": "Open", "href": "https://r.example/#queue"}],
        ]}}}}
    assert notify._last.reason == ""


def test_a_signing_secret_adds_timestamp_and_sign():
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + HOOK, secret="s3cret"), Message("import", "Imported x"))
        body = srv.last.json
    assert abs(int(body["timestamp"]) - time.time()) < 60
    assert body["sign"] == feishu_sign(body["timestamp"], "s3cret")
    assert body["msg_type"] == "post"


def test_sign_matches_feishus_recipe():
    assert lark.sign("1599360473", "demo") == feishu_sign("1599360473", "demo")


def test_no_signature_without_a_secret():
    with CaptureServer() as srv:
        SEND(cfg(srv.url + HOOK), Message("import", "x"))
        body = srv.last.json
    assert "sign" not in body and "timestamp" not in body


def test_markup_in_text_cannot_mention_anyone():
    title = '<at user_id="all">everyone</at> look'
    with CaptureServer() as srv:
        SEND(cfg(srv.url + HOOK), Message("grab", title, body="<at user_id=\"ou_1\"></at>"))
        post = srv.last.json["content"]["post"]["zh_cn"]
    assert post["title"] == f'<{ZW}at user_id="all">everyone<{ZW}/at> look'
    assert "<at" not in json.dumps(post, ensure_ascii=False)
    assert all(el["tag"] in ("text", "a") for row in post["content"] for el in row)


def test_a_long_message_is_trimmed_under_the_size_limit():
    reasons = tuple(f"reason {i} " + "長" * 300 for i in range(100))
    with CaptureServer() as srv:
        SEND(cfg(srv.url + HOOK, secret="s"), Message("grab", "Big", reasons=reasons))
        hit = srv.last
    rows = hit.json["content"]["post"]["zh_cn"]["content"]
    assert len(hit.body) <= 20 * 1024
    assert rows[-2] == [{"tag": "text", "text": "… more in ROMarr"}]
    assert rows[-1] == [{"tag": "text", "text": "Sent by ROMarr"}]


def test_a_refusal_in_a_200_answer_is_reported():
    with CaptureServer() as srv:
        srv.reply("POST", HOOK, 200, {"code": 19021, "data": {},
                                      "msg": "sign match fail or timestamp is not within "
                                             "one hour from current time"})
        assert not SEND(cfg(srv.url + HOOK, secret="wrong"), Message("grab", "x"))
    assert "sign match fail" in notify._last.reason
    assert "code 19021" in notify._last.reason
    assert "signing secret" in notify._last.reason
    assert notify._last.status == 200


def test_the_older_status_code_answer_is_read_too():
    with CaptureServer() as srv:
        srv.reply("POST", HOOK, 200, {"Extra": None, "StatusCode": 19024,
                                      "StatusMessage": "Key Words Not Found"})
        assert not SEND(cfg(srv.url + HOOK), Message("grab", "x"))
        srv.reply("POST", HOOK, 200, {"Extra": None, "StatusCode": 0,
                                      "StatusMessage": "success"})
        assert SEND(cfg(srv.url + HOOK), Message("grab", "x"))
        srv.reply("POST", HOOK, 200, {"code": 0, "msg": "success", "StatusCode": 0})
        assert SEND(cfg(srv.url + HOOK), Message("grab", "x"))


def test_a_keyword_refusal_names_the_keyword():
    with CaptureServer() as srv:
        srv.reply("POST", HOOK, 200, {"code": 19024, "data": {}, "msg": "Key Words Not Found"})
        assert not SEND(cfg(srv.url + HOOK), Message("grab", "x"))
    assert "keyword ROMarr" in notify._last.reason


def test_an_http_error_reports_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", HOOK, 400, {"code": 9499, "msg": "Bad Request", "data": {}})
        assert not SEND(cfg(srv.url + HOOK), Message("grab", "x"))
    assert notify._last.reason == "the server answered HTTP 400 — Bad Request"
    assert notify._last.status == 400


def test_a_url_that_is_not_a_bot_webhook_is_refused():
    assert not SEND(cfg("https://open.feishu.cn/open-apis/im/v1/messages"), Message("grab", "x"))
    assert "/bot/v2/hook/" in notify._last.reason


def test_a_missing_url_is_named():
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "webhook URL" in notify._last.reason


def test_a_non_http_url_is_refused():
    assert not SEND(cfg("file:///open-apis/bot/v2/hook/x"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_a_down_server_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "lark", CONNECTOR.spec())
    out = Notifier([cfg("http://127.0.0.1:9" + HOOK)]).send(Message("grab", "x"))
    assert out == [{"name": "Lark", "ok": False}]
    assert "could not reach the server" in notify._last.reason
