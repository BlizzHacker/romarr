"""Trending mods for a PC game, from Nexus Mods.

Nexus Mods publishes the mods trending for each game through its public API
(``https://api.nexusmods.com/v1``). Every call needs the user's own API key,
from their Nexus Mods account settings, sent in the ``apikey`` header with
``Application-Name`` and ``Application-Version`` as Nexus asks.

Off until ``nexus_mods_api_key`` is set. Calls happen only when someone
opens a game page, never in the background, and answers are cached: the
game list for a week, a game's trending mods for six hours, "nothing found"
for an hour. The key never leaves the server; the page gets names, links and
counts only.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from typing import Callable

import requests

SETTING_KEY = "nexus_mods_api_key"
API = "https://api.nexusmods.com/v1"
SITE = "https://www.nexusmods.com"
APP_NAME = "ROMarr"
TIMEOUT = 10
TTL_GAMES = 7 * 24 * 3600
TTL_FOUND = 6 * 3600
TTL_MISSING = 3600
MAX_CACHE = 500
MAX_MODS = 10
_DOMAIN = re.compile(r"^[a-z0-9]+$")


def normalize(title: str) -> str:
    """A title reduced to letters and digits, for matching game names."""
    text = unicodedata.normalize("NFKD", str(title or "")).encode("ascii", "ignore").decode()
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", text.lower())
    text = text.replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", "", text)


def headers(key: str, version: str) -> dict:
    return {"apikey": key, "Application-Name": APP_NAME,
            "Application-Version": str(version or "0"), "Accept": "application/json"}


def find_domain(games: list, title: str) -> str:
    """The Nexus game domain for a title, or '' when no game name matches."""
    want = normalize(title)
    if not want:
        return ""
    best = ("", -1)
    for game in games or []:
        if not isinstance(game, dict):
            continue
        domain = str(game.get("domain_name") or "")
        if not _DOMAIN.match(domain):
            continue
        if normalize(game.get("name")) == want:
            downloads = game.get("downloads") if isinstance(game.get("downloads"), int) else 0
            if downloads > best[1]:
                best = (domain, downloads)
    return best[0]


def summarize(domain: str, mods: list) -> list[dict]:
    """The fields the page shows, for the first MAX_MODS usable mods."""
    out = []
    for mod in mods or []:
        if not isinstance(mod, dict) or not mod.get("available", True):
            continue
        mod_id = mod.get("mod_id")
        name = str(mod.get("name") or "").strip()
        if not isinstance(mod_id, int) or not name or mod.get("contains_adult_content"):
            continue
        out.append({
            "name": name[:120],
            "summary": re.sub(r"<[^>]+>", "", str(mod.get("summary") or ""))[:240],
            "author": str(mod.get("author") or "")[:80],
            "endorsements": int(mod.get("endorsement_count") or 0),
            "url": f"{SITE}/{domain}/mods/{mod_id}",
        })
        if len(out) >= MAX_MODS:
            break
    return out


def fetch_json(path: str, key: str, version: str, get=requests.get):
    response = get(API + path, headers=headers(key, version), timeout=TIMEOUT)
    if response.status_code == 401:
        raise PermissionError("Nexus Mods refused the API key")
    if response.status_code == 429:
        raise RuntimeError("Nexus Mods rate limit reached; try again later")
    response.raise_for_status()
    return response.json()


class TrendingMods:
    """Cached trending-mod lookups, one per service."""

    def __init__(self, version: str = "", clock: Callable[[], float] = time.monotonic,
                 fetch: Callable = fetch_json):
        self.version = version
        self.clock = clock
        self.fetch = fetch
        self._lock = threading.Lock()
        self._games: tuple[float, str, list] | None = None
        self._cache: dict[tuple[str, str], tuple[float, dict]] = {}

    def _game_list(self, key: str) -> list:
        now = self.clock()
        marker = str(hash(key))
        with self._lock:
            if self._games and self._games[1] == marker and now < self._games[0]:
                return self._games[2]
        games = self.fetch("/games.json", key, self.version)
        games = games if isinstance(games, list) else []
        with self._lock:
            self._games = (now + TTL_GAMES, marker, games)
        return games

    def get(self, key: str, title: str) -> dict:
        """{configured, game, domain, mods, page[, error]}; never raises."""
        key = str(key or "").strip()
        if not key:
            return {"configured": False, "mods": []}
        cache_key = (str(hash(key)), normalize(title))
        now = self.clock()
        with self._lock:
            hit = self._cache.get(cache_key)
            if hit and now < hit[0]:
                return hit[1]
        try:
            domain = find_domain(self._game_list(key), title)
            if not domain:
                out = {"configured": True, "domain": "", "mods": []}
            else:
                mods = summarize(domain, self.fetch(f"/games/{domain}/mods/trending.json",
                                                    key, self.version))
                out = {"configured": True, "domain": domain, "mods": mods,
                       "page": f"{SITE}/{domain}/mods/trending"}
        except PermissionError as err:
            return {"configured": True, "mods": [], "error": str(err)}
        except (requests.RequestException, RuntimeError, ValueError) as err:
            message = str(err) if isinstance(err, RuntimeError) else "Nexus Mods did not answer"
            return {"configured": True, "mods": [], "error": message}
        ttl = TTL_FOUND if out["mods"] else TTL_MISSING
        with self._lock:
            if len(self._cache) >= MAX_CACHE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[cache_key] = (now + ttl, out)
        return out
