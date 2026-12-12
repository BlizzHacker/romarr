"""Emby and Jellyfin: scan the library after ROMarr imports something.

ROMarr also fetches game soundtracks, trailers and manuals, and people keep
those in Emby or Jellyfin. After an import or an upgrade this starts a
library scan with an API key:

* no libraries chosen: ``POST /Library/Refresh``, the server-wide scan the
  dashboard's **Scan All Libraries** starts;
* libraries chosen by name or id: each one is looked up among the server's
  libraries and refreshed on its own with ``POST /Items/{id}/Refresh`` and
  the arguments the web UI's per-library **Scan library files** sends
  (recursive, default metadata and image modes, nothing replaced).

The two servers share this API (Jellyfin began as a fork of Emby) but not
the way a key is sent or where the API lives, so each has its own
connection type:

* **Emby** takes the key in ``X-Emby-Token`` and serves the API under
  ``/emby`` (``http://host:8096/emby/Library/Refresh``), as its REST API
  documentation describes. It lists libraries at
  ``/Library/VirtualFolders/Query``; older Emby releases at
  ``/Library/VirtualFolders``, which is tried when the first is missing.
* **Jellyfin** takes the key as ``Authorization: MediaBrowser Token="…"``,
  the form its developers recommend. ``X-Emby-Token``, ``api_key`` and the
  ``/emby`` prefix are deprecated and switched off by default since
  Jellyfin 12.0, so they are not used.

This is separate from ROMarr's JellyEmu library backend
(``LIBRARY_KIND=jellyemu``), which stores the games themselves in Jellyfin.
"""

from __future__ import annotations

import re
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, quote, reason, request, require, value, wants_scan

EMBY = "emby"
JELLYFIN = "jellyfin"

_PRODUCT = {EMBY: "Emby", JELLYFIN: "Jellyfin"}

#: What the web UI sends for a single library's "Scan library files":
#: find new and changed files, fetch metadata for new items only.
REFRESH_ARGS = {"Recursive": "true", "ImageRefreshMode": "Default",
                "MetadataRefreshMode": "Default", "ReplaceAllImages": "false",
                "ReplaceAllMetadata": "false"}


def _sentence(text: str) -> str:
    """A reason worded for the Test button: capitalised, with a full stop."""
    text = text.strip()
    return (text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")) if text else text


def _api(kind: str, base: str) -> str:
    """Where the REST API lives: Emby's under ``/emby``, Jellyfin's at the root."""
    if kind == EMBY and not base.lower().endswith("/emby"):
        return base + "/emby"
    return base


def _headers(kind: str, cfg: dict) -> dict:
    key = value(cfg, "key")
    if kind == JELLYFIN:
        return {"Authorization": f'MediaBrowser Token="{urllib.parse.quote(key, safe="")}"'}
    return {"X-Emby-Token": key}


def _wanted(cfg: dict) -> list[str]:
    """The libraries typed into the settings: names or ids, comma separated."""
    out: list[str] = []
    for part in re.split(r"[,\n]", value(cfg, "library")):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def _problem(kind: str, cfg: dict) -> str:
    """What is wrong with the settings before anything is sent, or ''."""
    missing = require(cfg, "url", "key")
    if missing:
        return f"{_PRODUCT[kind]} needs its {'server URL' if missing == 'url' else 'API key'}"
    if not base_url(cfg):
        return (f"enter the {_PRODUCT[kind]} server as an http:// or https:// address, "
                "e.g. http://192.168.1.20:8096")
    return ""


def _refused(kind: str, status: int, doing: str) -> bool:
    """Reword a refused key so the reason says what to fix. Returns False."""
    if status == 401:
        return fail(f"{_PRODUCT[kind]} refused the API key while {doing} (HTTP 401); "
                    "check it is still listed under API Keys in the dashboard", 401)
    if status == 403:
        return fail(f"{_PRODUCT[kind]} refused {doing} (HTTP 403); use an API key from "
                    "the dashboard's API Keys page, not a user's token", 403)
    return False


def _libraries(kind: str, api: str, cfg: dict) -> list[dict] | None:
    """Every library as ``{"id", "name"}``, or None (reason recorded)."""
    headers = _headers(kind, cfg)
    if kind == EMBY:
        done, status, body = request("GET", f"{api}/Library/VirtualFolders/Query", headers=headers)
        if not done and status == 404:
            done, status, body = request("GET", f"{api}/Library/VirtualFolders", headers=headers)
    else:
        done, status, body = request("GET", f"{api}/Library/VirtualFolders", headers=headers)
    if not done:
        _refused(kind, status, "listing libraries")
        return None
    items = body.get("Items") if isinstance(body, dict) else body
    if not isinstance(items, list):
        fail(f"the answer was not a list of {_PRODUCT[kind]} libraries; check the URL")
        return None
    out = []
    for folder in items:
        if not isinstance(folder, dict):
            continue
        ident = str(folder.get("ItemId") or folder.get("Id") or "").strip()
        if ident:
            out.append({"id": ident, "name": str(folder.get("Name") or "").strip()})
    return out


def _choose(libraries: list[dict], wanted: list[str]) -> tuple[list[dict], list[str]]:
    """The libraries to scan and the entries that matched nothing.

    Each entry matches a library id exactly or a name regardless of case.
    """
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


def _unknown(kind: str, unknown: list[str], libraries: list[dict]) -> str:
    return (f"{_PRODUCT[kind]} has no library {', '.join(repr(u) for u in unknown)}; "
            f"its libraries are: {_names(libraries)}")


def _send(kind: str, cfg: dict, message) -> bool:
    problem = _problem(kind, cfg)
    if problem:
        return fail(problem)
    if not wants_scan(message):
        return ok()
    api = _api(kind, base_url(cfg))
    headers = _headers(kind, cfg)
    wanted = _wanted(cfg)
    if not wanted:
        done, status, _body = request("POST", f"{api}/Library/Refresh", headers=headers)
        return ok() if done else _refused(kind, status, "starting the library scan")
    libraries = _libraries(kind, api, cfg)
    if libraries is None:
        return False
    chosen, unknown = _choose(libraries, wanted)
    if unknown:
        return fail(_unknown(kind, unknown, libraries))
    query = urllib.parse.urlencode(REFRESH_ARGS)
    for library in chosen:
        done, status, _body = request(
            "POST", f"{api}/Items/{quote(library['id'])}/Refresh?{query}", headers=headers)
        if not done:
            return _refused(kind, status, f"scanning {library['name'] or library['id']}")
    return ok()


def _test(kind: str, cfg: dict) -> tuple[bool, str]:
    problem = _problem(kind, cfg)
    if problem:
        return False, _sentence(problem)
    api = _api(kind, base_url(cfg))
    done, status, info = request("GET", f"{api}/System/Info", headers=_headers(kind, cfg))
    if not done:
        if status in (401, 403):
            _refused(kind, status, "reading the server information")
            return False, _sentence(reason())
        if status == 404:
            return False, (f"Nothing answered at {api}/System/Info (HTTP 404). Check the URL, "
                           f"and that the server is {_PRODUCT[kind]}.")
        return False, f"{_PRODUCT[kind]} did not answer: " + reason()
    info = info if isinstance(info, dict) else {}
    name = str(info.get("ServerName") or _PRODUCT[kind]).strip()
    version = str(info.get("Version") or "").strip()
    server = f"{name} ({_PRODUCT[kind]} {version})" if version else name
    wanted = _wanted(cfg)
    if not wanted:
        return True, f"Connected to {server}. After an import it scans every library."
    libraries = _libraries(kind, api, cfg)
    if libraries is None:
        return False, "Could not list the libraries: " + reason()
    chosen, unknown = _choose(libraries, wanted)
    if unknown:
        return False, _sentence(_unknown(kind, unknown, libraries))
    return True, f"Connected to {server}. After an import it scans {_names(chosen)}."


def send_emby(cfg: dict, message) -> bool:
    """Scan Emby's libraries on import and upgrade; skip other events."""
    return _send(EMBY, cfg, message)


def send_jellyfin(cfg: dict, message) -> bool:
    """Scan Jellyfin's libraries on import and upgrade; skip other events."""
    return _send(JELLYFIN, cfg, message)


def check_emby(cfg: dict) -> tuple[bool, str]:
    """Check the Emby server, key and chosen libraries without starting a scan."""
    return _test(EMBY, cfg)


def check_jellyfin(cfg: dict) -> tuple[bool, str]:
    """Check the Jellyfin server, key and chosen libraries without starting a scan."""
    return _test(JELLYFIN, cfg)


CONNECTORS = (
    Connector(
        type="emby", label="Emby", category="media-server",
        summary="Scans Emby libraries after ROMarr imports soundtracks, trailers or manuals.",
        help="Your Emby server address, e.g. http://192.168.1.20:8096.",
        fields=("url", "key", "library"),
        required=("url", "key"),
        field_labels={"url": "Server URL", "key": "API Key", "library": "Libraries"},
        field_help={
            "url": "Your Emby server address, e.g. http://192.168.1.20:8096.",
            "key": "An API key. In Emby's server dashboard choose Advanced (under Expert), "
                   "then Security, and add a key named ROMarr.",
            "library": "Optional. The libraries to scan, by name, comma separated "
                       "(e.g. Game Soundtracks, Trailers). Empty scans every library.",
        },
        send=send_emby, test=check_emby, default_events=("import", "upgrade"),
        upstream_url="https://dev.emby.media/doc/restapi/index.html",
        credit="Emby is made by Emby LLC.",
    ),
    Connector(
        type="jellyfin", label="Jellyfin", category="media-server",
        summary="Scans Jellyfin libraries after ROMarr imports soundtracks, trailers or manuals.",
        help="Your Jellyfin server address, e.g. http://192.168.1.20:8096.",
        fields=("url", "key", "library"),
        required=("url", "key"),
        field_labels={"url": "Server URL", "key": "API Key", "library": "Libraries"},
        field_help={
            "url": "Your Jellyfin server address, e.g. http://192.168.1.20:8096.",
            "key": "An API key. In Jellyfin open Dashboard > API Keys and add a key "
                   "named ROMarr.",
            "library": "Optional. The libraries to scan, by name, comma separated "
                       "(e.g. Game Soundtracks, Trailers). Empty scans every library.",
        },
        send=send_jellyfin, test=check_jellyfin, default_events=("import", "upgrade"),
        upstream_url="https://api.jellyfin.org/",
        credit="Jellyfin is free software by the Jellyfin project.",
    ),
)
