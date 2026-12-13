"""WeCom (WeChat Work): post each event into a group through a group robot.

The robot's webhook, ``https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…``,
takes a ``markdown`` message whose content is at most 4096 bytes of UTF-8.
WeCom answers HTTP 200 even when it refuses a message and says why in
``errcode``/``errmsg``, so the body is read before calling it sent.

In WeCom markdown ``<@userid>`` mentions a member and ``[text](url)`` is a
link. ROMarr's text gets a zero-width space after every ``<`` and between
``]`` and ``(``, so a release name can do neither.
"""

from __future__ import annotations

import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, request, require

#: WeCom's limit for a markdown message's content, in UTF-8 bytes.
MAX_BYTES = 4_096
#: What WeCom's error codes mean for the person fixing the connection.
HINTS = {
    93000: "the robot was removed or the URL is incomplete; copy it again",
    45009: "too many messages; WeCom allows 20 a minute per robot",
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
    """Bold title, body lines, reasons as quotes and a link, as WeCom markdown."""
    rows = [f"**{_defuse(_clip(message.title, 300))}**"]
    rows += [_defuse(line) for line in str(message.body or "").splitlines() if line.strip()]
    rows += [f"> {_defuse(item)}" for item in message.reasons if str(item).strip()]
    link = _link(message.url)
    tail = f"\n[Open in ROMarr]({link})" if link else ""
    return _clip_bytes("\n".join(rows), MAX_BYTES - len(tail.encode())) + tail


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("WeCom needs the group robot's webhook URL")
    url = base_url(cfg)
    if not url:
        return fail("enter the webhook URL as an http:// or https:// address")
    if not urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("key"):
        return fail("paste the whole webhook URL, including its ?key=… part")
    payload = {"msgtype": "markdown", "markdown": {"content": render(message)}}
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
        return fail(f"WeCom refused the message: {text or 'no reason given'} "
                    f"(errcode {code})" + (f"; {hint}" if hint else ""), status)
    return ok()


CONNECTORS = (
    Connector(
        type="wecom", label="WeCom (WeChat Work)", category="chat",
        summary="Posts grabs, imports and failures into a WeCom group through a "
                "group robot.",
        help="The group robot's webhook URL, "
             "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=….",
        fields=("url",),
        required=("url",),
        field_labels={"url": "Webhook URL"},
        field_help={
            "url": "Add a group robot to the WeCom group (in the group's settings: "
                   "Group Robots > Add > New Robot), name it ROMarr, then copy the "
                   "Webhook URL from the robot's details page "
                   "(https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…). Anyone "
                   "with this URL can post as the robot, so keep it private.",
        },
        send=send,
        upstream_url="https://developer.work.weixin.qq.com/document/path/91770",
        credit="WeCom (WeChat Work) is a Tencent product.",
    ),
)
