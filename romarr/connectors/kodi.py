"""Kodi: show ROMarr's events on the TV and rescan Kodi's library.

Talks to Kodi's JSON-RPC API over HTTP: ``POST /jsonrpc`` with
``Content-Type: application/json``, plus HTTP basic auth when Kodi's web
server has a username and password. Kodi only answers once **Settings >
Services > Control > Allow remote control via HTTP** is on.

Every event the connection subscribes to becomes an on-screen notification
(``GUI.ShowNotification``): the title, then the body and the scorer's
reasons on one line, with Kodi's info, warning or error icon. Import and
upgrade can also start ``VideoLibrary.Scan`` and/or ``AudioLibrary.Scan``
(the ``scan`` setting), for people who keep ROMarr's game trailers or
soundtracks in Kodi's library. Other events never scan: a grab or a failure
has put nothing new on disk.

Kodi reads ``[B]``, ``[COLOR red]``, ``[CR]`` and similar as formatting codes
in notification text, so those are shown in round brackets instead and a
release title cannot restyle the popup.
"""

from __future__ import annotations

import base64
import re

from . import Connector
from ._base import base_url, fail, ok, reason, request, require, test_message, value, wants_scan
from ..notify import ON_BAD_DUMP, ON_FAILURE

#: The ``scan`` setting: which Kodi libraries to scan after an import.
SCANS: dict[str, tuple[str, ...]] = {
    "": (), "none": (),
    "video": ("VideoLibrary.Scan",),
    "audio": ("AudioLibrary.Scan",),
    "both": ("VideoLibrary.Scan", "AudioLibrary.Scan"),
}

#: Kodi documents no limit, but its notification shows one title line and
#: about two lines of text, so longer text is cut.
MAX_TITLE = 100
MAX_TEXT = 250

#: Kodi's built-in notification icons.
_IMAGES = {ON_FAILURE: "error", ON_BAD_DUMP: "warning"}

#: Kodi label formatting codes, matched whole so No-Intro and GoodTools tags
#: such as ``[!]`` and ``[b1]`` are left alone.
_TAG = re.compile(
    r"\[(/?(?:b|i|light|uppercase|lowercase|capitalize|color|cr|tabs)\b[^\[\]]*)\]",
    re.IGNORECASE)


def _sentence(text: str) -> str:
    """A reason worded for the Test button: capitalised, with a full stop."""
    text = text.strip()
    return (text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")) if text else text


def _flat(text: str, limit: int) -> str:
    """One line of plain text Kodi will not read as formatting, cut to `limit`."""
    text = _TAG.sub(r"(\1)", " ".join(str(text or "").split()))
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _scan(cfg: dict) -> str:
    return value(cfg, "scan").lower()


def _problem(cfg: dict) -> str:
    """What is wrong with the settings before anything is sent, or ''."""
    if require(cfg, "url"):
        return "Kodi needs its web server URL"
    if not base_url(cfg):
        return ("enter Kodi's web server as an http:// or https:// address, "
                "e.g. http://192.168.1.20:8080")
    if _scan(cfg) not in SCANS:
        return "library scan must be none, video, audio or both"
    return ""


def _endpoint(cfg: dict) -> str:
    base = base_url(cfg)
    return base if base.lower().endswith("/jsonrpc") else base + "/jsonrpc"


def _headers(cfg: dict) -> dict:
    user = value(cfg, "user")
    password = str(cfg.get("password") or "")
    if not user and not password:
        return {}
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def notification(message) -> dict:
    """The ``GUI.ShowNotification`` parameters for one ROMarr event."""
    title = message.title if message.title.startswith("ROMarr") else f"ROMarr: {message.title}"
    text = " · ".join(part for part in (message.body, *message.reasons) if part)
    return {"title": _flat(title, MAX_TITLE),
            "message": _flat(text, MAX_TEXT) or "ROMarr",
            "image": _IMAGES.get(message.event, "info")}


def _call(cfg: dict, method: str, params: dict | None = None) -> tuple[bool, int, object]:
    """One JSON-RPC call as ``(ok, http_status, result)``; on failure the reason is recorded."""
    payload: dict = {"jsonrpc": "2.0", "id": "romarr", "method": method}
    if params:
        payload["params"] = params
    done, status, body = request("POST", _endpoint(cfg), payload=payload, headers=_headers(cfg))
    if not done:
        if status in (401, 403):
            fail(f"Kodi refused the username or password (HTTP {status}); use the ones under "
                 "Settings > Services > Control", status)
        return False, status, None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        error = body["error"]
        detail = " ".join(str(error.get("message") or "").split())[:200]
        fail(f"Kodi refused {method}: error {error.get('code')}"
             + (f" — {detail}" if detail else ""))
        return False, status, None
    if not isinstance(body, dict) or "result" not in body:
        fail("the answer was not Kodi JSON-RPC; check the URL is Kodi's web server "
             "(port 8080 by default)")
        return False, status, None
    return True, status, body["result"]


def send(cfg: dict, message) -> bool:
    """Show the event on screen; on import and upgrade also run the chosen scans."""
    problem = _problem(cfg)
    if problem:
        return fail(problem)
    if not _call(cfg, "GUI.ShowNotification", notification(message))[0]:
        return False
    if wants_scan(message):
        for method in SCANS[_scan(cfg)]:
            if not _call(cfg, method)[0]:
                return False
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Ping Kodi and show a test notification. Never starts a scan."""
    problem = _problem(cfg)
    if problem:
        return False, _sentence(problem)
    done, status, _result = _call(cfg, "JSONRPC.Ping")
    if not done:
        if status in (401, 403) or 200 <= status < 300:   # Kodi, or something, answered
            return False, _sentence(reason())
        return False, "Kodi did not answer: " + reason()
    if not _call(cfg, "GUI.ShowNotification", notification(test_message()))[0]:
        return False, "Kodi answered but did not show the notification: " + reason()
    scans = {"video": "also scans the video library",
             "audio": "also scans the music library",
             "both": "also scans the video and music libraries"}.get(_scan(cfg))
    after = (f"On import and upgrade it {scans}." if scans
             else "It shows notifications only; no library scans are set.")
    return True, f"Kodi answered and a test notification is on screen. {after}"


CONNECTORS = (
    Connector(
        type="kodi", label="Kodi", category="media-server",
        summary="Shows ROMarr's events on your TV through Kodi and can rescan Kodi's "
                "video or music library after an import.",
        help="Kodi's web server address, e.g. http://192.168.1.20:8080.",
        fields=("url", "user", "password", "scan"),
        required=("url",),
        field_labels={"url": "Web Server URL", "user": "Username", "password": "Password",
                      "scan": "Library Scan"},
        field_help={
            "url": "Kodi's web server address, e.g. http://192.168.1.20:8080. In Kodi turn on "
                   "Settings > Services > Control > Allow remote control via HTTP; the port "
                   "is shown there.",
            "user": "The web server username from the same Kodi page (kodi by default). "
                    "Leave empty if Kodi asks for none.",
            "password": "The web server password from the same Kodi page.",
            "scan": "Optional. video, audio or both: after an import or upgrade also scan "
                    "Kodi's video and/or music library. Empty or none only shows the "
                    "notification.",
        },
        send=send, test=test, default_events=("import", "upgrade"),
        upstream_url="https://kodi.wiki/view/JSON-RPC_API",
        credit="Kodi is free software made by Team Kodi and the XBMC Foundation.",
    ),
)
