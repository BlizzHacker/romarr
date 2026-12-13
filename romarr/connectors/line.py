"""LINE: push each event from your LINE Official Account to a user or group.

Uses the Messaging API's ``POST /v2/bot/message/push`` with a channel access
token. Each request carries a fresh ``X-Line-Retry-Key``, so LINE refuses a
duplicate (HTTP 409) instead of delivering a retried message twice.

LINE Notify, which many tools used for this, shut down on 31 March 2025;
LINE points to the Messaging API instead, which is what this uses.
"""

from __future__ import annotations

import re
import uuid

from . import Connector
from ._base import fail, plain, request, require, value

#: LINE's API host. A module constant so tests can point it at a local server.
API = "https://api.line.me"

#: A text message holds at most 5,000 characters, counted in UTF-16 units.
TEXT_UNITS = 5000

LABELS = {"token": "Channel Access Token", "to": "Send To"}

#: A user (U), group (C) or multi-person chat (R) id: the letter and 32 hex digits.
_TARGET = re.compile(r"^[UCR][0-9a-fA-F]{32}$")


def _cut(text: str, limit: int = TEXT_UNITS) -> str:
    """`text` cut to at most `limit` UTF-16 units, never inside a surrogate pair."""
    if len(text.encode("utf-16-le")) // 2 <= limit:
        return text
    out, used = [], 0
    for ch in text:
        size = 2 if ord(ch) > 0xFFFF else 1
        if used + size > limit - 1:
            break
        out.append(ch)
        used += size
    return "".join(out).rstrip() + "…"


def send(cfg: dict, message) -> bool:
    missing = require(cfg, "token", "to")
    if missing:
        return fail(f"LINE needs its {LABELS[missing]}")
    to = value(cfg, "to")
    if not _TARGET.match(to):
        return fail("Send To must be a user, group or room id: U, C or R and 32 letters "
                    "and digits, e.g. U4af4980629... It is not the LINE ID you search "
                    "for in the app.")
    body = {"to": to, "messages": [{"type": "text", "text": _cut(plain(message))}]}
    return request("POST", f"{API}/v2/bot/message/push", payload=body,
                   headers={"Authorization": f"Bearer {value(cfg, 'token')}",
                            "X-Line-Retry-Key": str(uuid.uuid4())})[0]


CONNECTORS = (
    Connector(
        type="line", label="LINE", category="push",
        summary="Pushes grabs, imports and failures from your LINE Official Account to "
                "you or a group, through the Messaging API.",
        help="A channel access token from the LINE Developers Console.",
        fields=("token", "to"),
        required=("token", "to"),
        field_labels=dict(LABELS),
        field_help={
            "token": "LINE Developers Console > your Messaging API channel > Messaging API "
                     "tab > Channel access token (long-lived) > Issue.",
            "to": "The user, group or room id to push to: U, C or R and 32 letters and "
                  "digits. Your own user id is on the channel's Basic settings tab "
                  "(Your user ID). It is not the LINE ID you search for in the app; a "
                  "group's id arrives in the webhook when the account joins the group.",
        },
        send=send,
        upstream_url="https://developers.line.biz/en/reference/messaging-api/#send-push-message",
        credit="LINE and the Messaging API are by LY Corporation.",
    ),
)
