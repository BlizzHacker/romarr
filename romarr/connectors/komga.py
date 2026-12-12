"""Komga: scan libraries after ROMarr imports something.

ROMarr also fetches game manuals, and Komga is a common home for manuals
kept as PDF or comic archives. After an import or an upgrade this asks Komga
to scan its libraries for new files with
``POST /api/v1/libraries/{libraryId}/scan``; Komga answers 202 Accepted and
scans in the background.

Libraries are listed first (``GET /api/v1/libraries``), so they can be
chosen by name as well as id, and an empty choice scans every library the
account can see.

Komga takes an API key in the ``X-API-Key`` header (Komga 1.20.0 and
later) or HTTP basic auth with the account's email and password. Komga only
lets an ADMIN start a scan, so the key or login must belong to an admin.
"""

from __future__ import annotations

import base64
import re

from . import Connector
from ._base import base_url, fail, ok, quote, reason, request, require, value, wants_scan


def _sentence(text: str) -> str:
    """A reason worded for the Test button: capitalised, with a full stop."""
    text = text.strip()
    return (text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")) if text else text


def _headers(cfg: dict) -> dict:
    key = value(cfg, "key")
    if key:
        return {"X-API-Key": key}
    login = f"{value(cfg, 'user')}:{cfg.get('password') or ''}"
    return {"Authorization": "Basic " + base64.b64encode(login.encode("utf-8")).decode("ascii")}


def _wanted(cfg: dict) -> list[str]:
    """The libraries typed into the settings: names or ids, comma separated."""
    out: list[str] = []
    for part in re.split(r"[,\n]", value(cfg, "library")):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def _problem(cfg: dict) -> str:
    """What is wrong with the settings before anything is sent, or ''."""
    if require(cfg, "url"):
        return "Komga needs its server URL"
    if not base_url(cfg):
        return ("enter Komga as an http:// or https:// address, "
                "e.g. http://192.168.1.20:25600")
    if not value(cfg, "key"):
        missing = require(cfg, "user", "password")
        if missing:
            return (f"enter an API key, or the {'email' if missing == 'user' else 'password'} "
                    "of a Komga admin account")
    return ""


def _refused(status: int, doing: str) -> bool:
    """Reword a refused login so the reason says what to fix. Returns False."""
    if status == 401:
        return fail(f"Komga refused the API key or login while {doing} (HTTP 401)", 401)
    if status == 403:
        return fail(f"Komga refused {doing} (HTTP 403); only an admin account may scan "
                    "libraries", 403)
    return False


def _libraries(cfg: dict) -> list[dict] | None:
    """Every library the account can see, as ``{"id", "name"}``, or None."""
    done, status, body = request("GET", f"{base_url(cfg)}/api/v1/libraries",
                                 headers=_headers(cfg))
    if not done:
        _refused(status, "listing libraries")
        return None
    if not isinstance(body, list):
        fail("the answer was not a list of Komga libraries; check the URL is Komga itself "
             "(port 25600 by default)")
        return None
    return [{"id": str(lib["id"]).strip(), "name": str(lib.get("name") or "").strip()}
            for lib in body if isinstance(lib, dict) and str(lib.get("id") or "").strip()]


def _choose(libraries: list[dict], wanted: list[str]) -> tuple[list[dict], list[str]]:
    """The libraries to scan and the entries that matched nothing.

    Each entry matches a library id exactly or a name regardless of case.
    Nothing wanted means every library.
    """
    if not wanted:
        return list(libraries), []
    chosen: list[dict] = []
    unknown: list[str] = []
    for item in wanted:
        hit = next((lib for lib in libraries if lib["id"] == item), None) or next(
            (lib for lib in libraries if lib["name"].casefold() == item.casefold()), None)
        if hit is None:
            unknown.append(item)
        elif hit not in chosen:
            chosen.append(hit)
    return chosen, unknown


def _names(libraries: list[dict], limit: int = 20) -> str:
    names = [lib["name"] or lib["id"] for lib in libraries]
    if len(names) > limit:
        return ", ".join(names[:limit]) + f" and {len(names) - limit} more"
    return ", ".join(names) or "none"


def _unknown(unknown: list[str], libraries: list[dict]) -> str:
    return (f"Komga has no library {', '.join(repr(u) for u in unknown)}; "
            f"its libraries are: {_names(libraries)}")


def send(cfg: dict, message) -> bool:
    """Scan the chosen libraries on import and upgrade; skip other events."""
    problem = _problem(cfg)
    if problem:
        return fail(problem)
    if not wants_scan(message):
        return ok()
    libraries = _libraries(cfg)
    if libraries is None:
        return False
    chosen, unknown = _choose(libraries, _wanted(cfg))
    if unknown:
        return fail(_unknown(unknown, libraries))
    if not chosen:
        return fail("Komga has no libraries this account can scan")
    for library in chosen:
        done, status, _body = request(
            "POST", f"{base_url(cfg)}/api/v1/libraries/{quote(library['id'])}/scan",
            headers=_headers(cfg))
        if not done:
            return _refused(status, f"scanning {library['name'] or library['id']}")
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Check the login, the admin role and the chosen libraries. Never scans."""
    problem = _problem(cfg)
    if problem:
        return False, _sentence(problem)
    done, status, me = request("GET", f"{base_url(cfg)}/api/v2/users/me",
                               headers=_headers(cfg))
    if not done:
        if status in (401, 403):
            _refused(status, "signing in")
            return False, _sentence(reason())
        if status != 404:                 # 404: a Komga without this endpoint
            return False, "Komga did not answer: " + reason()
        me = None
    me = me if isinstance(me, dict) else {}
    account = str(me.get("email") or "").strip()
    roles = me.get("roles")
    if isinstance(roles, list) and "ADMIN" not in roles:
        return False, (f"Komga accepted the login, but {account or 'this account'} is not an "
                       "admin, and Komga only lets admins scan libraries.")
    libraries = _libraries(cfg)
    if libraries is None:
        return False, "Could not list the libraries: " + reason()
    wanted = _wanted(cfg)
    chosen, unknown = _choose(libraries, wanted)
    if unknown:
        return False, _sentence(_unknown(unknown, libraries))
    if not chosen:
        return False, "Komga answered, but this account sees no libraries to scan."
    who = f" as {account}" if account else ""
    which = _names(chosen) if wanted else f"all {len(chosen)} libraries ({_names(chosen)})"
    return True, f"Connected to Komga{who}. After an import it scans {which}."


CONNECTORS = (
    Connector(
        type="komga", label="Komga", category="media-server",
        summary="Scans Komga libraries after ROMarr imports game manuals kept as PDFs "
                "or comic archives.",
        help="Your Komga address, e.g. http://192.168.1.20:25600.",
        fields=("url", "key", "user", "password", "library"),
        required=("url",),
        field_labels={"url": "Server URL", "key": "API Key", "user": "Email",
                      "password": "Password", "library": "Libraries"},
        field_help={
            "url": "Your Komga address, e.g. http://192.168.1.20:25600.",
            "key": "An API key from an admin account (Komga 1.20 or later): in Komga open "
                   "My Account and generate one. Or leave empty and use the email and "
                   "password below.",
            "user": "Instead of an API key: the email address of a Komga admin account.",
            "password": "That account's password.",
            "library": "Optional. The libraries to scan, by name, comma separated "
                       "(e.g. Game Manuals). Empty scans every library.",
        },
        send=send, test=test, default_events=("import", "upgrade"),
        upstream_url="https://komga.org/docs/openapi/komga-api",
        credit="Komga is free software by Gauthier Roebroeck.",
    ),
)
