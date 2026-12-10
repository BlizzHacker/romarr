"""Translations for the web UI.

Each language is one JSON file in ``romarr/locales``, named by its language
code. A key is the English text exactly as the UI shows it and its value is
the translation, so a string nobody has translated yet simply stays in
English. Keys that start with ``_`` describe the file and are not strings.

The language is, in order: the one the request names, the ``ui_language``
setting, the browser's Accept-Language, then English.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

SETTING_KEY = "ui_language"
DEFAULT = "en"
LOCALE_DIR = Path(__file__).with_name("locales")
_CODE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})?$")
# Browser tags that mean a language ROMarr ships under another code.
ALIASES = {"no": "nb", "nn": "nb", "in": "id"}


@lru_cache(maxsize=1)
def _catalogs() -> dict[str, dict]:
    """Every language file, read once. Paths come from the folder listing,
    never from a request."""
    out = {}
    for path in sorted(LOCALE_DIR.glob("*.json")):
        code = path.stem.lower()
        if not _CODE.match(code) or code == DEFAULT:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{path.name}: expected an object")
        out[code] = data
    return out


def languages() -> dict[str, str]:
    """{code: name in that language}, English first."""
    out = {DEFAULT: "English"}
    for code, data in _catalogs().items():
        out[code] = str(data.get("_language") or code)
    return out


def strings(code: str) -> dict[str, str]:
    """The translated strings of one language; empty for English."""
    data = _catalogs().get(str(code or "").lower(), {})
    return {k: v for k, v in data.items()
            if not k.startswith("_") and isinstance(v, str) and v.strip()}


def from_accept_language(header: str) -> str:
    """The best language we have for an Accept-Language header."""
    have = languages()
    ranked = []
    for i, part in enumerate(str(header or "").split(",")):
        tag, _, params = part.strip().partition(";")
        tag = tag.strip().lower()
        if not tag or tag == "*":
            continue
        q = 1.0
        m = re.search(r"q\s*=\s*([0-9.]+)", params)
        if m:
            try:
                q = float(m.group(1))
            except ValueError:
                q = 0.0
        if q > 0:
            ranked.append((-q, i, tag))
    for _, _, tag in sorted(ranked):
        base = tag.split("-")[0]
        for candidate in (tag, base, ALIASES.get(base, "")):
            if candidate in have:
                return candidate
    return DEFAULT


def choose(requested: str = "", setting: str = "", accept_language: str = "") -> str:
    have = languages()
    for code in (requested, setting):
        code = str(code or "").strip().lower()
        if code in have:
            return code
    return from_accept_language(accept_language)


def valid_setting(value) -> bool:
    """"" (follow the browser) or a language ROMarr has."""
    return value == "" or (isinstance(value, str) and value in languages())


def payload(requested: str = "", setting: str = "", accept_language: str = "") -> dict:
    code = choose(requested, setting, accept_language)
    return {"language": code, "languages": languages(), "strings": strings(code)}
