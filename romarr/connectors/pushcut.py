"""Pushcut: send each event as one of your Pushcut notifications on iOS.

Uses Pushcut's Web API, ``POST /v1/notifications/{name}`` with an API key in
the ``API-Key`` header. The notification must already exist in the Pushcut
app; ROMarr fills in its title and text for each event, and a link to a
ROMarr page becomes the notification's default action, so tapping it opens
the page. Replacing the title and text is a Pushcut Pro feature: without Pro
the notification shows the text you defined in the app.
"""

from __future__ import annotations

from . import Connector
from ._base import fail, lines, quote, request, require, value

#: Pushcut's Web API. A module constant so tests can point it at a local
#: server.
API = "https://api.pushcut.io/v1"

#: Apple caps a notification at 4 KB; these keep a push well inside it,
#: measured in UTF-8 bytes.
TITLE_BYTES = 250
TEXT_BYTES = 3000

LABELS = {"key": "API Key", "notification": "Notification Name"}


def _cut(text: str, limit: int) -> str:
    """`text` cut to at most `limit` UTF-8 bytes, never mid-character."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit - 3].decode("utf-8", "ignore").rstrip() + "…"


def send(cfg: dict, message) -> bool:
    missing = require(cfg, "key", "notification")
    if missing:
        return fail(f"Pushcut needs its {LABELS[missing]}")
    body = {"title": _cut(message.title, TITLE_BYTES),
            "text": _cut("\n".join(lines(message)) or message.title, TEXT_BYTES)}
    if message.url:
        body["defaultAction"] = {"url": message.url}
    url = f"{API}/notifications/{quote(value(cfg, 'notification'))}"
    return request("POST", url, payload=body, headers={"API-Key": value(cfg, "key")})[0]


CONNECTORS = (
    Connector(
        type="pushcut", label="Pushcut", category="push",
        summary="Sends grabs, imports and failures as a Pushcut notification on iPhone, "
                "iPad or Mac, tappable to open the ROMarr page.",
        help="A Pushcut API key: in the Pushcut app, Account > Add API Key.",
        fields=("key", "notification"),
        required=("key", "notification"),
        field_labels=dict(LABELS),
        field_help={
            "key": "A Pushcut API key: in the Pushcut app open Account and use Add API "
                   "Key. You can revoke it there at any time.",
            "notification": "The name of a notification you defined in the Pushcut app "
                            "(Notifications tab), exactly as written there, e.g. ROMarr.",
        },
        send=send,
        upstream_url="https://www.pushcut.io/webapi",
        credit="Pushcut is an app by Simon Peter Leeb.",
    ),
)
