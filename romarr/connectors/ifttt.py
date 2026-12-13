"""IFTTT: trigger an IFTTT Webhooks applet for each ROMarr event.

``POST https://maker.ifttt.com/trigger/{event}/with/key/{key}`` with a JSON
body of IFTTT's three ingredients:

* ``value1``: the title, e.g. "Imported Chrono Trigger (USA)";
* ``value2``: the body and the scorer's reasons, one per line;
* ``value3``: the link to the ROMarr page, when ROMarr knows its address.

The applet's "Receive a web request" trigger names the event; every ROMarr
event fires that one event name, and the connection's event list chooses
which ROMarr events do. Several connections with different event names
give different applets.
"""

from __future__ import annotations

import re

from . import Connector
from ._base import fail, lines, ok, quote, reason, request, value

#: IFTTT's Webhooks endpoint. Tests point this at a local server.
API = "https://maker.ifttt.com"

_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
_USE_URL = re.compile(r"/use/([A-Za-z0-9_-]+)/?$")


def _key(cfg: dict) -> str:
    """The Webhooks key; the settings page's https://maker.ifttt.com/use/<key> works too."""
    raw = value(cfg, "key")
    found = _USE_URL.search(raw)
    return found.group(1) if found else raw


def payload(message) -> dict:
    return {"value1": message.title, "value2": "\n".join(lines(message)),
            "value3": message.url}


def send(cfg: dict, message) -> bool:
    key, event = _key(cfg), value(cfg, "event")
    if not key:
        return fail("IFTTT needs its Webhooks key")
    if not event:
        return fail("IFTTT needs the event name the applet listens for")
    if not _KEY.match(key):
        return fail("that is not a Webhooks key: copy the part after /use/ on the Webhooks "
                    "settings page (letters, digits, - and _)")
    if "/" in event:
        return fail("the event name cannot contain /; use the applet's Event Name as it is")
    done, status, _ = request(
        "POST", f"{API}/trigger/{quote(event)}/with/key/{quote(key)}", payload=payload(message))
    if not done:
        detail = reason()
        if status in (401, 403):
            detail += (". IFTTT refused the key: copy it again from the Webhooks settings page, "
                       "or regenerate it there")
        return fail(f"IFTTT did not trigger {event}: {detail}", status)
    return ok()


CONNECTORS = (
    Connector(
        type="ifttt", label="IFTTT", category="automation",
        summary="Triggers an IFTTT Webhooks applet for each grab, import and failure, with the "
                "title, details and link as its three values.",
        help="Your Webhooks key, from the Webhooks service's settings page.",
        fields=("key", "event"),
        required=("key", "event"),
        field_labels={"key": "Webhooks Key", "event": "Event Name"},
        field_help={
            "key": "On IFTTT open the Webhooks service > Documentation (or its settings page) "
                   "and copy the key; the whole https://maker.ifttt.com/use/... URL works too.",
            "event": "The Event Name typed into the applet's \"Receive a web request\" trigger, "
                     "e.g. romarr.",
        },
        send=send,
        upstream_url="https://help.ifttt.com/hc/en-us/articles/115010230347",
        credit="IFTTT and its Webhooks service are run by IFTTT Inc.",
    ),
)
