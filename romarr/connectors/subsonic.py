"""Subsonic-compatible music servers: rescan after ROMarr imports something.

ROMarr also fetches game soundtracks, and people stream those from Navidrome,
Airsonic-Advanced, gonic or Subsonic itself. They all speak the Subsonic
REST API, so after an import or an upgrade this calls ``startScan`` (API
1.15.0) and the server looks for new music in the background.

Login is Subsonic's token scheme, never the password itself:
``t = md5(password + salt)`` with a fresh random salt ``s`` on every request,
plus ``u`` (user), ``v`` (API version), ``c=ROMarr`` and ``f=json``. A server
that offers OpenSubsonic API keys (Navidrome 0.65 and later) can be given a
key instead, sent alone as ``apiKey`` as that extension requires.

Subsonic servers answer HTTP 200 even when they refuse something and put
``"status": "failed"`` with an error code in the body, so the body is
checked, not only the HTTP status.
"""

from __future__ import annotations

import hashlib
import secrets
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
    40: "wrong username or password",
    41: "token login is not allowed for LDAP accounts; use a local account or an API key",
    42: "the server does not accept this login method; use an API key",
    43: "the server got two kinds of login; fill in either the API key or the "
        "username and password, not both",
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
    if not base_url(cfg):
        return ("enter the music server as an http:// or https:// address, "
                "e.g. http://192.168.1.20:4533")
    if not value(cfg, "key"):
        missing = require(cfg, "user", "password")
        if missing:
            return (f"enter the {'username' if missing == 'user' else 'password'} "
                    "(or an API key instead)")
    return ""


def credentials(cfg: dict, salt: str | None = None) -> dict:
    """The login parameters: ``apiKey`` alone, or ``u``, ``t`` and ``s``.

    The token is ``md5(password + salt)`` in lowercase hex, as the Subsonic
    API specifies; the salt is new for every request unless one is given.
    """
    key = value(cfg, "key")
    if key:
        return {"apiKey": key}
    salt = salt or secrets.token_hex(8)
    password = str(cfg.get("password") or "")
    token = hashlib.md5((password + salt).encode("utf-8"), usedforsecurity=False).hexdigest()
    return {"u": value(cfg, "user"), "t": token, "s": salt}


def _call(cfg: dict, method: str) -> tuple[bool, int, dict]:
    """One API call as ``(ok, http_status, response)``; on failure the reason is recorded."""
    query = {**credentials(cfg), "v": API_VERSION, "c": CLIENT, "f": "json"}
    url = f"{base_url(cfg)}/rest/{method}.view?{urllib.parse.urlencode(query)}"
    done, status, body = request("GET", url)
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
    who = "with the API key" if value(cfg, "key") else f"as {value(cfg, 'user')}"
    return True, (f"Connected to {what} {who}. After an import it starts a library scan; "
                  "the account must be allowed to scan (an admin on Navidrome).")


CONNECTORS = (
    Connector(
        type="subsonic", label="Navidrome / Subsonic", category="media-server",
        summary="Rescans Navidrome, Airsonic-Advanced, gonic or Subsonic after ROMarr "
                "imports game soundtracks.",
        help="The music server's address, e.g. http://192.168.1.20:4533 for Navidrome.",
        fields=("url", "user", "password", "key"),
        required=("url",),
        field_labels={"url": "Server URL", "user": "Username", "password": "Password",
                      "key": "API Key"},
        field_help={
            "url": "The address you open the music server at, e.g. http://192.168.1.20:4533 "
                   "for Navidrome or http://192.168.1.20:4040 for Airsonic-Advanced.",
            "user": "A user that may start library scans (on Navidrome, an admin).",
            "password": "That user's password. ROMarr sends only a salted hash of it, "
                        "never the password itself.",
            "key": "Optional, instead of username and password: an OpenSubsonic API key, "
                   "on servers that issue them (Navidrome 0.65 and later). When set, "
                   "only the key is sent.",
        },
        send=send, test=test, default_events=("import", "upgrade"),
        upstream_url="https://www.subsonic.org/pages/api.jsp",
        credit="The Subsonic API is by Sindre Mehus (Subsonic); OpenSubsonic extends it.",
    ),
)
