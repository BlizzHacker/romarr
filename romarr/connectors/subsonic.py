"""Rescan Navidrome and compatible OpenSubsonic music servers after imports.

The connector uses an API key and sends it as a form parameter to the server
configured by the operator. For each request, check the Subsonic response
status as well as the HTTP status.
"""

from __future__ import annotations

import ipaddress
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, reason, request, require, value, wants_scan

#: The lowest API version with ``startScan``; servers refuse a newer
#: version than their own, so asking for the oldest that works suits most.
API_VERSION = "1.15.0"
CLIENT = "ROMarr"

#: What to do about each documented Subsonic / OpenSubsonic error code.
_HINTS = {
    10: "a required parameter is missing",
    20: "the server wants a newer client",
    30: "the server's Subsonic API is older than 1.15.0, which added startScan; "
        "update the server",
    42: "this server must support OpenSubsonic API key authentication",
    44: "the API key is not valid",
    50: "this account may not start a scan; use an admin account",
}


def _sentence(text: str) -> str:
    """A reason worded for the Test button: capitalised, with a full stop."""
    text = text.strip()
    return (text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")) if text else text


def _problem(cfg: dict) -> str:
    """What is wrong with the settings before anything is sent, or ''."""
    if require(cfg, "url"):
        return "the music server needs its URL"
    try:
        uri = urllib.parse.urlsplit(base_url(cfg))
        host = uri.hostname
        if not host or uri.username is not None or uri.password is not None or uri.query or uri.fragment:
            return "enter an HTTPS music server address without credentials, query or fragment"
        if uri.port == 0:
            return "enter a valid music server port"
    except ValueError:
        return "enter a valid HTTPS music server address"
    if uri.scheme != "https":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            return "use an https:// music server address or a numeric loopback address"
    if not value(cfg, "key"):
        return "enter an OpenSubsonic API key"
    return ""


def _call(cfg: dict, method: str) -> tuple[bool, int, dict]:
    """One API call as ``(ok, http_status, response)``; on failure the reason is recorded."""
    fields = {"apiKey": value(cfg, "key"), "v": API_VERSION, "c": CLIENT, "f": "json"}
    url = f"{base_url(cfg)}/rest/{method}.view"
    done, status, body = request("POST", url, form=fields, follow_redirects=False)
    if not done:
        return False, status, {}
    answer = body.get("subsonic-response") if isinstance(body, dict) else None
    if not isinstance(answer, dict):
        fail("the answer was not a Subsonic API response; check the URL is the "
             "address you open the server's web page at")
        return False, status, {}
    if answer.get("status") != "ok":
        error = answer.get("error") if isinstance(answer.get("error"), dict) else {}
        code = error.get("code")
        message = " ".join(str(error.get("message") or "").split())[:200]
        hint = _HINTS.get(code) if isinstance(code, int) and not isinstance(code, bool) else None
        if hint and hint.casefold() in message.casefold():
            hint = None                       # the server already said it
        detail = "; ".join(part for part in (message, hint) if part)
        fail(f"the server refused {method} (error {code})" + (f": {detail}" if detail else ""))
        return False, status, {}
    return True, status, answer


def send(cfg: dict, message) -> bool:
    """Start a library scan on import and upgrade; skip other events."""
    problem = _problem(cfg)
    if problem:
        return fail(problem)
    if not wants_scan(message):
        return ok()
    return ok() if _call(cfg, "startScan")[0] else False


def test(cfg: dict) -> tuple[bool, str]:
    """Check the login with ``ping``. Never starts a scan."""
    problem = _problem(cfg)
    if problem:
        return False, _sentence(problem)
    done, status, answer = _call(cfg, "ping")
    if not done:
        if 200 <= status < 300:               # it answered, and refused
            return False, _sentence(reason())
        return False, "The music server did not answer: " + reason()
    server = " ".join(str(part) for part in (answer.get("type"), answer.get("serverVersion"))
                      if part)
    api = str(answer.get("version") or "").strip()
    what = f"{server} (Subsonic API {api})" if server and api else (
        server or (f"a Subsonic API {api} server" if api else "the server"))
    return True, (f"Connected to {what} with the API key. After an import it starts a library scan; "
                  "the account must be allowed to scan (an admin on Navidrome).")


CONNECTORS = (
    Connector(
        type="subsonic", label="Navidrome / OpenSubsonic", category="media-server",
        summary="Rescans Navidrome or a compatible OpenSubsonic server after ROMarr imports soundtracks.",
        help="Use an HTTPS server and an OpenSubsonic API key that can start scans.",
        fields=("url", "key"),
        required=("url", "key"),
        field_labels={"url": "Server URL", "key": "API Key"},
        field_help={
            "url": "The HTTPS address you use to open the music server.",
            "key": "An OpenSubsonic API key for an account allowed to start library scans.",
        },
        send=send, test=test, default_events=("import", "upgrade"),
        upstream_url="https://opensubsonic.github.io/docs/api-reference/",
        credit="The Subsonic API is by Sindre Mehus (Subsonic); OpenSubsonic extends it.",
    ),
)
