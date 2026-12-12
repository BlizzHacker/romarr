"""Domoticz: show each event on a Domoticz Text device, and optionally log it.

Uses Domoticz's JSON API in the form it has had since stable 2023.2,
``/json.htm?type=command&param=<command>`` (the older ``type=<command>``
calls were removed in 2025.1):

* ``param=udevice&idx=<idx>&nvalue=0&svalue=<text>`` sets the Text device;
* ``param=addlogmessage&message=<text>&level=<n>`` also writes it to the
  Domoticz log when asked to (level 4, error, for failures and bad dumps;
  level 2, status, for the rest).

Every answer carries ``"status": "OK"`` or ``"ERR"``; anything but OK fails.
A login goes in a Basic ``Authorization`` header. Domoticz accepts Basic
credentials only over HTTPS unless its "Allow Basic Authentication over
plain HTTP" setting is on; a client in its Trusted Networks needs none.
"""

from __future__ import annotations

import base64
import dataclasses
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, reason, request, require, test_message, value

#: Domoticz documents no limit for a Text device; this keeps the request
#: line short and the tile readable.
MAX_TEXT = 255

_LABELS = {"url": "server URL", "idx": "device idx"}
_ERROR_EVENTS = ("failure", "bad-dump")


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


def _url(base: str, **params: str) -> str:
    query = urllib.parse.urlencode({"type": "command", **params},
                                   quote_via=urllib.parse.quote, safe="")
    return f"{base}/json.htm?{query}"


def _check(cfg: dict) -> str:
    missing = require(cfg, "url", "idx")
    if missing:
        return f"Domoticz needs its {_LABELS[missing]}"
    if not base_url(cfg):
        return "enter Domoticz's address as an http:// or https:// URL, e.g. http://domoticz:8080"
    if not value(cfg, "idx").isdigit():
        return ("the device idx is a number: Setup > Devices shows it in the Idx column "
                "of the Text device")
    return ""


def _call(cfg: dict, what: str, **params: str):
    """One API call; the parsed answer when its status is OK, else None."""
    done, status, body = request("GET", _url(base_url(cfg), **params), headers=_headers(cfg))
    if not done:
        detail = reason()
        if status == 401:
            detail += (". Check the user name and password. Over plain http Domoticz also needs "
                       "\"Allow Basic Authentication over plain HTTP\" turned on in its settings, "
                       "or ROMarr's address in Trusted Networks")
        fail(f"Domoticz did not {what}: {detail}", status)
        return None
    if not isinstance(body, dict) or "status" not in body:
        fail(f"Domoticz did not {what}: the address answered, but not with Domoticz's JSON")
        return None
    if body.get("status") != "OK":
        said = body.get("message") or body.get("title") or ""
        fail(f"Domoticz did not {what}: it answered status {body.get('status')}"
             + (f" ({said})" if said else ""))
        return None
    return body


def send(cfg: dict, message) -> bool:
    problem = _check(cfg)
    if problem:
        return fail(problem)
    idx, shown = value(cfg, "idx"), text(message)
    if _call(cfg, f"update device {idx}", param="udevice", idx=idx,
             nvalue="0", svalue=shown) is None:
        return False
    if value(cfg, "log").lower() in ("yes", "true", "on", "1"):
        level = "4" if message.event in _ERROR_EVENTS else "2"
        if _call(cfg, "add the log message", param="addlogmessage",
                 message=f"ROMarr: {shown}", level=level) is None:
            return False
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Read the version, check the device is a Text device, then send a test."""
    problem = _check(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    about = _call(cfg, "answer", param="getversion")
    if about is None:
        return False, reason()[0].upper() + reason()[1:] + "."
    idx = value(cfg, "idx")
    found = _call(cfg, f"find device {idx}", param="getdevices", rid=idx)
    if found is None:
        return False, reason()[0].upper() + reason()[1:] + "."
    devices = found.get("result") or []
    if not devices or not isinstance(devices[0], dict):
        return False, (f"Domoticz has no device with idx {idx} that this login can see. "
                       "Setup > Devices lists each device's Idx.")
    device = devices[0]
    name = str(device.get("Name") or f"idx {idx}")
    subtype = str(device.get("SubType") or "")
    if subtype not in ("Text", "Alert"):
        kind = "/".join(part for part in (str(device.get("Type") or ""), subtype) if part)
        return False, (f"{name} is a {kind or 'different'} device. ROMarr writes text: make a "
                       "Text device (Setup > Hardware > a Dummy hardware > Create Virtual "
                       "Sensors > Text) and use its idx.")
    if not send(cfg, dataclasses.replace(test_message(), event="test")):
        return False, "Not delivered: " + reason()
    version = about.get("version")
    return True, f"Sent a test to {name}" + (f" on Domoticz {version}." if version else ".")


CONNECTORS = (
    Connector(
        type="domoticz", label="Domoticz", category="home-automation",
        summary="Shows the latest grab, import or failure on a Domoticz Text device and can "
                "add it to the Domoticz log.",
        help="The address you open Domoticz at, e.g. http://domoticz:8080.",
        fields=("url", "user", "password", "idx", "log"),
        required=("url", "idx"),
        field_labels={"url": "Server URL", "user": "User Name", "password": "Password",
                      "idx": "Text Device Idx", "log": "Also Log"},
        field_help={
            "user": "Optional. A Domoticz user (Setup > More Options > Users). Leave empty when "
                    "ROMarr's address is in Domoticz's Trusted Networks.",
            "password": "The password of that user.",
            "idx": "The Idx of a Text device, from Setup > Devices. To make one: Setup > "
                   "Hardware, add a Dummy hardware, then Create Virtual Sensors > Text.",
            "log": "Optional. 'yes' also writes each event to the Domoticz log (failures and "
                   "bad dumps as errors).",
        },
        send=send, test=test,
        upstream_url="https://wiki.domoticz.com/Domoticz_API/JSON_URL%27s",
        credit="Domoticz is an open-source home automation system by the Domoticz team.",
    ),
)
