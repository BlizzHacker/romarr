"""Feishu / Lark: post each event into a group through a custom bot.

A custom bot's webhook (``https://open.feishu.cn/open-apis/bot/v2/hook/…`` in
Feishu, ``https://open.larksuite.com/open-apis/bot/v2/hook/…`` in Lark) takes
a rich-text ``post`` message as JSON. When the bot has signature verification
turned on, the body also carries ``timestamp`` (Unix seconds, within an hour
of Feishu's clock) and ``sign``: the Base64 HMAC-SHA256 whose key is
``timestamp + "\\n" + secret``, computed over an empty message, as Feishu's
own sample does it.

Feishu answers HTTP 200 even when it refuses a message and says why in the
body (``{"code": 19021, "msg": "sign match fail…"}``; older deployments use
``StatusCode``/``StatusMessage``), so the body is read before calling it sent.

Rich-text ``text`` elements are shown as written; a mention needs its own
``at`` element, which ROMarr never sends. A ``<`` still gets a zero-width
space, so no version of the client can read ``<at …>`` in a release name as
a mention.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, request, require, value

#: Feishu refuses a request body over 20 KB; the message is trimmed to this.
MAX_BYTES = 19_000
#: The rich-text language key Feishu's examples use; every client shows it.
LANGUAGE = "zh_cn"
#: What Feishu's error codes mean for the person fixing the connection.
HINTS = {
    19021: "check the signing secret, and that this computer's clock is right",
    19022: "the bot only accepts listed IP addresses; add this server's public address",
    19024: "the bot has keyword security; add the keyword ROMarr",
    11232: "too many messages at once; Feishu allows about 100 a minute per bot",
}

_ZWSP = "\u200b"


def _clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _defuse(text: str) -> str:
    return str(text or "").replace("<", "<" + _ZWSP)


def _link(url: str) -> str:
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return ""
    return urllib.parse.quote(url, safe=":/?#[]@!$&*+,;=%~")


def _text(text: str) -> dict:
    return {"tag": "text", "text": _defuse(text)}


def sign(timestamp: str, secret: str) -> str:
    """Feishu's signature for one request."""
    key = f"{timestamp}\n{secret}".encode("utf-8")
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode("ascii")


def post(message) -> dict:
    """The ``post`` content: title, body lines, reasons and a footer.

    The footer always names ROMarr, so a bot with keyword security passes
    with the keyword ROMarr.
    """
    rows = [[_text(_clip(line, 2_000))]
            for line in str(message.body or "").splitlines() if line.strip()]
    rows += [[_text("• " + _clip(item, 1_000))] for item in message.reasons if str(item).strip()]
    footer = [_text("Sent by ROMarr")]
    link = _link(message.url)
    if link:
        footer += [_text(" · "), {"tag": "a", "text": "Open", "href": link}]
    title = _defuse(_clip(message.title, 300)) or "ROMarr"

    def build(kept: list, cut: bool) -> dict:
        more = [[_text("… more in ROMarr")]] if cut else []
        return {"post": {LANGUAGE: {"title": title, "content": kept + more + [footer]}}}

    content, kept = build(rows, False), list(rows)
    while kept and len(json.dumps({"msg_type": "post", "content": content})) > MAX_BYTES:
        kept.pop()
        content = build(kept, True)
    return content


def _refusal(answer) -> tuple[int, str]:
    """Feishu's error code and message from an HTTP 200 answer, or (0, "")."""
    if not isinstance(answer, dict):
        return 0, ""
    for code_key, text_key in (("code", "msg"), ("StatusCode", "StatusMessage")):
        try:
            code = int(answer.get(code_key) or 0)
        except (TypeError, ValueError):
            continue
        if code:
            return code, " ".join(str(answer.get(text_key) or "").split())[:240]
    return 0, ""


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("Feishu/Lark needs the custom bot's webhook URL")
    url = base_url(cfg)
    if not url:
        return fail("enter the webhook URL as an http:// or https:// address")
    if "/bot/v2/hook/" not in urllib.parse.urlsplit(url).path:
        return fail("that is not a custom bot webhook URL; it looks like "
                    "https://open.feishu.cn/open-apis/bot/v2/hook/<token>")
    payload = {"msg_type": "post", "content": post(message)}
    secret = value(cfg, "secret")
    if secret:
        stamp = str(int(time.time()))
        payload = {"timestamp": stamp, "sign": sign(stamp, secret), **payload}
    sent, status, answer = request("POST", url, payload=payload)
    if not sent:
        return False
    code, text = _refusal(answer)
    if code:
        hint = HINTS.get(code)
        return fail(f"Feishu/Lark refused the message: {text or 'no reason given'} "
                    f"(code {code})" + (f"; {hint}" if hint else ""), status)
    return ok()


CONNECTORS = (
    Connector(
        type="lark", label="Feishu / Lark", category="chat",
        summary="Posts grabs, imports and failures into a Feishu or Lark group "
                "through a custom bot.",
        help="The custom bot's webhook URL, e.g. "
             "https://open.feishu.cn/open-apis/bot/v2/hook/….",
        fields=("url", "secret"),
        required=("url",),
        field_labels={"url": "Webhook URL", "secret": "Signing Secret"},
        field_help={
            "url": "In the Feishu or Lark group open Settings > Bots > Add Bot > "
                   "Custom Bot, name it ROMarr and copy its webhook address "
                   "(https://open.feishu.cn/open-apis/bot/v2/hook/… or "
                   "https://open.larksuite.com/open-apis/bot/v2/hook/…). If you turn on "
                   "custom keywords, use the keyword ROMarr.",
            "secret": "Only if you turned on signature verification (Set signature "
                      "verification) for the bot: the secret shown there. Leave it "
                      "empty otherwise.",
        },
        send=send,
        upstream_url="https://open.larksuite.com/document/client-docs/bot-v3/add-custom-bot",
        credit="Feishu and Lark are ByteDance's workplace apps.",
    ),
)
