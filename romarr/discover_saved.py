"""Saved Discover filters.

Discover remembers nothing between visits: a shelf, a genre, a platform and a
search box are picked again every time. A saved filter is that set of choices
under a name, kept in settings so it follows the user to another browser.

Only known fields are kept, each checked against what Discover can show, so
a saved entry can never put an unexpected value into the page or the query
string it builds.
"""

from __future__ import annotations

import re
from typing import Any

SETTING_KEY = "discover_saved_filters"
MAX_SAVED = 20
MAX_NAME = 40
MAX_TEXT = 80

MODES = ("library", "web")
LIBRARY_SHELVES = ("top-rated", "recent", "recently-added", "hidden-gems",
                   "multiplayer", "anniversary", "by-genre", "by-franchise",
                   "by-company")
WEB_SHELVES = ("popular", "new", "upcoming", "platform", "scene")
SORTS = ("popular", "released", "rating", "name")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _text(value: Any, limit: int) -> str:
    return _CONTROL.sub("", str(value or "")).strip()[:limit]


def normalize(name: Any, raw: Any) -> dict[str, str]:
    """One saved entry, or ValueError saying what is wrong with it."""
    label = _text(name, MAX_NAME)
    if not label:
        raise ValueError("Give the saved filter a name")
    if not isinstance(raw, dict):
        raise ValueError("filter must be an object")
    mode = str(raw.get("mode") or "library")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    shelves = LIBRARY_SHELVES if mode == "library" else WEB_SHELVES
    shelf = str(raw.get("shelf") or shelves[0])
    if shelf not in shelves:
        raise ValueError(f"{shelf!r} is not a {mode} shelf")
    platform = str(raw.get("platform") or "").strip().lower()
    if platform and not _SLUG.match(platform):
        raise ValueError("platform must be a platform slug")
    sort = str(raw.get("sort") or "popular")
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {', '.join(SORTS)}")
    return {"name": label, "mode": mode, "shelf": shelf,
            "genre": _text(raw.get("genre"), MAX_TEXT), "platform": platform,
            "sort": sort, "q": _text(raw.get("q"), MAX_TEXT)}


def listing(settings: dict[str, Any]) -> list[dict[str, str]]:
    """Saved filters as stored, dropping any entry that no longer validates."""
    out = []
    for entry in settings.get(SETTING_KEY) or []:
        if not isinstance(entry, dict):
            continue
        try:
            out.append(normalize(entry.get("name"), entry))
        except ValueError:
            continue
    return out[:MAX_SAVED]


def save(settings: dict[str, Any], name: Any, raw: Any) -> list[dict[str, str]]:
    """The new list with this filter added, or replacing one of the same name."""
    entry = normalize(name, raw)
    key = entry["name"].casefold()
    rest = [e for e in listing(settings) if e["name"].casefold() != key]
    if len(rest) >= MAX_SAVED:
        raise ValueError(f"At most {MAX_SAVED} saved filters; delete one first")
    return rest + [entry]


def delete(settings: dict[str, Any], name: Any) -> list[dict[str, str]]:
    key = _text(name, MAX_NAME).casefold()
    current = listing(settings)
    kept = [e for e in current if e["name"].casefold() != key]
    if len(kept) == len(current):
        raise KeyError(name)
    return kept
