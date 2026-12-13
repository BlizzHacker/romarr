"""Pushbullet: push each event to your phones, tablets and browsers.

Uses Pushbullet's ``POST /v2/pushes`` with the account's access token in the
``Access-Token`` header. A message that links to a ROMarr page goes out as a
``link`` push, so tapping it opens the page; everything else is a ``note``.
Every push carries a fresh ``guid``: Pushbullet treats pushes with the same
guid as one, so a request that is retried cannot arrive twice.
"""

from __future__ import annotations

import json
import re
import uuid

from . import Connector
from ._base import fail, lines, reason, request, require, value

#: Pushbullet's API host. A module constant so tests can point it at a local
#: server.
API = "https://api.pushbullet.com"

#: Pushbullet nests its error text: ``{"error": {"message": "..."}}``. The
#: shared request helper reports the raw body, so pick the message out of it.
_MESSAGE = re.compile(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _error_text(text: str) -> str:
    found = _MESSAGE.search(text)
    if not found:
        return ""
    try:
        return str(json.loads(f'"{found.group(1)}"')).strip()
    except ValueError:
        return found.group(1).strip()


def send(cfg: dict, message) -> bool:
    if require(cfg, "token"):
        return fail("Pushbullet needs its access token")
    device, channel = value(cfg, "device"), value(cfg, "channel")
    if device and channel:
        return fail("Pushbullet pushes to one target: fill in the device or the "
                    "channel, not both")
    push = {"type": "note", "title": message.title, "guid": uuid.uuid4().hex}
    body = "\n".join(lines(message))
    if body:
        push["body"] = body
    if message.url:
        push["type"] = "link"
        push["url"] = message.url
    if device:
        push["device_iden"] = device
    elif channel:
        push["channel_tag"] = channel
    ok, status, _answer = request("POST", f"{API}/v2/pushes", payload=push,
                                  headers={"Access-Token": value(cfg, "token")})
    if ok:
        return True
    detail = _error_text(reason()) if status else ""
    if detail:
        return fail(f"Pushbullet answered HTTP {status} — {detail}", status)
    return False


CONNECTORS = (
    Connector(
        type="pushbullet", label="Pushbullet", category="push",
        summary="Pushes grabs, imports and failures to every device signed in to "
                "your Pushbullet account, or to one device or channel.",
        help="An access token from Pushbullet: Settings > Account > Create Access Token.",
        fields=("token", "device", "channel"),
        required=("token",),
        field_labels={"token": "Access Token", "device": "Device Iden",
                      "channel": "Channel Tag"},
        field_help={
            "token": "From the Pushbullet website: Settings > Account > Create Access "
                     "Token. It can send pushes as you, so keep it private.",
            "device": "Optional. The iden of one device to push to; empty pushes to "
                      "all your devices. Open the device on pushbullet.com and copy "
                      "the last part of the page address.",
            "channel": "Optional. The tag of a Pushbullet channel you own, to push to "
                       "its subscribers instead. Fill in a device or a channel, not both.",
        },
        send=send,
        upstream_url="https://docs.pushbullet.com/",
        credit="Pushbullet is a service of Pushbullet, Inc.",
    ),
)
