"""DingTalk: post each event into a group through a custom robot.

The robot's webhook, ``https://oapi.dingtalk.com/robot/send?access_token=…``,
takes a ``markdown`` message as JSON. When the robot's security setting is
Additional Signature, each request adds ``timestamp`` (Unix milliseconds,
within an hour of DingTalk's clock) and ``sign`` to the query: the Base64
HMAC-SHA256 of ``timestamp + "\\n" + secret`` keyed with the secret, then
URL-encoded, as DingTalk's own sample computes it.

DingTalk answers HTTP 200 even when it refuses a message and says why in
``errcode``/``errmsg``, so the body is read before calling it sent.

An ``@`` notifies only the people listed in the ``at`` object, which ROMarr
leaves empty with ``isAtAll`` false. ``<`` and ``](`` get a zero-width space,
so ROMarr's text cannot carry HTML, links or remote images.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, request, require, value

#: DingTalk does not publish a size limit for markdown; this stays well under
#: the 20 KB that robot messages are generally held to.
MAX_BYTES = 18_000
#: The ``title`` is the preview in the chat list.
TITLE_CHARS = 100
#: What DingTalk's error codes mean for the person fixing the connection.
HINTS = {
    310000: "check the robot's security settings: the signing secret and this "
            "computer's clock, the keyword ROMarr, or the IP address list",
    300001: "the robot was removed or the URL is incomplete; copy it again",
    300005: "the robot was removed or the URL is incomplete; copy it again",
    130101: "too many messages; DingTalk allows 20 a minute per robot",
}

_ZWSP = "\u200b"


def _clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _clip_bytes(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:max(limit - 3, 0)].decode("utf-8", "ignore").rstrip() + "…"


def _defuse(text: str) -> str:
    return str(text or "").replace("<", "<" + _ZWSP).replace("](", "]" + _ZWSP + "(")


def _link(url: str) -> str:
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return ""
    return urllib.parse.quote(url, safe=":/?#[]@!$&*+,;=%~")


def render(message) -> str:
    """Bold title, body, reasons as a list and a footer, as DingTalk markdown.

    Paragraphs are separated by a blank line, which every DingTalk client
    shows as a line break. The footer always names ROMarr, so a robot with
    custom keywords passes with the keyword ROMarr.
    """
    blocks = [f"**{_defuse(_clip(message.title, 500))}**"]
    blocks += [_defuse(line) for line in str(message.body or "").splitlines() if line.strip()]
    reasons = [f"- {_defuse(item)}" for item in message.reasons if str(item).strip()]
    if reasons:
        blocks.append("\n".join(reasons))
    link = _link(message.url)
    tail = "\n\nSent by ROMarr" + (f" · [Open]({link})" if link else "")
    return _clip_bytes("\n\n".join(blocks), MAX_BYTES - len(tail.encode())) + tail


def signed(url: str, secret: str, now: float | None = None) -> str:
    """The webhook URL with DingTalk's ``timestamp`` and ``sign`` added."""
    stamp = str(round((time.time() if now is None else now) * 1000))
    digest = hmac.new(secret.encode("utf-8"), f"{stamp}\n{secret}".encode("utf-8"),
                      hashlib.sha256).digest()
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k not in ("timestamp", "sign")]
    query += [("timestamp", stamp), ("sign", base64.b64encode(digest).decode("ascii"))]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("DingTalk needs the custom robot's webhook URL")
    url = base_url(cfg)
    if not url:
        return fail("enter the webhook URL as an http:// or https:// address")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    if not query.get("access_token"):
        return fail("paste the whole webhook URL, including its ?access_token=… part")
    secret = value(cfg, "secret")
    if secret:
        url = signed(url, secret)
    payload = {
        "msgtype": "markdown",
        "markdown": {"title": _clip(message.title, TITLE_CHARS) or "ROMarr",
                     "text": render(message)},
        "at": {"isAtAll": False},
    }
    sent, status, answer = request("POST", url, payload=payload)
    if not sent:
        return False
    code = answer.get("errcode") if isinstance(answer, dict) else 0
    try:
        code = int(code or 0)
    except (TypeError, ValueError):
        code = 0
    if code:
        text = " ".join(str(answer.get("errmsg") or "").split())[:240]
        hint = HINTS.get(code)
        return fail(f"DingTalk refused the message: {text or 'no reason given'} "
                    f"(errcode {code})" + (f"; {hint}" if hint else ""), status)
    return ok()


CONNECTORS = (
    Connector(
        type="dingtalk", label="DingTalk", category="chat",
        summary="Posts grabs, imports and failures into a DingTalk group through "
                "a custom robot.",
        help="The custom robot's webhook URL, "
             "https://oapi.dingtalk.com/robot/send?access_token=….",
        fields=("url", "secret"),
        required=("url",),
        field_labels={"url": "Webhook URL", "secret": "Signing Secret"},
        field_help={
            "url": "In the DingTalk group open Group Settings > Bots > Add Robot > "
                   "Custom, name it ROMarr, pick a security setting and copy the "
                   "Webhook address (https://oapi.dingtalk.com/robot/send?access_token=…). "
                   "If you pick Custom Keywords, use the keyword ROMarr.",
            "secret": "Only if you picked Additional Signature as the robot's security "
                      "setting: the secret starting with SEC that DingTalk shows there. "
                      "Leave it empty otherwise.",
        },
        send=send,
        upstream_url="https://open.dingtalk.com/document/orgapp/custom-robots-send-group-messages",
        credit="DingTalk is an Alibaba Group product.",
    ),
)
