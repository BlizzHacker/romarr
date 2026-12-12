"""PagerDuty: open an alert when a download fails or a bad dump is imported.

Sends a ``trigger`` to the Events API v2 (``POST /v2/enqueue``) for the two
events worth waking somebody for, ``failure`` and ``bad-dump``; every other
event is accepted without a request, so subscribing this connection to grabs
cannot page anyone. The ``dedup_key`` is a hash of the title, so the same
title failing again adds to the open alert instead of opening a second one.

The Test button sends a change event (``POST /v2/change/enqueue``), which
PagerDuty shows on the service's recent changes and which pages nobody.
Ruleset and event orchestration keys (they start with ``R``) cannot take
change events, so for those the test only checks the key's shape.
"""

from __future__ import annotations

import hashlib
import re
import socket

from . import Connector
from .. import notify
from ._base import fail, ok, reason, request, require, value

#: Events API hosts, US and EU service regions. Module constants so tests can
#: point them at a local server.
API = "https://events.pagerduty.com"
API_EU = "https://events.eu.pagerduty.com"
#: The events that open an alert, and the alert's severity for each.
SEVERITY = {notify.ON_FAILURE: "error", notify.ON_BAD_DUMP: "warning"}
SUMMARY_LIMIT = 1024
_KEY = re.compile(r"[A-Za-z0-9]{32}")


def _clip(text: str, limit: int) -> str:
    """`text` on one line, cut to `limit` characters with an ellipsis."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _source() -> str:
    try:
        return socket.gethostname() or "ROMarr"
    except OSError:
        return "ROMarr"


def dedup_key(title: str) -> str:
    """The same title always gives the same key, so repeats share one alert."""
    return "romarr-" + hashlib.sha256(str(title).encode("utf-8")).hexdigest()[:40]


def _settings(cfg: dict) -> tuple[str, str, str]:
    """``(api host, routing key, "")`` or ``("", "", why not)``."""
    if require(cfg, "key"):
        return "", "", "PagerDuty needs the Integration Key of an Events API V2 integration"
    key = value(cfg, "key")
    if not _KEY.fullmatch(key):
        return "", "", ("the routing key is the 32-character Integration Key of an Events "
                        "API V2 integration, letters and digits only")
    region = value(cfg, "region").lower()
    if region not in ("", "us", "eu"):
        return "", "", "the region must be us or eu (eu is for accounts at app.eu.pagerduty.com)"
    return (API_EU if region == "eu" else API), key, ""


def trigger(key: str, message) -> dict:
    """The Events API v2 ``trigger`` body for `message`."""
    summary = message.title
    body = " ".join(str(message.body or "").split())
    if body:
        summary = f"{summary}: {body}"
    details = {"event": message.event, "title": message.title}
    for name, val in (("body", message.body), ("reasons", list(message.reasons)),
                      ("platform", message.platform), ("url", message.url)):
        if val:
            details[name] = val
    payload = {"summary": _clip(summary, SUMMARY_LIMIT), "source": _source(),
               "severity": SEVERITY.get(message.event, "error"), "group": "ROMarr",
               "class": message.event, "custom_details": details}
    if str(message.platform or "").strip():
        payload["component"] = message.platform
    out = {"routing_key": key, "event_action": "trigger",
           "dedup_key": dedup_key(message.title), "payload": payload, "client": "ROMarr"}
    if message.url:
        out["client_url"] = message.url
        out["links"] = [{"href": message.url, "text": "Open in ROMarr"}]
    return out


def send(cfg: dict, message) -> bool:
    api, key, problem = _settings(cfg)
    if problem:
        return fail(problem)
    if message.event not in SEVERITY:
        return ok()                       # only failures and bad dumps page anyone
    return request("POST", f"{api}/v2/enqueue", payload=trigger(key, message))[0]


def test(cfg: dict) -> tuple[bool, str]:
    """Send a change event, which reaches the service without paging anyone."""
    api, key, problem = _settings(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    if key.startswith("R"):
        return True, ("The routing key looks right. It is a ruleset or event orchestration "
                      "key, which cannot take change events, so the test sent nothing; the "
                      "first failure will open an alert.")
    change = {"routing_key": key,
              "payload": {"summary": "ROMarr test: this PagerDuty connection works",
                          "source": _source(),
                          "custom_details": {"sent_by": "the Test button in ROMarr"}}}
    if not request("POST", f"{api}/v2/change/enqueue", payload=change)[0]:
        return False, "PagerDuty refused the test change event: " + reason()
    return True, ("PagerDuty took a test change event. It shows under the service's recent "
                  "changes and pages nobody.")


CONNECTORS = (
    Connector(
        type="pagerduty", label="PagerDuty", category="monitoring",
        summary="Opens a PagerDuty alert when a download fails or a bad dump is imported; "
                "repeats of the same title join the open alert.",
        help="The Integration Key of an Events API V2 integration on the PagerDuty service "
             "that should be alerted.",
        fields=("key", "region"),
        required=("key",),
        field_labels={"key": "Integration Key", "region": "Service Region"},
        field_help={
            "key": "In PagerDuty: Services > your service > Integrations > Add an "
                   "integration > Events API V2, then copy the 32-character Integration Key.",
            "region": "Optional. eu for accounts at app.eu.pagerduty.com; empty for the US "
                      "region (app.pagerduty.com).",
        },
        send=send, test=test,
        default_events=(notify.ON_FAILURE, notify.ON_BAD_DUMP),
        upstream_url="https://docs.pagerduty.com/developer/send-alert-event",
        credit="PagerDuty is an incident response platform by PagerDuty, Inc.",
    ),
)
