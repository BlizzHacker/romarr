"""Bark: push each event to an iPhone or iPad through the Bark app.

Uses bark-server's JSON API, ``POST /push`` with the device key in the body,
against the public server (https://api.day.app) or your own bark-server. A
message that links to a ROMarr page opens that page when tapped.

Bark's encrypted pushes need AES, which the Python standard library does not
have, so this connector sends ordinary pushes only.
"""

from __future__ import annotations

import urllib.parse

from . import Connector
from ._base import base_url, fail, lines, request, require, value

#: The public Bark server, used when no server address is set.
API = "https://api.day.app"

#: Apple caps a notification at 4 KB, and the server adds its own keys. These
#: keep a ROMarr push well inside that, measured in UTF-8 bytes.
TITLE_BYTES = 250
BODY_BYTES = 3000


def _cut(text: str, limit: int) -> str:
    """`text` cut to at most `limit` UTF-8 bytes, never mid-character."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit - 3].decode("utf-8", "ignore").rstrip() + "…"


def _server(cfg: dict, key: str) -> str:
    """The server address, or '' when one was entered but is not http(s)."""
    if not value(cfg, "url"):
        return API
    base = base_url(cfg)
    # The Bark app shows the whole push address, https://api.day.app/<key>/.
    # Pasted whole, drop the key so it is not sent twice.
    if base and key and urllib.parse.urlsplit(base).path.endswith("/" + key):
        base = base[:-len(key) - 1]
    return base


def send(cfg: dict, message) -> bool:
    if require(cfg, "key"):
        return fail("Bark needs its device key")
    key = value(cfg, "key")
    base = _server(cfg, key)
    if not base:
        return fail("enter the Bark server as an http:// or https:// address, or "
                    "leave it empty for https://api.day.app")
    text = "\n".join(lines(message))
    push = {"device_key": key, "group": value(cfg, "group") or "ROMarr"}
    if text:
        push["title"] = _cut(message.title, TITLE_BYTES)
        push["body"] = _cut(text, BODY_BYTES)
    else:
        push["body"] = _cut(message.title, BODY_BYTES)
    if value(cfg, "sound"):
        push["sound"] = value(cfg, "sound")
    if message.url:
        push["url"] = message.url
    ok, _status, answer = request("POST", f"{base}/push", payload=push)
    if not ok:
        return False
    code = answer.get("code") if isinstance(answer, dict) else None
    if isinstance(code, int) and code != 200:
        detail = str(answer.get("message") or "").strip()
        return fail(f"Bark answered code {code}" + (f" — {detail}" if detail else ""))
    return True


CONNECTORS = (
    Connector(
        type="bark", label="Bark", category="push",
        summary="Pushes grabs, imports and failures to an iPhone or iPad with the Bark "
                "app, through the public server or your own bark-server.",
        help="Optional. Your own bark-server, e.g. https://bark.example.com; empty uses "
             "the public server https://api.day.app.",
        fields=("url", "key", "group", "sound"),
        required=("key",),
        field_labels={"url": "Server URL", "key": "Device Key", "group": "Group",
                      "sound": "Sound"},
        field_help={
            "url": "Optional. Your own bark-server, e.g. https://bark.example.com; empty "
                   "uses the public server https://api.day.app.",
            "key": "The key the Bark app shows on its home screen: in the example address "
                   "https://api.day.app/AbCdEf123/..., the key is AbCdEf123.",
            "group": "Optional. Groups ROMarr's notifications in Notification Center and in "
                     "Bark's history; empty uses ROMarr.",
            "sound": "Optional. A sound name from the Bark app's Sounds list, e.g. minuet; "
                     "empty uses the default sound.",
        },
        send=send,
        upstream_url="https://github.com/Finb/bark-server/blob/master/docs/API_V2.md",
        credit="Bark and bark-server are open source by Fin (Finb).",
    ),
)
