"""Matrix: post each event into a Matrix room.

Uses the client-server API's ``PUT /rooms/{room}/send/m.room.message/{txn}``
with an access token, so it works with any homeserver (Synapse, Dendrite,
Conduit, matrix.org) and any client (Element, FluffyChat, Cinny).
The transaction id is fresh per message, which is what the spec asks for so
a retried request is not posted twice.
"""

from __future__ import annotations

import uuid

from . import Connector
from ._base import (base_url, deliver_test, fail, html_text, plain, quote, reason,
                    request, require)

API = "/_matrix/client/v3"


def _room(cfg: dict) -> str:
    room = str(cfg.get("room") or "").strip()
    # A room alias (#games:example.org) works in the path only once resolved,
    # so accept the !id form and say so rather than guessing.
    return room if room.startswith("!") and ":" in room else ""


def send(cfg: dict, message) -> bool:
    missing = require(cfg, "url", "token", "room")
    if missing:
        return fail(f"Matrix needs its {missing}")
    base = base_url(cfg)
    if not base:
        return fail("enter the homeserver as an http:// or https:// address")
    room = _room(cfg)
    if not room:
        return fail("the room must be its internal id, like !abc123:example.org "
                    "(Element: Room settings > Advanced)")
    notice = str(cfg.get("msgtype") or "").strip().lower() == "notice"
    content = {"msgtype": "m.notice" if notice else "m.text",
               "body": plain(message), "format": "org.matrix.custom.html",
               "formatted_body": html_text(message)}
    url = f"{base}{API}/rooms/{quote(room)}/send/m.room.message/{uuid.uuid4().hex}"
    return request("PUT", url, payload=content,
                   headers={"Authorization": f"Bearer {cfg['token']}"})[0]


def test(cfg: dict) -> tuple[bool, str]:
    """Check the token and that the account is in the room, then post a test."""
    missing = require(cfg, "url", "token", "room")
    if missing:
        return False, f"Enter the {missing} first."
    base = base_url(cfg)
    if not base:
        return False, "Enter the homeserver as an http:// or https:// address."
    ok, _status, who = request("GET", f"{base}{API}/account/whoami",
                               headers={"Authorization": f"Bearer {cfg['token']}"})
    if not ok:
        return False, "The homeserver refused the token: " + reason()
    user = who.get("user_id") if isinstance(who, dict) else ""
    return deliver_test(send, cfg, f"Delivered as {user}" if user else "Delivered")

CONNECTORS = (
    Connector(
        type="matrix", label="Matrix", category="chat",
        summary="Posts grabs, imports and failures into a Matrix room, formatted, from any homeserver.",
        help="Your homeserver address, e.g. https://matrix.example.org.",
        fields=("url", "token", "room", "msgtype"),
        required=("url", "token", "room"),
        field_labels={"url": "Homeserver URL", "token": "Access Token",
                      "room": "Room ID", "msgtype": "Message Kind"},
        field_help={
            "token": "An access token for the account ROMarr posts as. In Element: "
                     "Settings > Help & About > Access Token. A dedicated bot account is best.",
            "room": "The room's internal id, like !abc123:example.org (Element: Room "
                    "settings > Advanced). The account must already be in the room.",
            "msgtype": "Optional. 'notice' sends a bot-style notice that clients "
                       "do not ping for; empty sends a normal message.",
        },
        send=send, test=test,
        upstream_url="https://spec.matrix.org/latest/client-server-api/",
        credit="Matrix is an open standard by the Matrix.org Foundation.",
    ),
)
