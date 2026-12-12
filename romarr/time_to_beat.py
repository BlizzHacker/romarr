"""How long a game takes to beat, from IGDB.

IGDB publishes ``game_time_to_beats`` (seconds to finish hastily, normally
and completely, averaged over its users' submissions) through the same
API and credentials ROMarr already uses for metadata. The game page asks
for it separately, so a slow or absent answer never holds the page up, and
answers are cached: a week for a result, an hour for "nothing known".
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from .metadata import igdb_query

TTL_FOUND = 7 * 24 * 3600
TTL_MISSING = 3600
MAX_CACHE = 2000


def _quoted(title: str) -> str:
    """A title safe inside an Apicalypse string literal."""
    return str(title or "").replace("\\", " ").replace('"', " ").strip()[:200]


def lookup(cfg: dict, title: str) -> dict:
    """{game, hastily, normally, completely, count} in seconds, or {}."""
    term = _quoted(title)
    if not term:
        return {}
    games = igdb_query(cfg, "games", f'search "{term}"; fields id,name; limit 1;', strict=True)
    if not games or not isinstance(games[0].get("id"), int):
        return {}
    game = games[0]
    rows = igdb_query(cfg, "game_time_to_beats",
                      f"fields hastily,normally,completely,count; where game_id = {game['id']};",
                      strict=True)
    if not rows:
        return {}
    row = rows[0]

    def seconds(name: str) -> int:
        value = row.get(name)
        return int(value) if isinstance(value, (int, float)) and value > 0 else 0

    out = {"game": str(game.get("name") or ""), "hastily": seconds("hastily"),
           "normally": seconds("normally"), "completely": seconds("completely"),
           "count": int(row.get("count") or 0)}
    if not (out["hastily"] or out["normally"] or out["completely"]):
        return {}
    return out


class TimeToBeat:
    """A cached front for `lookup`, one per service."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 fetch: Callable[[dict, str], dict] = lookup, shared=None):
        self._clock = clock
        self._fetch = fetch
        # A Redis cache shared by several ROMarr instances (#583). Only
        # consulted when one is configured; the in-process dict stays the
        # first stop either way.
        self._shared = shared
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict]] = {}

    def _shared_cache(self):
        """The shared cache when it is backed by Redis, else None."""
        shared = self._shared
        if shared is None:
            from .shared_cache import shared as process_cache
            shared = process_cache()
        return shared if getattr(shared, "backend", "memory") == "redis" else None

    def get(self, cfg: dict | None, title: str) -> dict:
        """{source, configured, ...times} for the game page."""
        if not cfg:
            return {"configured": False, "source": "IGDB"}
        key = " ".join(str(title or "").casefold().split())
        if not key:
            return {"configured": True, "source": "IGDB", "found": False}
        now = self._clock()
        with self._lock:
            hit = self._cache.get(key)
        shared = self._shared_cache()
        remote = shared.get("ttb:" + key) if shared is not None and not (hit and hit[0] > now) else None
        if hit and hit[0] > now:
            result = hit[1]
        elif isinstance(remote, dict):
            result = remote
            with self._lock:
                self._cache[key] = (now + (TTL_FOUND if result else TTL_MISSING), result)
        else:
            try:
                result = self._fetch(cfg, title)
            except Exception:  # noqa: BLE001 - say "unavailable", never break the page
                return {"configured": True, "source": "IGDB", "found": False,
                        "error": "IGDB did not answer"}
            with self._lock:
                if len(self._cache) >= MAX_CACHE:
                    self._cache.clear()
                self._cache[key] = (now + (TTL_FOUND if result else TTL_MISSING), result)
            if shared is not None:
                shared.set("ttb:" + key, result, TTL_FOUND if result else TTL_MISSING)
        return {"configured": True, "source": "IGDB", "found": bool(result), **result}
