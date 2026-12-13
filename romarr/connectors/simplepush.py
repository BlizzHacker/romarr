"""Simplepush: push each event to the Simplepush app on iOS or Android.

Simplepush rebuilt its app and API on 9 September 2026. The app update turned
each old key into a "topic", and sends now go to
``POST https://api.simplepu.sh/v1/notifications`` with a personal API token
in the ``API-Token`` header. This connector speaks both generations:

* with an **API token** (current app): ``POST /v1/notifications/json`` with
  ``title`` and ``content``, to one topic or, without one, to all your
  devices;
* with only a **key** (previous app): the legacy
  ``POST https://api.simplepush.io/send`` form with ``key``, ``title``,
  ``msg`` and the optional ``event``, which still reaches the previous app.

End-to-end encryption is left out: both generations need AES, which the
Python standard library does not have.
"""

from __future__ import annotations

from . import Connector
from ._base import fail, lines, request, value

#: The current API (app version 1.0 and later, September 2026).
API = "https://api.simplepu.sh/v1"
#: The legacy API, for the previous app's keys.
LEGACY_API = "https://api.simplepush.io"

#: A push travels through Apple's and Google's 4 KB notification limit; these
#: keep a ROMarr message well inside it, measured in UTF-8 bytes.
TITLE_BYTES = 250
TEXT_BYTES = 3000


def _cut(text: str, limit: int) -> str:
    """`text` cut to at most `limit` UTF-8 bytes, never mid-character."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit - 3].decode("utf-8", "ignore").rstrip() + "…"


def send(cfg: dict, message) -> bool:
    token, key = value(cfg, "token"), value(cfg, "key")
    if not token and not key:
        return fail("Simplepush needs its API token (current app) or its key "
                    "(previous app)")
    if key and any(ch.isspace() for ch in key):
        return fail("a Simplepush key or topic has no spaces in it")
    title = _cut(message.title, TITLE_BYTES)
    text = _cut("\n".join(lines(message)) or message.title, TEXT_BYTES)
    if token:
        body = {"title": title, "content": text}
        if key:
            body["topic"] = key
        return request("POST", f"{API}/notifications/json", payload=body,
                       headers={"API-Token": token})[0]
    form = {"key": key, "title": title, "msg": text}
    if value(cfg, "event"):
        form["event"] = value(cfg, "event")
    ok, _status, answer = request("POST", f"{LEGACY_API}/send", form=form)
    if not ok:
        return False
    status = answer.get("status") if isinstance(answer, dict) else None
    if isinstance(status, str) and status.upper() != "OK":
        detail = str(answer.get("message") or status).strip()
        return fail(f"Simplepush refused the push: {detail}")
    return True


CONNECTORS = (
    Connector(
        type="simplepush", label="Simplepush", category="push",
        summary="Pushes grabs, imports and failures to the Simplepush app, with the "
                "current API token or a previous-app key.",
        help="Your Simplepush API token: in the app, Settings > API Token.",
        fields=("token", "key", "event"),
        field_labels={"token": "API Token", "key": "Key or Topic", "event": "Event"},
        field_help={
            "token": "Current Simplepush app (September 2026 and later): Settings > API "
                     "Token. Leave it empty only for the previous app, which used a key.",
            "key": "With an API token: optional topic to send to (the update turned your "
                   "old key into a topic); empty sends to all your devices. Without a "
                   "token: the previous app's key.",
            "event": "Previous app only. Optional event id, which picks the ringtone and "
                     "vibration you set for that event in the app.",
        },
        send=send,
        upstream_url="https://developer.simplepu.sh/guide/sending-notifications",
        credit="Simplepush is by Timm Schäuble.",
    ),
)
