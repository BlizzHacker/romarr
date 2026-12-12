"""WeCom connector: the request a group robot's webhook receives."""

from __future__ import annotations

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import wecom
from romarr.notify import Message, Notifier

CONNECTOR = wecom.CONNECTORS[0]
SEND = CONNECTOR.send
ZW = "\N{ZERO WIDTH SPACE}"
SENT = {"errcode": 0, "errmsg": "ok"}


def cfg(url, **kw):
    return {"type": "wecom", "name": "WeCom", "url": url, **kw}


def hook(srv):
    return srv.url + "/cgi-bin/webhook/send?key=693a91f6-7xxx-4bc4-97a0-0ec2sifa5aaa"


def test_posts_a_markdown_message():
    with CaptureServer() as srv:
        srv.reply("POST", "/cgi-bin/webhook/send", 200, SENT)
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(hook(srv)), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == "/cgi-bin/webhook/send"
    assert hit.query == {"key": "693a91f6-7xxx-4bc4-97a0-0ec2sifa5aaa"}
    assert hit.header("Content-Type") == "application/json"
    assert hit.json == {"msgtype": "markdown", "markdown": {"content":
        "**Grabbed Chrono Trigger (USA)**\nSuper Nintendo\n> +50 verified good dump [!]\n"
        "[Open in ROMarr](https://r.example/#queue)"}}
    assert notify._last.reason == ""


def test_mentions_and_links_are_defused():
    title = "<@zhangsan> see [x](https://evil.example) <font color=\"warning\">!</font>"
    with CaptureServer() as srv:
        SEND(cfg(hook(srv)), Message("grab", title))
        content = srv.last.json["markdown"]["content"]
    for raw in ("<@zhangsan>", "](", "<font"):
        assert raw not in content
    assert f"<{ZW}@zhangsan>" in content and f"]{ZW}(" in content


def test_content_stays_within_4096_bytes():
    with CaptureServer() as srv:
        SEND(cfg(hook(srv)), Message("grab", "Big", body="企业微信" * 2_000,
                                     url="https://r.example/"))
        content = srv.last.json["markdown"]["content"]
    assert len(content.encode("utf-8")) <= wecom.MAX_BYTES == 4096
    assert content.endswith("\n[Open in ROMarr](https://r.example/)")


def test_a_refusal_in_a_200_answer_is_reported():
    with CaptureServer() as srv:
        srv.reply("POST", "/cgi-bin/webhook/send", 200,
                  {"errcode": 93000, "errmsg": "invalid webhook url, hint: [1700000000]"})
        assert not SEND(cfg(hook(srv)), Message("grab", "x"))
    assert "invalid webhook url" in notify._last.reason
    assert "errcode 93000" in notify._last.reason
    assert "copy it again" in notify._last.reason
    assert notify._last.status == 200


def test_a_rate_limit_is_explained():
    with CaptureServer() as srv:
        srv.reply("POST", "/cgi-bin/webhook/send", 200,
                  {"errcode": 45009, "errmsg": "api freq out of limit"})
        assert not SEND(cfg(hook(srv)), Message("grab", "x"))
    assert "20 a minute" in notify._last.reason


def test_an_http_error_reports_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/cgi-bin/webhook/send", 500, "oops")
        assert not SEND(cfg(hook(srv)), Message("grab", "x"))
    assert notify._last.reason == "the server answered HTTP 500 — oops"


def test_a_url_without_its_key_is_refused():
    assert not SEND(cfg("https://qyapi.weixin.qq.com/cgi-bin/webhook/send"), Message("grab", "x"))
    assert "?key=" in notify._last.reason


def test_a_missing_url_is_named():
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "webhook URL" in notify._last.reason


def test_a_non_http_url_is_refused():
    assert not SEND(cfg("file:///cgi-bin/webhook/send?key=x"), Message("grab", "x"))
    assert "http://" in notify._last.reason


def test_a_down_server_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "wecom", CONNECTOR.spec())
    out = Notifier([cfg("http://127.0.0.1:9/cgi-bin/webhook/send?key=x")]).send(Message("grab", "x"))
    assert out == [{"name": "WeCom", "ok": False}]
    assert "could not reach the server" in notify._last.reason
