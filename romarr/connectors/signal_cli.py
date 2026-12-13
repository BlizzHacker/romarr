"""Signal, through a self-hosted signal-cli-rest-api.

Signal has no bot API, so ROMarr talks to bbernhard/signal-cli-rest-api: a
small server you run next to ROMarr that holds a Signal account (registered
to its own number, or linked to your phone like Signal Desktop). Each event
becomes one ``POST /v2/send`` from that account to the recipients you list:
phone numbers, Signal group ids (``group.…``) or both.

The message is sent with ``text_mode: normal`` so nothing in a release title
is read as Signal formatting.
"""

from __future__ import annotations

import re

from . import Connector
from ._base import (base_url, deliver_test, fail, plain, reason, request, require,
                    value)

#: Signal shows this many characters inline. ROMarr's messages are far
#: shorter; a long digest is cut here rather than sent as an attachment.
LIMIT = 2000

LABELS = {"url": "signal-cli-rest-api URL", "number": "Sender Number",
          "recipients": "Recipients"}

#: Something typed as a phone number: digits with optional +, spaces, dots,
#: dashes and brackets. Group ids, UUIDs and usernames pass through as typed.
_PHONE = re.compile(r"^\+?[\d\s().-]+$")
_SEPARATORS = re.compile(r"[\s().-]")


def _address(text: str) -> tuple[str, str]:
    """One sender or recipient, normalised, and a problem with it or ''."""
    text = text.strip()
    if _PHONE.match(text):
        number = _SEPARATORS.sub("", text)
        if not number.startswith("+") or len(number) < 8:
            return "", ("Signal numbers need the international format with + and the "
                        "country code, like +4915112345678")
        return number, ""
    return text, ""


def _recipients(cfg: dict) -> tuple[list[str], str]:
    out = []
    for part in re.split(r"[,;\n]+", value(cfg, "recipients")):
        if not part.strip():
            continue
        address, problem = _address(part)
        if problem:
            return [], f"a recipient is not usable: {problem}"
        if address not in out:
            out.append(address)
    return out, "" if out else "Signal needs at least one recipient"


def _cut(text: str) -> str:
    return text if len(text) <= LIMIT else text[:LIMIT - 1].rstrip() + "…"


def send(cfg: dict, message) -> bool:
    missing = require(cfg, "url", "number", "recipients")
    if missing:
        return fail(f"Signal needs its {LABELS[missing]}")
    base = base_url(cfg)
    if not base:
        return fail("enter the signal-cli-rest-api address as an http:// or https:// "
                    "address, e.g. http://192.168.1.10:8080")
    number, problem = _address(value(cfg, "number"))
    if problem:
        return fail(f"the sender number is not usable: {problem}")
    recipients, problem = _recipients(cfg)
    if problem:
        return fail(problem)
    payload = {"message": _cut(plain(message)), "number": number,
               "recipients": recipients, "text_mode": "normal"}
    return request("POST", f"{base}/v2/send", payload=payload)[0]


def test(cfg: dict) -> tuple[bool, str]:
    """Check the server and that it holds the sender's account, then send a test."""
    missing = require(cfg, "url", "number", "recipients")
    if missing:
        return False, f"Enter the {LABELS[missing]} first."
    base = base_url(cfg)
    if not base:
        return False, "Enter the signal-cli-rest-api address as an http:// or https:// address."
    ok, _status, about = request("GET", f"{base}/v1/about")
    if not ok:
        return False, "signal-cli-rest-api did not answer: " + reason()
    number, _problem = _address(value(cfg, "number"))
    ok, _status, accounts = request("GET", f"{base}/v1/accounts")
    if ok and isinstance(accounts, list) and number.startswith("+") and number not in accounts:
        return False, ("This signal-cli-rest-api has no account for the sender number. "
                       "Register or link the number there first.")
    mode = about.get("mode") if isinstance(about, dict) else ""
    return deliver_test(send, cfg, f"Delivered (signal-cli-rest-api, {mode} mode)"
                        if isinstance(mode, str) and mode else "Delivered")


CONNECTORS = (
    Connector(
        type="signal", label="Signal", category="push",
        summary="Sends grabs, imports and failures as Signal messages to people or "
                "groups, through your own signal-cli-rest-api.",
        help="Where your signal-cli-rest-api listens, e.g. http://192.168.1.10:8080.",
        fields=("url", "number", "recipients"),
        required=("url", "number", "recipients"),
        field_labels=dict(LABELS),
        field_help={
            "url": "Where your signal-cli-rest-api (bbernhard/signal-cli-rest-api) "
                   "listens, e.g. http://192.168.1.10:8080.",
            "number": "The Signal number registered or linked in signal-cli-rest-api, "
                      "with + and the country code, e.g. +4915112345678.",
            "recipients": "Who gets the messages, comma separated: phone numbers with + "
                          "and the country code, and/or group ids like group.ckRzaEd4V... "
                          "(GET /v1/groups/{number} on your signal-cli-rest-api lists "
                          "the groups).",
        },
        send=send, test=test,
        upstream_url="https://bbernhard.github.io/signal-cli-rest-api/",
        credit="signal-cli-rest-api is by Bernhard B. (bbernhard), built on AsamK's "
               "signal-cli. Signal is a product of the Signal Technology Foundation.",
    ),
)
