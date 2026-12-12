"""Plex Media Server: refresh library sections after ROMarr imports something.

ROMarr also fetches game soundtracks, trailers and manuals, and plenty of
people keep those in Plex. After an import or an upgrade this asks Plex to
scan the chosen library sections for new files, which is what **Scan Library
Files** does in Plex Web: ``GET /library/sections/{id}/refresh`` with the
``X-Plex-Token`` header. Plex answers at once and scans in the background.

The sections are listed first (``GET /library/sections``) so a section can be
named by its title as well as its id, and so a typo fails with the list of
real sections instead of a bare 404. Empty means every section.

Plex has answered the refresh to GET since its URL commands were first
documented; its newer API reference lists POST for the same path and keeps
GET for older clients, so a server that refuses GET (404 or 405) is asked
once more with POST.
"""

from __future__ import annotations

import re

from . import Connector
from ._base import base_url, fail, ok, quote, reason, request, require, value, wants_scan

#: Sent as ``X-Plex-Product`` and ``X-Plex-Client-Identifier``: Plex's API
#: reference asks every client to name itself.
PRODUCT = "ROMarr"
CLIENT_ID = "romarr"

_LABELS = {"url": "server URL", "token": "X-Plex-Token"}


def _headers(cfg: dict) -> dict:
    return {"X-Plex-Token": value(cfg, "token"), "X-Plex-Product": PRODUCT,
            "X-Plex-Client-Identifier": CLIENT_ID}


def _sentence(text: str) -> str:
    """A reason worded for the Test button: capitalised, with a full stop."""
    text = text.strip()
    return (text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")) if text else text


def _wanted(cfg: dict) -> list[str]:
    """The sections typed into the settings: ids or titles, comma separated."""
    out: list[str] = []
    for part in re.split(r"[,\n]", value(cfg, "section")):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def _problem(cfg: dict) -> str:
    """What is wrong with the settings before anything is sent, or ''."""
    missing = require(cfg, "url", "token")
    if missing:
        return f"Plex needs its {_LABELS[missing]}"
    if not base_url(cfg):
        return ("enter the Plex server as an http:// or https:// address, "
                "e.g. http://192.168.1.20:32400")
    return ""


def _refused(status: int, doing: str) -> bool:
    """Reword a refused token so the reason says what to fix. Returns False."""
    if status in (401, 403):
        return fail(f"Plex refused the X-Plex-Token while {doing} (HTTP {status}); "
                    "copy a fresh token from Plex Web", status)
    return False


def _sections(base: str, cfg: dict) -> list[dict] | None:
    """Every library section as ``{"key", "title"}``, or None (reason recorded)."""
    done, status, body = request("GET", f"{base}/library/sections", headers=_headers(cfg))
    if not done:
        _refused(status, "listing libraries")
        return None
    container = body.get("MediaContainer") if isinstance(body, dict) else None
    if not isinstance(container, dict):
        fail("the answer was not a Plex library list; check the URL is Plex Media "
             "Server itself (port 32400 by default)")
        return None
    out = []
    for entry in container.get("Directory") or ():
        if isinstance(entry, dict) and str(entry.get("key") or "").strip():
            out.append({"key": str(entry["key"]).strip(),
                        "title": str(entry.get("title") or "").strip()})
    return out


def _choose(sections: list[dict], wanted: list[str]) -> tuple[list[dict], list[str]]:
    """The sections to refresh and the entries that matched nothing.

    Each wanted entry matches a section key exactly or a title regardless of
    case. Nothing wanted means every section.
    """
    if not wanted:
        return list(sections), []
    chosen: list[dict] = []
    unknown: list[str] = []
    for item in wanted:
        hit = next((s for s in sections if s["key"] == item), None) or next(
            (s for s in sections if s["title"].casefold() == item.casefold()), None)
        if hit is None:
            unknown.append(item)
        elif hit not in chosen:
            chosen.append(hit)
    return chosen, unknown


def _names(sections: list[dict], limit: int = 8) -> str:
    titles = [s["title"] or s["key"] for s in sections]
    if len(titles) > limit:
        return ", ".join(titles[:limit]) + f" and {len(titles) - limit} more"
    return ", ".join(titles) or "none"


def _unknown(unknown: list[str], sections: list[dict]) -> str:
    return (f"Plex has no library section {', '.join(repr(u) for u in unknown)}; "
            f"its sections are: {_names(sections, 20)}")


def _refresh(base: str, cfg: dict, key: str) -> bool:
    """Ask Plex to scan one section for new files (reason recorded on failure)."""
    url = f"{base}/library/sections/{quote(key)}/refresh"
    done, status, _body = request("GET", url, headers=_headers(cfg))
    if not done and status in (404, 405):
        done, status, _body = request("POST", url, headers=_headers(cfg))
    if not done:
        return _refused(status, "starting a scan")
    return True


def send(cfg: dict, message) -> bool:
    """Refresh the configured sections on import and upgrade; skip other events."""
    problem = _problem(cfg)
    if problem:
        return fail(problem)
    if not wants_scan(message):
        return ok()
    base = base_url(cfg)
    sections = _sections(base, cfg)
    if sections is None:
        return False
    chosen, unknown = _choose(sections, _wanted(cfg))
    if unknown:
        return fail(_unknown(unknown, sections))
    if not chosen:
        return fail("Plex has no library sections to refresh")
    for section in chosen:
        if not _refresh(base, cfg, section["key"]):
            return False
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Check the token and the chosen sections without starting a scan."""
    problem = _problem(cfg)
    if problem:
        return False, _sentence(problem)
    base = base_url(cfg)
    done, status, root = request("GET", f"{base}/", headers=_headers(cfg))
    if not done:
        if status in (401, 403):
            _refused(status, "connecting")
            return False, _sentence(reason())
        return False, "Plex did not answer: " + reason()
    info = root.get("MediaContainer") if isinstance(root, dict) else None
    info = info if isinstance(info, dict) else {}
    sections = _sections(base, cfg)
    if sections is None:
        return False, "Could not list the libraries: " + reason()
    wanted = _wanted(cfg)
    chosen, unknown = _choose(sections, wanted)
    if unknown:
        return False, _sentence(_unknown(unknown, sections))
    if not chosen:
        return False, "Plex answered, but it has no library sections to refresh."
    name = str(info.get("friendlyName") or "Plex").strip()
    version = str(info.get("version") or "").strip()
    server = f"{name} (Plex Media Server {version})" if version else name
    which = _names(chosen) if wanted else f"all {len(chosen)} sections ({_names(chosen)})"
    return True, f"Connected to {server}. After an import it refreshes {which}."


CONNECTORS = (
    Connector(
        type="plex", label="Plex Media Server", category="media-server",
        summary="Refreshes Plex libraries after ROMarr imports soundtracks, trailers or manuals.",
        help="Your Plex server address, e.g. http://192.168.1.20:32400.",
        fields=("url", "token", "section"),
        required=("url", "token"),
        field_labels={"url": "Server URL", "token": "X-Plex-Token", "section": "Libraries"},
        field_help={
            "url": "Your Plex server address, e.g. http://192.168.1.20:32400.",
            "token": "Your X-Plex-Token. In Plex Web open any library item, view its XML "
                     "(Get Info > View XML) and copy the value after X-Plex-Token= in the "
                     "address bar.",
            "section": "Optional. The libraries to refresh, by name or number, comma "
                       "separated (e.g. Game Soundtracks, Trailers). Empty refreshes every library.",
        },
        send=send, test=test, default_events=("import", "upgrade"),
        upstream_url="https://developer.plex.tv/pms/",
        credit="Plex Media Server is made by Plex, Inc.",
    ),
)
