"""Kavita: scan libraries after ROMarr imports something.

ROMarr also fetches game manuals, and Kavita is a common home for manuals
kept as PDF or comic archives. After an import or an upgrade this asks
Kavita to look for new files: ``POST /api/Library/scan-all`` when no library
is chosen, or ``POST /api/Library/scan?libraryId=…`` for each chosen one
(looked up by name or id in ``GET /api/Library/libraries``). Kavita queues
the scan and answers at once.

Login is a Kavita Auth Key, sent in the ``x-api-key`` header as Kavita's API
guide recommends. Older Kavita releases do not read that header; they take
the key at ``POST /api/Plugin/authenticate?apiKey=…&pluginName=ROMarr`` and
hand back a JWT. So when a request with the header is refused with 401,
ROMarr signs in that way once and repeats the request with
``Authorization: Bearer``. Kavita only lets admins scan, so the key must
belong to an admin account.
"""

from __future__ import annotations

import re
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, reason, request, require, value, wants_scan

#: The ``pluginName`` older Kavita releases record for the plugin sign-in.
PLUGIN = "ROMarr"


def _sentence(text: str) -> str:
    """A reason worded for the Test button: capitalised, with a full stop."""
    text = text.strip()
    return (text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")) if text else text


def auth_key(cfg: dict) -> str:
    """The configured key. A pasted OPDS URL (``…/api/opds/<key>``) gives its key."""
    key = value(cfg, "key")
    return key.rstrip("/").rsplit("/", 1)[-1] if "/" in key else key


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
    missing = require(cfg, "url", "key")
    if missing:
        return f"Kavita needs its {'server URL' if missing == 'url' else 'auth key'}"
    if not base_url(cfg):
        return ("enter Kavita as an http:// or https:// address, "
                "e.g. http://192.168.1.20:5000")
    if not auth_key(cfg):
        return "Kavita needs its auth key"
    return ""


def _refused(status: int, doing: str) -> bool:
    """Reword a refused key so the reason says what to fix. Returns False."""
    if status == 401:
        return fail(f"Kavita refused the auth key while {doing} (HTTP 401); copy it again "
                    "from User Settings > 3rd Party Clients", 401)
    if status == 403:
        return fail(f"Kavita refused {doing} (HTTP 403); only an admin account's key may "
                    "scan libraries", 403)
    return False


class _Session:
    """One conversation with Kavita: the auth key, or a plugin JWT if that is refused."""

    def __init__(self, cfg: dict) -> None:
        self.base = base_url(cfg)
        self.key = auth_key(cfg)
        self.headers = {"x-api-key": self.key}
        self.bearer = False
        self._tried = False

    def _plugin_token(self) -> str:
        query = urllib.parse.urlencode({"apiKey": self.key, "pluginName": PLUGIN})
        done, _status, body = request("POST", f"{self.base}/api/Plugin/authenticate?{query}")
        token = body.get("token") if done and isinstance(body, dict) else None
        return str(token).strip() if token else ""

    def call(self, method: str, path: str, doing: str,
             query: dict | None = None) -> tuple[bool, int, object]:
        """One request; the reason is recorded and reworded when it fails."""
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        done, status, body = request(method, url, headers=self.headers)
        if not done and status == 401 and not self._tried:
            self._tried = True
            token = self._plugin_token()
            if token:
                self.headers = {"Authorization": f"Bearer {token}"}
                self.bearer = True
                done, status, body = request(method, url, headers=self.headers)
            else:
                status = 401              # report the key, not the sign-in fallback
        if not done:
            _refused(status, doing)
        return done, status, body

    def libraries(self) -> list[dict] | None:
        """Every library as ``{"id", "name"}``, or None (reason recorded)."""
        done, status, body = self.call("GET", "/api/Library/libraries", "listing libraries")
        if not done and status == 404:   # releases before /libraries listed at /api/Library
            done, status, body = self.call("GET", "/api/Library", "listing libraries")
        if not done:
            return None
        if not isinstance(body, list):
            fail("the answer was not a list of Kavita libraries; check the URL is Kavita "
                 "itself (port 5000 by default)")
            return None
        return [{"id": str(lib["id"]).strip(), "name": str(lib.get("name") or "").strip()}
                for lib in body if isinstance(lib, dict) and str(lib.get("id") or "").strip()]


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


def _unknown(unknown: list[str], libraries: list[dict]) -> str:
    return (f"Kavita has no library {', '.join(repr(u) for u in unknown)}; "
            f"its libraries are: {_names(libraries)}")


def send(cfg: dict, message) -> bool:
    """Scan the chosen libraries (or all) on import and upgrade; skip other events."""
    problem = _problem(cfg)
    if problem:
        return fail(problem)
    if not wants_scan(message):
        return ok()
    session = _Session(cfg)
    wanted = _wanted(cfg)
    if not wanted:
        done = session.call("POST", "/api/Library/scan-all", "starting the scan",
                            {"force": "false"})[0]
        return ok() if done else False
    libraries = session.libraries()
    if libraries is None:
        return False
    chosen, unknown = _choose(libraries, wanted)
    if unknown:
        return fail(_unknown(unknown, libraries))
    for library in chosen:
        if not session.call("POST", "/api/Library/scan",
                            f"scanning {library['name'] or library['id']}",
                            {"libraryId": library["id"], "force": "false"})[0]:
            return False
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Check the key by listing libraries, and the chosen ones. Never scans."""
    problem = _problem(cfg)
    if problem:
        return False, _sentence(problem)
    session = _Session(cfg)
    libraries = session.libraries()
    if libraries is None:
        return False, _sentence(reason())
    wanted = _wanted(cfg)
    chosen, unknown = _choose(libraries, wanted)
    if unknown:
        return False, _sentence(_unknown(unknown, libraries))
    how = " through the plugin sign-in (an older Kavita)" if session.bearer else ""
    which = _names(chosen) if wanted else f"every library ({_names(libraries)})"
    return True, f"Kavita accepted the key{how}. After an import it scans {which}."


CONNECTORS = (
    Connector(
        type="kavita", label="Kavita", category="media-server",
        summary="Scans Kavita libraries after ROMarr imports game manuals kept as PDFs "
                "or comic archives.",
        help="Your Kavita address, e.g. http://192.168.1.20:5000.",
        fields=("url", "key", "library"),
        required=("url", "key"),
        field_labels={"url": "Server URL", "key": "Auth Key", "library": "Libraries"},
        field_help={
            "url": "Your Kavita address, e.g. http://192.168.1.20:5000.",
            "key": "An Auth Key of an admin account: in Kavita open User Settings > 3rd Party "
                   "Clients and copy the Auth key (or paste the OPDS URL; ROMarr takes the "
                   "key from its end).",
            "library": "Optional. The libraries to scan, by name, comma separated "
                       "(e.g. Game Manuals). Empty scans every library.",
        },
        send=send, test=test, default_events=("import", "upgrade"),
        upstream_url="https://wiki.kavitareader.com/guides/api/",
        credit="Kavita is free software by Joseph Milazzo and the Kavita contributors.",
    ),
)
