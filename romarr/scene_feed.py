"""Scene release feed for Discover, from xREL.to (competitor gap map #8).

xREL publishes scene release dates through a public, keyless JSON API. This
reads its latest-release list, keeps the game and console releases, and hands
Discover one row per release: the release name, the group, when it was pred,
the game it belongs to and, when the release name says so, the platform.

The list is fetched only when someone opens the Scene releases shelf, at most
once every `TTL_SECONDS`, and a failed fetch keeps the last good list with
the error beside it. Nothing about the user's library is sent to xREL.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timezone

import requests

from .platforms import by_slug

log = logging.getLogger(__name__)

LATEST_URL = "https://api.xrel.to/v2/release/latest.json"
SOURCE = "xREL.to"
TTL_SECONDS = 30 * 60
PER_PAGE = 100
#: xREL's `ext_info.type` values for games. PC games are "game".
GAME_TYPES = {"game": "win", "console": ""}
#: Scene platform tags, matched as whole dot/underscore/dash separated tokens.
PLATFORM_TAGS = {
    "NSW": "switch", "PS5": "ps5", "PS4": "ps4", "PS3": "ps3", "PSV": "psvita",
    "XBOX360": "xbox360", "X360": "xbox360",
    "WIIU": "wiiu", "WII": "wii", "3DS": "3ds", "NDS": "nds",
    "MACOS": "mac",
}
_TOKENS = re.compile(r"[._\-\s]+")


def platform_for(release: str, ext_type: str) -> str:
    """The ROMarr platform slug a scene release name declares, or ""."""
    for token in _TOKENS.split(str(release or "").upper()):
        slug = PLATFORM_TAGS.get(token)
        if slug and by_slug(slug) is not None:
            return slug
    fallback = GAME_TYPES.get(ext_type, "")
    return fallback if fallback and by_slug(fallback) is not None else ""


def _when(raw) -> str:
    """xREL's release time (Unix seconds) as an ISO 8601 UTC timestamp."""
    try:
        return datetime.fromtimestamp(int(raw), tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return str(raw or "")


def parse(payload) -> list[dict]:
    """Game and console rows from one `release/latest` response, newest first."""
    rows = []
    items = payload.get("list") if isinstance(payload, dict) else None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        ext = item.get("ext_info") if isinstance(item.get("ext_info"), dict) else {}
        ext_type = str(ext.get("type") or "").lower()
        if ext_type not in GAME_TYPES:
            continue
        flags = item.get("flags") if isinstance(item.get("flags"), dict) else {}
        if flags.get("nuke_rls"):
            continue
        release = str(item.get("dirname") or "").strip()
        if not release:
            continue
        link = str(item.get("link_href") or "")
        rows.append({
            "release": release,
            "title": str(ext.get("title") or release),
            "group": str(item.get("group_name") or ""),
            "released": _when(item.get("time")),
            "kind": ext_type,
            "platform": platform_for(release, ext_type),
            "english": bool(flags.get("english")),
            "fix": bool(flags.get("fix_rls")),
            "link": link if link.startswith("https://") else "",
            "owned": False,
        })
    return rows


class SceneFeed:
    """A cached reader of xREL's latest game and console releases."""

    def __init__(self, session=None, clock=time.monotonic):
        self._session = session or requests
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: list[dict] = []
        self._fetched = None
        self._fetched_at = ""
        self._error = ""

    def latest(self, *, limit: int = 60, refresh: bool = False) -> dict:
        """The cached shelf, fetched again when stale or when asked to."""
        limit = max(1, min(int(limit or 60), PER_PAGE))
        with self._lock:
            stale = self._fetched is None or self._clock() - self._fetched >= TTL_SECONDS
            if stale or refresh:
                self._fetch()
            return {"items": self._rows[:limit], "source": SOURCE,
                    "fetched_at": self._fetched_at, "error": self._error or None}

    def _fetch(self) -> None:
        self._fetched = self._clock()
        try:
            with self._session.get(LATEST_URL, params={"per_page": PER_PAGE},
                                   headers={"User-Agent": "ROMarr (+https://github.com/BlizzHacker/romarr)"},
                                   timeout=(5, 15), allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ValueError(f"xREL answered HTTP {response.status_code}")
                rows = parse(response.json())
        except (requests.RequestException, ValueError) as err:
            log.warning("xREL scene feed unavailable: %s", err.__class__.__name__)
            self._error = (f"Could not read the xREL.to feed ({err.__class__.__name__}); "
                           "showing the last list fetched." if self._rows
                           else f"Could not read the xREL.to feed ({err.__class__.__name__}).")
            return
        self._rows = rows
        self._error = ""
        self._fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
