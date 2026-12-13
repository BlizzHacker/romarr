"""openHAB: send each event's title as a command to a String item.

Uses openHAB's REST API: ``POST /rest/items/{item}`` with a ``text/plain``
body sends that text as a command to the item, so rules that trigger on
"received command" run, and with autoupdate on (the default) the item's
state becomes the text. An optional second String item receives the event
name (``grab``, ``import``, ``bad-dump`` ...) first, so a rule woken by the
title can read which event it was.

openHAB grants every LAN client the *user* role by default (Settings > API
Security > Implicit User Role), which is enough to command items, so the
API token is optional; with that setting off, an API token from the openHAB
profile page is needed and goes in ``Authorization: Bearer``.
"""

from __future__ import annotations

import dataclasses
import re

from . import Connector
from ._base import base_url, fail, ok, quote, reason, request, require, test_message, value

#: openHAB item names: letters, digits and underscores, not starting with a digit.
_ITEM = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_LABELS = {"url": "server URL", "item": "item name"}


def _base(cfg: dict) -> str:
    base = base_url(cfg)
    # Accept the REST root (http://openhab:8080/rest) as well as the server.
    return base[:-5] if base.endswith("/rest") else base


def _headers(cfg: dict) -> dict:
    token = value(cfg, "token")
    return {"Authorization": f"Bearer {token}"} if token else {}


def _items(cfg: dict) -> list[tuple[str, str]]:
    """(field, item name) pairs to command, the event item first."""
    pairs = [("event_item", value(cfg, "event_item")), ("item", value(cfg, "item"))]
    return [(name, item) for name, item in pairs if item]


def _check(cfg: dict) -> str:
    missing = require(cfg, "url", "item")
    if missing:
        return f"openHAB needs its {_LABELS[missing]}"
    if not _base(cfg):
        return "enter openHAB's address as an http:// or https:// URL, e.g. http://openhab:8080"
    for _field, item in _items(cfg):
        if not _ITEM.match(item):
            return (f"{item!r} is not an openHAB item name: use the item's Name (letters, "
                    "digits and underscores), not its label")
    return ""


def _refused(status: int, item: str, doing: str = "take the command for") -> bool:
    detail = reason()
    if status == 401:
        detail += (". openHAB wants an API token: create one on your openHAB profile page, "
                   "or turn Implicit User Role back on under Settings > API Security")
    elif status == 404:
        detail += f". There is no item named {item}; item names are case-sensitive"
    elif status == 400:
        detail += f". {item} did not accept text; it must be a String item"
    return fail(f"openHAB did not {doing} {item}: {detail}", status)


def send(cfg: dict, message) -> bool:
    problem = _check(cfg)
    if problem:
        return fail(problem)
    base, headers = _base(cfg), _headers(cfg)
    headers["Content-Type"] = "text/plain; charset=utf-8"
    texts = {"event_item": message.event, "item": message.title or message.event}
    for field, item in _items(cfg):
        done, status, _ = request("POST", f"{base}/rest/items/{quote(item)}",
                                  data=texts[field].encode("utf-8"), headers=headers)
        if not done:
            return _refused(status, item)
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Check each item exists and holds text, then send a test command.

    The test sends the event name ``test`` to the event item, so rules that
    look for ``grab`` or ``import`` stay quiet.
    """
    problem = _check(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    base, headers = _base(cfg), _headers(cfg)
    for _field, item in _items(cfg):
        done, status, body = request("GET", f"{base}/rest/items/{quote(item)}", headers=headers)
        if not done:
            _refused(status, item, "find")
            return False, reason()[0].upper() + reason()[1:] + "."
        kind = str(body.get("type") or "") if isinstance(body, dict) else ""
        if not kind:
            return False, ("That address answered, but not like openHAB's REST API. Enter the "
                           "address you open openHAB at, e.g. http://openhab:8080.")
        if kind.split(":")[0] != "String":
            return False, (f"{item} is a {kind} item. ROMarr sends text, so use a String item.")
    message = dataclasses.replace(test_message(), event="test")
    if not send(cfg, message):
        return False, "Not delivered: " + reason()
    names = " and ".join(item for _field, item in _items(cfg))
    return True, f"Sent \"{message.title}\" to {names}."


CONNECTORS = (
    Connector(
        type="openhab", label="openHAB", category="home-automation",
        summary="Sends each grab, import and failure as a command to an openHAB String item, "
                "so openHAB rules can announce or act on it.",
        help="The address you open openHAB at, e.g. http://openhab:8080.",
        fields=("url", "token", "item", "event_item"),
        required=("url", "item"),
        field_labels={"url": "Server URL", "token": "API Token", "item": "Title Item",
                      "event_item": "Event Item"},
        field_help={
            "token": "Optional while Settings > API Security > Implicit User Role is on (the "
                     "default). Otherwise: openHAB profile page (bottom left) > Create new API "
                     "token, and paste the whole token.",
            "item": "The Name of a String item (not its label), e.g. ROMarr_Last. Each event's "
                    "title is sent to it as a command.",
            "event_item": "Optional. The Name of a second String item that receives the event "
                          "name (grab, import, upgrade, failure, bad-dump, update) just before "
                          "the title.",
        },
        send=send, test=test,
        upstream_url="https://www.openhab.org/docs/configuration/restdocs.html",
        credit="openHAB is an open-source project of the openHAB Foundation.",
    ),
)
