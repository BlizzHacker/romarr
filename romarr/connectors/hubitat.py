"""Hubitat: hand each event to a Hubitat hub through its Maker API app.

Copy the Maker API cloud HTTPS URL or use an HTTPS reverse proxy for a local hub, e.g.
``https://hub.example/apps/api/12/devices?access_token=...``. ROMarr takes
the app's base (``/apps/api/<app id>``, or ``/api/<hub id>/apps/<app id>``
for a cloud URL) and the access token from whichever of them is pasted, then:

* with a hub variable name: ``GET <base>/hubvariables/<name>/<text>`` sets
  that String hub variable, which must be allowed in Maker API's settings;
* with a device id: ``GET <base>/devices/<id>/<command>/<text>`` runs a
  device command with the text as its argument. The default command,
  ``deviceNotification``, is the one notification devices (the Hubitat
  mobile app, Pushover and the like) take.

The text is the event's title and body on one line. Maker API reads a comma
in that last path segment as the start of another argument, and a slash
would split the segment, so each becomes " - ". It is cut to 255 characters;
a String hub variable holds 256.
"""

from __future__ import annotations

import dataclasses
import re
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, quote, reason, request, secure_endpoint, test_message, value

MAX_TEXT = 255
DEFAULT_COMMAND = "deviceNotification"

#: The Maker API app's base path on the hub (LAN) and on cloud.hubitat.com.
_LAN = re.compile(r"^(?P<base>/apps/api/\d+)(?:/|$)")
_CLOUD = re.compile(r"^(?P<base>/api/[0-9A-Za-z-]+/apps/\d+)(?:/|$)")
#: A device command is a driver method name.
_COMMAND = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def text(message) -> str:
    """Title and body on one line, safe for Maker API's last path segment."""
    parts = [message.title, *str(message.body or "").splitlines()]
    joined = " — ".join(" ".join(part.split()) for part in parts if part.strip())
    joined = re.sub(r" ?[,/\\] ?", " - ", joined).strip()
    return joined if len(joined) <= MAX_TEXT else joined[:MAX_TEXT - 1] + "…"


def endpoint(cfg: dict) -> tuple[str, str]:
    """(app base URL, access token) from a pasted Maker API URL; ValueError says why not."""
    raw = value(cfg, "url")
    if not raw:
        raise ValueError("Hubitat needs one of the URLs from the Maker API app page")
    try:
        parts = urllib.parse.urlsplit(base_url(cfg))
    except ValueError as exc:
        raise ValueError("enter a valid Maker API address") from exc
    if not secure_endpoint(parts) or parts.fragment:
        raise ValueError("use an HTTPS Maker API URL or a numeric loopback address")
    found = _LAN.match(parts.path) or _CLOUD.match(parts.path)
    if not found:
        raise ValueError("paste one of the URLs from the Maker API app page, like "
                         "https://hub.example/apps/api/12/devices?access_token=...")
    token = urllib.parse.parse_qs(parts.query).get("access_token", [""])[0].strip()
    if not token:
        raise ValueError("the Maker API URL must include its ?access_token=...; copy a URL "
                         "from the Maker API app page")
    return f"{parts.scheme}://{parts.netloc}{found.group('base')}", token


def _targets(cfg: dict) -> tuple[str, str, str]:
    """(hub variable, device id, command), validated; ValueError says why not."""
    variable, device = value(cfg, "variable"), value(cfg, "device")
    command = value(cfg, "command") or DEFAULT_COMMAND
    if not variable and not device:
        raise ValueError("enter a hub variable name, a device id, or both")
    if device and not device.isdigit():
        raise ValueError("the device id is a number: Maker API's device list shows it, and "
                         "so does the address of the device's page (/device/edit/<id>)")
    if not _COMMAND.match(command):
        raise ValueError(f"{command!r} is not a device command name, e.g. deviceNotification "
                         "or speak")
    return variable, device, command


def _url(base: str, token: str, *segments: str) -> str:
    path = "/".join(quote(segment) for segment in segments)
    return f"{base}/{path}?access_token={quote(token)}"


def _call(base: str, token: str, *segments: str) -> tuple[bool, int, object]:
    """Send the token only to the configured endpoint and ignore echoed credentials."""
    return request("GET", _url(base, token, *segments),
                   follow_redirects=False, include_error_detail=False)


def _refused(status: int, doing: str) -> bool:
    detail = reason()
    if status == 401:
        detail += ". The access token was refused; copy a fresh URL from the Maker API app page"
    elif status == 404:
        detail += (". Maker API does not offer it: check the device or hub variable is "
                   "selected in the Maker API app, and the command exists for the device")
    return fail(f"Hubitat did not {doing}: {detail}", status)


def send(cfg: dict, message) -> bool:
    try:
        base, token = endpoint(cfg)
        variable, device, command = _targets(cfg)
    except ValueError as exc:
        return fail(str(exc))
    shown = text(message)
    if variable:
        done, status, _ = _call(base, token, "hubvariables", variable, shown)
        if not done:
            return _refused(status, f"set the hub variable {variable}")
    if device:
        done, status, _ = _call(base, token, "devices", device, command, shown)
        if not done:
            return _refused(status, f"run {command} on device {device}")
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Check the token and that the device or variable is exposed, then send a test."""
    try:
        base, token = endpoint(cfg)
        variable, device, command = _targets(cfg)
    except ValueError as exc:
        return False, str(exc)[0].upper() + str(exc)[1:] + "."
    done, status, devices = _call(base, token, "devices")
    if not done:
        _refused(status, "list the Maker API devices")
        return False, reason()[0].upper() + reason()[1:] + "."
    if not isinstance(devices, list):
        return False, ("That URL answered, but not like Maker API. Copy a URL from the Maker "
                       "API app page.")
    if device and device not in {str(d.get("id")) for d in devices if isinstance(d, dict)}:
        return False, (f"Device {device} is not among the devices this Maker API app may use. "
                       "Select it in the Maker API app, or check the id.")
    if variable:
        done, status, _ = _call(base, token, "hubvariables", variable)
        if not done:
            _refused(status, f"find the hub variable {variable}")
            return False, (reason()[0].upper() + reason()[1:] + ". Allow the variable in the "
                           "Maker API app's settings; it must be a String variable.")
    if not send(cfg, dataclasses.replace(test_message(), event="test")):
        return False, "Not delivered: " + reason()
    targets = []
    if variable:
        targets.append(f"hub variable {variable}")
    if device:
        targets.append(f"{command} on device {device}")
    return True, "Sent a test to " + " and ".join(targets) + "."


CONNECTORS = (
    Connector(
        type="hubitat", label="Hubitat", category="home-automation",
        summary="Hands each grab, import and failure to a Hubitat hub through Maker API: "
                "sets a hub variable, or sends it to a device such as the Hubitat mobile app.",
        help="An HTTPS Maker API URL with its access_token. For a local hub, use an HTTPS "
             "reverse proxy, e.g. "
             "https://hub.example/apps/api/12/devices?access_token=...",
        fields=("url", "variable", "device", "command"),
        required=("url",),
        field_labels={"url": "Maker API URL", "variable": "Hub Variable",
                      "device": "Device ID", "command": "Device Command"},
        field_help={
            "variable": "Optional. The name of a String hub variable (Settings > Hub "
                        "Variables). Allow it in the Maker API app too.",
            "device": "Optional. The id of a device selected in the Maker API app, e.g. the "
                      "Hubitat mobile app device, to send each event to.",
            "command": "Optional, default deviceNotification (a push notification). Any "
                       "command that takes one text argument works, e.g. speak.",
        },
        send=send, test=test,
        upstream_url="https://docs2.hubitat.com/en/apps/maker-api",
        credit="Hubitat Elevation and its Maker API app are made by Hubitat, Inc.",
    ),
)
