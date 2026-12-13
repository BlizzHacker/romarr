"""Zulip: post each event into a channel topic, or as a direct message.

Uses the REST API's ``POST /api/v1/messages`` with HTTP basic auth, the
username being a bot's email address and the password its API key, so it
works with Zulip Cloud and any self-hosted server. Channel messages are sent
as ``type=stream`` (accepted by every Zulip version); direct messages as
``type=direct`` (Zulip 7.0 and later) with a JSON list of recipients.

Zulip mentions are ``@**Name**``, ``@*group*`` and the wildcards
``@**all**``, ``@**everyone**``, ``@**channel**`` and ``@**topic**``. ROMarr's
text gets an invisible zero-width space after every ``@``, and between ``]``
and ``(``, so a release name can neither notify a channel nor become a
disguised link.
"""

from __future__ import annotations

import base64
import json
import urllib.parse

from . import Connector
from ._base import base_url, deliver_test, fail, ok, reason, request, require, value

#: Zulip's default limits, in Unicode code points. Servers report their own
#: through /register; these are the values Zulip has always shipped with.
MAX_MESSAGE = 10_000
MAX_TOPIC = 60
#: The topic used when none is configured.
DEFAULT_TOPIC = "ROMarr"

_ZWSP = "\u200b"
_LABELS = {"url": "server URL", "user": "bot email address", "key": "API key"}


def _clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _defuse(text: str) -> str:
    """Text that cannot mention anyone or turn into a link."""
    return str(text or "").replace("@", "@" + _ZWSP).replace("](", "]" + _ZWSP + "(")


def _link(url: str) -> str:
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return ""
    return urllib.parse.quote(url, safe=":/?#[]@!$&*+,;=%~")


def render(message) -> str:
    """Bold title, body, reasons as a list and a link, in Zulip Markdown."""
    lines = [f"**{_defuse(_clip(message.title, 500))}**"]
    lines.extend(_defuse(text) for text in str(message.body or "").splitlines() if text.strip())
    lines.extend("- " + _defuse(text) for text in message.reasons if str(text).strip())
    link = _link(message.url)
    tail = f"\n[Open in ROMarr]({link})" if link else ""
    return _clip("\n".join(lines), MAX_MESSAGE - len(tail)) + tail


def _auth(cfg: dict) -> dict:
    pair = f"{value(cfg, 'user')}:{value(cfg, 'key')}".encode()
    return {"Authorization": "Basic " + base64.b64encode(pair).decode()}


def _recipients(text: str) -> list:
    """Comma-separated emails or numeric user ids, as Zulip's JSON list."""
    out = []
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if part:
            out.append(int(part) if part.isdigit() else part)
    return out


def _check(cfg: dict) -> tuple[str, str]:
    """The server address, or '' and the reason it cannot be used."""
    missing = require(cfg, "url", "user", "key")
    if missing:
        return "", f"Zulip needs the bot's {_LABELS[missing]}"
    base = base_url(cfg)
    if not base:
        return "", "enter the Zulip server as an http:// or https:// address"
    return base, ""


def send(cfg: dict, message) -> bool:
    base, problem = _check(cfg)
    if problem:
        return fail(problem)
    form = {"content": render(message)}
    to = _recipients(value(cfg, "to"))
    stream = value(cfg, "stream").lstrip("#")
    if to:
        form.update({"type": "direct", "to": json.dumps(to)})
    elif stream:
        form.update({"type": "stream", "to": stream,
                     "topic": _clip(value(cfg, "topic") or DEFAULT_TOPIC, MAX_TOPIC)})
    else:
        return fail("Zulip needs a channel to post into, or direct-message recipients")
    delivered, status, answer = request("POST", f"{base}/api/v1/messages",
                                        form=form, headers=_auth(cfg))
    if not delivered:
        return False
    if isinstance(answer, dict) and answer.get("result", "success") != "success":
        return fail(f"Zulip refused the message: {answer.get('msg') or 'no reason given'}",
                    status)
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Check the bot's email and key, then post a test message.

    An "Incoming webhook" bot (the type Zulip suggests for integrations) may
    only send messages, so a refused /users/me is not the end of the test:
    only a refused key or an unreachable server is.
    """
    base, problem = _check(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    seen, status, me = request("GET", f"{base}/api/v1/users/me", headers=_auth(cfg))
    if not seen and status in (401, 403):
        return False, "Zulip refused the bot's email and API key: " + reason()
    if not seen and status == 0:
        return False, "Could not reach Zulip: " + reason()
    name = me.get("full_name") if seen and isinstance(me, dict) else ""
    return deliver_test(send, cfg, f"Delivered as {name}" if name else "Delivered")


CONNECTORS = (
    Connector(
        type="zulip", label="Zulip", category="chat",
        summary="Posts grabs, imports and failures into a Zulip channel topic, or as "
                "direct messages, through a bot.",
        help="Your Zulip organization's address, e.g. https://example.zulipchat.com.",
        fields=("url", "user", "key", "stream", "topic", "to"),
        required=("url", "user", "key"),
        field_labels={"url": "Server URL", "user": "Bot Email", "key": "API Key",
                      "stream": "Channel", "topic": "Topic", "to": "Direct Message To"},
        field_help={
            "user": "The bot's email address, like romarr-bot@example.zulipchat.com. "
                    "Make a bot in Zulip: gear icon > Personal settings > Bots > Add a "
                    "new bot, with the bot type Incoming webhook.",
            "key": "The bot's API key, shown with the bot on the same Bots page.",
            "stream": "The channel (stream) to post into, by name, like games. The bot "
                      "must be allowed to post there.",
            "topic": f"Optional. The topic inside the channel. Empty uses {DEFAULT_TOPIC}.",
            "to": "Optional. Send direct messages instead: email addresses or user ids, "
                  "separated by commas. Needs Zulip 7.0 or later.",
        },
        send=send, test=test,
        upstream_url="https://zulip.com/api/send-message",
        credit="Zulip is an open-source team chat by Kandra Labs.",
    ),
)
