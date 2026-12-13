"""Join by joaoapps: push each event to your Android phone, PC or browser.

Uses Join's ``sendPush`` call, which takes everything in the query string of
a GET request (that is how Join documents its push links). Setting a
``title`` makes Join show a notification with the text as its body; a link to
a ROMarr page opens when the notification is tapped. Join answers HTTP 200
even when it refuses a push, with ``success: false`` and an
``errorMessage``, so the answer is read, not just the status.
"""

from __future__ import annotations

import re
import urllib.parse

from . import Connector
from ._base import fail, lines, request, require, value

#: Join's messaging API. A module constant so tests can point it at a local
#: server.
API = "https://joinjoaomgcd.appspot.com/_ah/api/messaging/v1"

#: The push travels in the address, so the text is kept short enough for any
#: proxy on the way.
TEXT_CHARS = 1000
TITLE_CHARS = 200


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _devices(cfg: dict) -> list[str]:
    return [part for part in re.split(r"[,;\s]+", value(cfg, "device")) if part]


def send(cfg: dict, message) -> bool:
    if require(cfg, "key"):
        return fail("Join needs its API key")
    text = "\n".join(lines(message)) or message.title
    params = {"apikey": value(cfg, "key"), "title": _cut(message.title, TITLE_CHARS),
              "text": _cut(text, TEXT_CHARS)}
    if message.url:
        params["url"] = message.url
    devices = _devices(cfg)
    if len(devices) > 1:
        params["deviceIds"] = ",".join(devices)
    else:
        params["deviceId"] = devices[0] if devices else "group.all"
    query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    ok, _status, answer = request("GET", f"{API}/sendPush?{query}")
    if not ok:
        return False
    if isinstance(answer, dict) and answer.get("success") is False:
        detail = str(answer.get("errorMessage") or "").strip()
        return fail("Join refused the push" + (f": {detail}" if detail else ""))
    return True


CONNECTORS = (
    Connector(
        type="join", label="Join", category="push",
        summary="Pushes grabs, imports and failures to your Android devices, PCs and "
                "browsers through Join by joaoapps.",
        help="Your Join API key: on joinjoaomgcd.appspot.com select a device, then Join API.",
        fields=("key", "device"),
        required=("key",),
        field_labels={"key": "API Key", "device": "Device IDs"},
        field_help={
            "key": "Your Join API key: sign in at joinjoaomgcd.appspot.com, select a "
                   "device, then Join API (Show) to see it.",
            "device": "Optional. One device id, several comma separated, or a group such as "
                      "group.android or group.phone; empty sends to all your devices "
                      "(group.all). The same Join API page shows each device's id.",
        },
        send=send,
        upstream_url="https://joaoapps.com/join/api/",
        credit="Join is an app by João Dias (joaoapps).",
    ),
)
