"""Cronitor: report each event to a monitor through the Telemetry API.

Sends ``GET https://cronitor.link/p/<api key>/<monitor key>`` with
``state=complete`` for a grab, import, upgrade or update and ``state=fail``
for a failure or a bad dump, plus the event as ``message`` (Cronitor keeps
2,000 characters of it). Cronitor answers every telemetry request alike and
creates a monitor for a key it does not know, so the Test button sends a
``tick``, which records activity without completing or failing a run.
"""

from __future__ import annotations

import urllib.parse

from . import Connector
from .. import notify
from ._base import fail, quote, reason, request, require, value

#: The Telemetry API's host. A module constant so tests can point it at a
#: local server.
API = "https://cronitor.link"
#: Events reported as ``state=fail``. Every other event is ``complete``.
FAIL_EVENTS = (notify.ON_FAILURE, notify.ON_BAD_DUMP)
#: Cronitor keeps up to 2,000 characters of a message.
MESSAGE_LIMIT = 2000
_LABELS = {"key": "Telemetry API key", "monitor": "monitor key"}


def _clip(text: str, limit: int) -> str:
    """`text` on one line, cut to `limit` characters with an ellipsis."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _summary(message) -> str:
    """The title, body and reasons on one line."""
    parts = [message.title, message.body, *message.reasons]
    return _clip(" — ".join(p for p in parts if str(p or "").strip()), MESSAGE_LIMIT)


def telemetry_url(cfg: dict, state: str, message: str) -> str:
    """The telemetry URL for one event. The API key is a path segment."""
    query = urllib.parse.urlencode({"state": state, "message": message},
                                   quote_via=urllib.parse.quote)
    return f"{API}/p/{quote(value(cfg, 'key'))}/{quote(value(cfg, 'monitor'))}?{query}"


def send(cfg: dict, message) -> bool:
    missing = require(cfg, "key", "monitor")
    if missing:
        return fail(f"Cronitor needs its {_LABELS[missing]}")
    state = "fail" if message.event in FAIL_EVENTS else "complete"
    return request("GET", telemetry_url(cfg, state, _summary(message)))[0]


def test(cfg: dict) -> tuple[bool, str]:
    """Send a ``tick``: it reaches Cronitor without completing or failing a run."""
    missing = require(cfg, "key", "monitor")
    if missing:
        return False, f"Enter the {_LABELS[missing]} first."
    url = telemetry_url(cfg, "tick", "ROMarr test: this connection works")
    if not request("GET", url)[0]:
        return False, "Not delivered: " + reason()
    return True, ("Cronitor took a test tick. Cronitor answers every telemetry request "
                  "the same way, so open the monitor to see it arrived.")


CONNECTORS = (
    Connector(
        type="cronitor", label="Cronitor", category="monitoring",
        summary="Reports each event to a Cronitor monitor: complete for grabs and imports, "
                "fail for failures and bad dumps, with the event as the message.",
        help="A Telemetry API key and the key of the monitor to report to. Both are in "
             "the monitor's telemetry URL: https://cronitor.link/p/<API key>/<monitor key>.",
        fields=("key", "monitor"),
        required=("key", "monitor"),
        field_labels={"key": "Telemetry API Key", "monitor": "Monitor Key"},
        field_help={
            "key": "An API key with the monitor:telemetry permission, from Cronitor's "
                   "API settings page, or the part after /p/ in a monitor's telemetry URL.",
            "monitor": "The monitor's key, the last part of its telemetry URL. Enter it "
                       "exactly: Cronitor creates a new monitor for a key it does not know.",
        },
        send=send, test=test,
        upstream_url="https://cronitor.io/docs/telemetry-api",
        credit="Cronitor is a cron job, heartbeat and uptime monitoring service by Cronitor.io.",
    ),
)
