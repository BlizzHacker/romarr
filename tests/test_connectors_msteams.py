"""Microsoft Teams connector: the request a Workflows webhook receives."""

from __future__ import annotations

import json

from connector_harness import CaptureServer

from romarr import connectors, notify
from romarr.connectors import msteams
from romarr.notify import Message, Notifier

CONNECTOR = msteams.CONNECTORS[0]
SEND = CONNECTOR.send
FLOW = "/powerautomate/automations/direct/workflows/abc/triggers/manual/paths/invoke"


def cfg(url, **kw):
    return {"type": "msteams", "name": "Teams", "url": url, **kw}


def runs(envelope):
    card = envelope["attachments"][0]["content"]
    return [run for block in card["body"] for run in block["inlines"]]


def test_posts_an_adaptive_card_message_envelope():
    with CaptureServer() as srv:
        srv.reply("POST", FLOW, 202, "")
        msg = Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                      reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")
        assert SEND(cfg(srv.url + FLOW + "?api-version=1&sig=s3cret"), msg)
        hit = srv.last
    assert hit.method == "POST"
    assert hit.path == FLOW
    assert hit.query == {"api-version": "1", "sig": "s3cret"}
    assert hit.header("Content-Type") == "application/json"
    assert hit.header("Authorization") == ""
    body = hit.json
    assert body["type"] == "message"
    attachment = body["attachments"][0]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert attachment["contentUrl"] is None
    card = attachment["content"]
    assert card["type"] == "AdaptiveCard" and card["version"] == "1.2"
    assert card["$schema"] == "https://adaptivecards.io/schemas/adaptive-card.json"
    assert [r["text"] for r in runs(body)] == [
        "Grabbed Chrono Trigger (USA)", "Super Nintendo", "• +50 verified good dump [!]"]
    assert runs(body)[0]["weight"] == "bolder"
    assert card["actions"] == [{"type": "Action.OpenUrl", "title": "Open in ROMarr",
                                "url": "https://r.example/#queue"}]
    assert notify._last.reason == ""


def test_refuses_to_send_to_a_remote_cleartext_webhook():
    assert not SEND(cfg("http://example.test" + FLOW), Message("grab", "x"))
    assert "HTTPS" in notify._last.reason


def test_text_is_literal_and_never_mentions_anyone():
    title = "**Bold** [click](https://evil.example) <at>General</at> @General"
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + FLOW), Message("failure", title, url="javascript:alert(1)"))
        body = srv.last.json
    card = body["attachments"][0]["content"]
    blocks = card["body"]
    assert all(b["type"] == "RichTextBlock" for b in blocks)
    assert all(r["type"] == "TextRun" for r in runs(body))
    assert runs(body)[0]["text"] == title          # shown exactly as written
    assert runs(body)[0]["color"] == "attention"
    assert "entities" not in json.dumps(card)       # no mention entities, ever
    assert "actions" not in card                    # a non-http link is dropped


def test_a_card_over_the_size_limit_is_trimmed_from_the_end():
    reasons = tuple(f"reason {i} " + "x" * 400 for i in range(150))
    with CaptureServer() as srv:
        assert SEND(cfg(srv.url + FLOW), Message("import", "Imported a big set",
                                                  body="line one", reasons=reasons))
        hit = srv.last
    texts = [r["text"] for r in runs(hit.json)]
    assert len(hit.body) <= msteams.MAX_BYTES + 200
    assert texts[0] == "Imported a big set" and texts[1] == "line one"
    assert texts[-1] == "… more in ROMarr"
    assert len(texts) < len(reasons)


def test_a_refused_post_reports_the_status_and_what_to_change():
    with CaptureServer() as srv:
        srv.reply("POST", FLOW, 401, {"error": {"code": "DirectApiAuthorizationRequired",
                                                "message": "The request needs a token."}})
        assert not SEND(cfg(srv.url + FLOW), Message("grab", "x"))
    assert "HTTP 401" in notify._last.reason
    assert "Anyone" in notify._last.reason
    assert notify._last.status == 401


def test_a_server_error_reports_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", FLOW, 500, "flow failed")
        assert not SEND(cfg(srv.url + FLOW), Message("grab", "x"))
    assert "HTTP 500" in notify._last.reason


def test_a_legacy_connector_webhook_reads_its_answer(monkeypatch):
    monkeypatch.setattr(msteams, "LEGACY_HOSTS", ("127.0.0.1",))
    with CaptureServer() as srv:
        srv.reply("POST", "/webhookb2/", 200, "1")
        assert SEND(cfg(srv.url + "/webhookb2/abc@def/IncomingWebhook/123/456"),
                    Message("grab", "x"))
        srv.reply("POST", "/webhookb2/", 200,
                  "Microsoft Teams endpoint returned HTTP error 429 with ContextId tcid=0")
        assert not SEND(cfg(srv.url + "/webhookb2/abc@def/IncomingWebhook/123/456"),
                        Message("grab", "x"))
        sent = srv.requests[0].json
    assert sent["attachments"][0]["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert "HTTP error 429" in notify._last.reason
    assert "retired" in notify._last.reason


def test_a_retired_legacy_webhook_says_to_make_a_workflow(monkeypatch):
    monkeypatch.setattr(msteams, "LEGACY_HOSTS", ("127.0.0.1",))
    with CaptureServer() as srv:
        srv.reply("POST", "/webhookb2/", 410, "Gone")
        assert not SEND(cfg(srv.url + "/webhookb2/x"), Message("grab", "x"))
    assert "HTTP 410" in notify._last.reason
    assert "Workflows webhook" in notify._last.reason


def test_hosts_are_told_apart():
    assert msteams._legacy("https://contoso.webhook.office.com/webhookb2/a/IncomingWebhook/b/c")
    assert msteams._legacy("https://outlook.office.com/webhook/a/IncomingWebhook/b/c")
    assert not msteams._legacy("https://outlook.office.com/owa/")
    assert not msteams._legacy("https://notwebhook.office.com.evil.example/webhookb2/a")
    assert not msteams._legacy("https://default.environment.api.powerplatform.com" + FLOW)
    old = msteams._hint("https://prod-01.westus.logic.azure.com/workflows/x", False, 404)
    assert "30 November 2025" in old


def test_a_missing_url_is_named():
    assert not SEND(cfg(""), Message("grab", "x"))
    assert "webhook URL" in notify._last.reason


def test_a_non_http_url_is_refused():
    assert not SEND(cfg("file:///etc/passwd"), Message("grab", "x"))
    assert "HTTPS" in notify._last.reason


def test_a_down_server_does_not_raise_through_the_notifier(monkeypatch):
    monkeypatch.setitem(connectors.SPECS, "msteams", CONNECTOR.spec())
    out = Notifier([cfg("http://127.0.0.1:9")]).send(Message("grab", "x"))
    assert out == [{"name": "Teams", "ok": False}]
    assert "could not reach the server" in notify._last.reason
