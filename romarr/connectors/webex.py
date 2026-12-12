"""Webex: post each event into a space as a bot, formatted with Markdown.

Uses ``POST https://webexapis.com/v1/messages`` with a bot's access token
(``Authorization: Bearer``) and a ``markdown`` body, into a space by its
``roomId``, or straight to one person when an email address is entered
instead (``toPersonEmail``). The bot must be a member of the space.

Webex mentions are ``<@personEmail:…>``, ``<@personId:…>`` and ``<@all>``.
ROMarr's text gets an invisible zero-width space after every ``<``, and
between ``]`` and ``(``, so a release name can neither notify the space nor
become a disguised link.
"""

from __future__ import annotations

import urllib.parse

from . import Connector
from ._base import deliver_test, fail, reason, request, require, value

#: The Webex REST API. Tests point it at a local server.
API = "https://webexapis.com/v1"
#: Webex's limit for one message's text, in bytes.
MAX_BYTES = 7_439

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
    """Text that cannot mention anyone or turn into a link."""
    return str(text or "").replace("<", "<" + _ZWSP).replace("](", "]" + _ZWSP + "(")


def _link(url: str) -> str:
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return ""
    return urllib.parse.quote(url, safe=":/?#[]@!$&*+,;=%~")


def render(message) -> str:
    """Bold title, body, reasons as a list and a link, as Webex Markdown."""
    blocks = [f"**{_defuse(_clip(message.title, 500))}**"]
    blocks.extend(_defuse(text) for text in str(message.body or "").splitlines() if text.strip())
    reasons = [f"- {_defuse(text)}" for text in message.reasons if str(text).strip()]
    if reasons:
        blocks.append("\n".join(reasons))
    link = _link(message.url)
    tail = f"\n\n[Open in ROMarr]({link})" if link else ""
    return _clip_bytes("\n\n".join(blocks), MAX_BYTES - len(tail.encode())) + tail


def _headers(cfg: dict) -> dict:
    return {"Authorization": f"Bearer {value(cfg, 'token')}"}


def send(cfg: dict, message) -> bool:
    missing = require(cfg, "token", "room")
    if missing:
        return fail("Webex needs the bot's access token" if missing == "token"
                    else "Webex needs the space ID (or a person's email address)")
    room = value(cfg, "room")
    body = {"markdown": render(message)}
    # Space ids are base64 and never hold an @; an email address does.
    body["toPersonEmail" if "@" in room else "roomId"] = room
    return request("POST", f"{API}/messages", payload=body, headers=_headers(cfg))[0]


def test(cfg: dict) -> tuple[bool, str]:
    """Check the bot's token, then post a test message."""
    missing = require(cfg, "token", "room")
    if missing:
        return False, ("Enter the bot's access token first." if missing == "token"
                       else "Enter the space ID first.")
    seen, _status, me = request("GET", f"{API}/people/me", headers=_headers(cfg))
    if not seen:
        return False, "Webex refused the access token: " + reason()
    name = me.get("displayName") if isinstance(me, dict) else ""
    return deliver_test(send, cfg, f"Delivered as {name}" if name else "Delivered")


CONNECTORS = (
    Connector(
        type="webex", label="Webex", category="chat",
        summary="Posts grabs, imports and failures into a Webex space as a bot, "
                "formatted with Markdown.",
        help="A Webex bot's access token and the space it posts into.",
        fields=("token", "room"),
        required=("token", "room"),
        field_labels={"token": "Bot Access Token", "room": "Space ID"},
        field_help={
            "token": "Create a bot at developer.webex.com (sign in, then My Webex Apps > "
                     "Create a New App > Create a Bot) and copy its Bot Access Token. "
                     "It is shown once; regenerating it replaces the old one.",
            "room": "The space's ID. Add the bot to the space first, then find the ID "
                    "with the List Rooms call on developer.webex.com (Run it with the "
                    "bot's token). An email address here sends 1:1 messages to that "
                    "person instead.",
        },
        send=send, test=test,
        upstream_url="https://developer.webex.com/docs/api/v1/messages/create-a-message",
        credit="Webex is a Cisco product.",
    ),
)
