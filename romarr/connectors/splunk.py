"""Splunk: send each event to the HTTP Event Collector (HEC).

POSTs to ``/services/collector/event`` with ``Authorization: Splunk <token>``
and Splunk's JSON event envelope: ``time`` (Unix seconds with milliseconds),
``host``, ``source`` (``romarr`` unless set), the optional ``sourcetype`` and
``index``, and ``event``, a JSON object with the event name, title, body,
reasons, platform and link.

HEC confirms an indexed request with ``{"text": "Success", "code": 0}``.
Anything else, including a 200 from a page that is not HEC at all (Splunk
Web on port 8000, a proxy's login page), is reported as not delivered.
"""

from __future__ import annotations

import socket
import time
import urllib.parse

from . import Connector
from ..notify import Message
from ._base import base_url, fail, ok, reason, request, require, value

EVENT_PATH = "/services/collector/event"
DEFAULT_SOURCE = "romarr"
TEST = Message("test", "ROMarr test notification",
               body="If you can read this, the connection works.")


def event_url(cfg: dict) -> str:
    """The HEC event endpoint for the configured address, or ''."""
    base = base_url(cfg)
    if not base:
        return ""
    path = urllib.parse.urlsplit(base).path
    if path.endswith(EVENT_PATH):
        return base
    if path.endswith("/services/collector"):
        return base + "/event"
    return base + EVENT_PATH


def _hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def envelope(cfg: dict, message) -> dict:
    """HEC's JSON event: metadata keys plus the event as an object."""
    event = {"event": message.event, "title": message.title}
    for key, val in (("body", message.body), ("reasons", list(message.reasons)),
                     ("platform", message.platform), ("url", message.url)):
        if val:
            event[key] = val
    out = {"time": round(time.time(), 3), "source": value(cfg, "source") or DEFAULT_SOURCE,
           "event": event}
    host = _hostname()
    if host:
        out["host"] = host
    for key in ("sourcetype", "index"):
        if value(cfg, key):
            out[key] = value(cfg, key)
    return out


def send(cfg: dict, message) -> bool:
    missing = require(cfg, "url", "token")
    if missing:
        return fail("Splunk needs its HEC " + ("address" if missing == "url" else "token"))
    url = event_url(cfg)
    if not url:
        return fail("enter the HEC address as an http:// or https:// address")
    delivered, status, body = request("POST", url, payload=envelope(cfg, message),
                                      headers={"Authorization": f"Splunk {value(cfg, 'token')}"})
    if not delivered:
        if status in (401, 403):
            return fail(f"Splunk refused the HEC token ({reason()})", status)
        if status == 400:
            return fail(f"Splunk refused the event ({reason()})", status)
        return False
    if not isinstance(body, dict) or "code" not in body:
        return fail("the address answered, but not as Splunk's HTTP Event Collector; check "
                    "the URL and port (HEC listens on 8088 unless changed)")
    if body.get("code") != 0:
        return fail(f"Splunk did not take the event: {body.get('text') or 'no reason given'} "
                    f"(code {body.get('code')})")
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Send one event named ``test``, which proves the token and the index."""
    missing = require(cfg, "url", "token")
    if missing:
        return False, "Enter the " + ("HEC URL" if missing == "url" else "HEC token") + " first."
    if not send(cfg, TEST):
        return False, "Not delivered: " + reason()
    return True, (f"Splunk took a test event; search for it with "
                  f"source={value(cfg, 'source') or DEFAULT_SOURCE} \"ROMarr test notification\"")


CONNECTORS = (
    Connector(
        type="splunk", label="Splunk", category="monitoring",
        summary="Sends each event to Splunk's HTTP Event Collector as a JSON event with "
                "the title, reasons and platform.",
        help="Your HTTP Event Collector address with its port, e.g. "
             "https://splunk.example.org:8088. Splunk Cloud: "
             "https://http-inputs-<stack>.splunkcloud.com.",
        fields=("url", "token", "index", "sourcetype", "source"),
        required=("url", "token"),
        field_labels={"url": "HEC URL", "token": "HEC Token", "index": "Index",
                      "sourcetype": "Source Type", "source": "Source"},
        field_help={
            "token": "The token's value from Settings > Data Inputs > HTTP Event Collector. "
                     "HEC itself must be on: Global Settings > All Tokens > Enabled.",
            "index": "Optional. The index to write to; the token must allow it. Empty uses "
                     "the token's default index.",
            "sourcetype": "Optional. Empty uses the token's default; _json makes Splunk "
                          "extract the JSON fields.",
            "source": "Optional. The source field on each event. Empty means romarr.",
        },
        send=send, test=test,
        upstream_url="https://help.splunk.com/en/splunk-enterprise/get-started/get-data-in/9.2/"
                     "get-data-with-http-event-collector/format-events-for-http-event-collector",
        credit="Splunk and its HTTP Event Collector are by Splunk, a Cisco company.",
    ),
)
