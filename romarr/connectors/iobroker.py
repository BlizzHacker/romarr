"""ioBroker: write each event as text into an ioBroker state.

Uses the simple-api adapter's REST interface (port 8087 by default):
``GET /set/<state id>?value=<text>&type=string`` stores the event's title
and body, on one line, in that state. ``type=string`` keeps a title such as
"1942" from being stored as a number. The value is written without the ack
flag, as a command, so a state that another adapter acts on (a messenger's
send state, a speaker's text-to-speech state) does its job, and scripts and
Blockly triggers on the state run as usual.

A login, when the adapter has authentication on, goes in a Basic
``Authorization`` header rather than in the URL, where it would end up in
logs.
"""

from __future__ import annotations

import base64
import dataclasses
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, quote, reason, request, require, test_message, value

#: ioBroker documents no limit for a string state; this keeps the request
#: line short. Long titles end in an ellipsis.
MAX_TEXT = 255

_LABELS = {"url": "simple-api URL", "state": "state ID"}


def text(message) -> str:
    """Title and body on one line, cut to MAX_TEXT characters."""
    parts = [message.title, *str(message.body or "").splitlines()]
    joined = " — ".join(" ".join(part.split()) for part in parts if part.strip())
    return joined if len(joined) <= MAX_TEXT else joined[:MAX_TEXT - 1] + "…"


def _headers(cfg: dict) -> dict:
    user = value(cfg, "user")
    if not user:
        return {}
    pair = f"{user}:{cfg.get('password') or ''}".encode("utf-8")
    return {"Authorization": "Basic " + base64.b64encode(pair).decode("ascii")}


def _check(cfg: dict) -> str:
    missing = require(cfg, "url", "state")
    if missing:
        return f"ioBroker needs its {_LABELS[missing]}"
    if not base_url(cfg):
        return ("enter the simple-api address as an http:// or https:// URL, "
                "e.g. http://iobroker:8087")
    state = value(cfg, "state")
    if any(ch.isspace() for ch in state) or "*" in state:
        return ("the state ID is the object's full ID from the Objects tab, "
                "like 0_userdata.0.romarr, without spaces or wildcards")
    return ""


def _refused(status: int, doing: str) -> bool:
    detail = reason()
    if status == 401:
        detail += (". The simple-api adapter has authentication on: enter an ioBroker "
                   "user and password")
    elif status == 403:
        detail += ". The user may not write this state; check its permissions"
    elif status == 404:
        detail += (". The state does not exist: create it first (Objects tab, e.g. under "
                   "0_userdata.0) as a string state")
    return fail(f"ioBroker did not {doing}: {detail}", status)


def send(cfg: dict, message) -> bool:
    problem = _check(cfg)
    if problem:
        return fail(problem)
    state = value(cfg, "state")
    query = urllib.parse.urlencode({"value": text(message), "type": "string"},
                                   quote_via=urllib.parse.quote, safe="")
    done, status, _ = request("GET", f"{base_url(cfg)}/set/{quote(state)}?{query}",
                              headers=_headers(cfg))
    if not done:
        return _refused(status, f"set {state}")
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Read the state (it must exist and hold text), then write a test value."""
    problem = _check(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    state = value(cfg, "state")
    done, status, body = request("GET", f"{base_url(cfg)}/get/{quote(state)}",
                                 headers=_headers(cfg))
    if not done:
        _refused(status, f"find {state}")
        return False, reason()[0].upper() + reason()[1:] + "."
    if not isinstance(body, dict):
        return False, ("That address answered, but not like ioBroker's simple-api. Enter "
                       "the adapter's address, e.g. http://iobroker:8087.")
    common = body.get("common") if isinstance(body.get("common"), dict) else {}
    kind = str(common.get("type") or "")
    if kind and kind not in ("string", "mixed"):
        return False, (f"{state} is a {kind} state. ROMarr writes text, so use a state of "
                       "type string.")
    if not send(cfg, dataclasses.replace(test_message(), event="test")):
        return False, "Not delivered: " + reason()
    return True, f"Wrote a test value to {state}."


CONNECTORS = (
    Connector(
        type="iobroker", label="ioBroker", category="home-automation",
        summary="Writes each grab, import and failure as text into an ioBroker state through "
                "the simple-api adapter, for scripts, Blockly and dashboards.",
        help="The simple-api adapter's address, e.g. http://iobroker:8087.",
        fields=("url", "state", "user", "password"),
        required=("url", "state"),
        field_labels={"url": "simple-api URL", "state": "State ID", "user": "User Name",
                      "password": "Password"},
        field_help={
            "state": "The full ID of a string state, e.g. 0_userdata.0.romarr. Create it in "
                     "the Objects tab first; ROMarr writes the latest event's text into it.",
            "user": "Optional. Needed only when the simple-api adapter has authentication on: "
                    "an ioBroker user that may write the state.",
            "password": "The password of that user.",
        },
        send=send, test=test,
        upstream_url="https://github.com/ioBroker/ioBroker.simple-api",
        credit="ioBroker and its simple-api adapter are open-source projects of the ioBroker "
               "community.",
    ),
)
