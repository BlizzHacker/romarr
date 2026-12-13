"""Google Chat: post each event into a space through an incoming webhook.

A space's webhook URL (Apps & integrations > Add webhooks, in Chat on the
web) takes ``POST {"text": ...}``. Incoming webhooks read text in Chat's own
syntax: ``*bold*``, ``<https://url|label>`` links and ``<users/all>``
mentions, which has no escape character. So every ``<`` in ROMarr's text is
followed by an invisible zero-width space: a release name can neither mention
the whole space nor turn into a disguised link.

With a thread key, every message goes into one thread (``thread.threadKey``
plus ``messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD``), which
keeps a busy space readable.
"""

from __future__ import annotations

import json
import re
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, reason, request, require, value

#: Google Chat's limit for one message, text and cards together.
MAX_BYTES = 32_000
#: The text is kept under the limit with room to spare for the JSON around it.
TEXT_BYTES = MAX_BYTES - 2_000
#: Reply in the thread when it exists, start it when it does not.
REPLY_OPTION = "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"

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
    """Text that cannot mention anyone or become a link: ``<`` starts both."""
    return str(text or "").replace("<", "<" + _ZWSP)


def _link(url: str) -> str:
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return ""
    # `|` and `>` would end Chat's <url|label> link early.
    return urllib.parse.quote(url, safe=":/?#[]@!$&*+,;=%~")


def render(message) -> str:
    """The message in Chat's syntax: bold title, body, reasons, link."""
    lines = [f"*{_defuse(_clip(message.title, 500))}*"]
    lines.extend(_defuse(text) for text in str(message.body or "").splitlines() if text.strip())
    lines.extend("• " + _defuse(text) for text in message.reasons if str(text).strip())
    link = _link(message.url)
    tail = f"\n<{link}|Open in ROMarr>" if link else ""
    return _clip_bytes("\n".join(lines), TEXT_BYTES - len(tail.encode())) + tail


def _with_reply_option(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k != "messageReplyOption"]
    query.append(("messageReplyOption", REPLY_OPTION))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def _google_reason(status: int) -> None:
    """Shorten Google's JSON error to its message, when the answer had one."""
    match = re.search(r'"message":\s*"((?:[^"\\]|\\.)*)"', reason())
    if match:
        try:
            text = json.loads(f'"{match.group(1)}"')
        except ValueError:
            return
        fail(f"Google Chat answered HTTP {status} — {text}", status)


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("Google Chat needs the space's webhook URL")
    url = base_url(cfg)
    if not url:
        return fail("enter the Google Chat webhook URL as an http:// or https:// address")
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    if not query.get("token"):
        return fail("paste the whole webhook URL, including its ?key=…&token=… part")
    payload = {"text": render(message)}
    thread = value(cfg, "thread")
    if thread:
        payload["thread"] = {"threadKey": thread}
        url = _with_reply_option(url)
    delivered, status, _answer = request(
        "POST", url, payload=payload,
        headers={"Content-Type": "application/json; charset=UTF-8"})
    if not delivered:
        _google_reason(status)
        return False
    return ok()


CONNECTORS = (
    Connector(
        type="googlechat", label="Google Chat", category="chat",
        summary="Posts grabs, imports and failures into a Google Chat space through "
                "an incoming webhook.",
        help="The space's incoming webhook URL, from https://chat.googleapis.com/….",
        fields=("url", "thread"),
        required=("url",),
        field_labels={"url": "Webhook URL", "thread": "Thread Key"},
        field_help={
            "url": "In Chat on the web, open the space, click the arrow next to its "
                   "name > Apps & integrations > Add webhooks, name it ROMarr and "
                   "save, then choose More > Copy link. Your Workspace admin must "
                   "allow incoming webhooks; the mobile app cannot make them.",
            "thread": "Optional. Any word, such as romarr. Every message then goes "
                      "into one thread with that key instead of starting a new one.",
        },
        send=send,
        upstream_url="https://developers.google.com/workspace/chat/quickstart/webhooks",
        credit="Google Chat is a Google Workspace product by Google.",
    ),
)
