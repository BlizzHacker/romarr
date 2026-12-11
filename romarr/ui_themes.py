"""Themes for the web UI: the shipped gallery and the ones people make.

The stylesheet in ``romarr/ui.py`` already draws every colour from a small set
of custom properties -- a mode is nothing but a block of overrides. A theme is
that same block written down as data: one hex colour per token, a base mode
that supplies the shadows and the browser's ``color-scheme``, and a corner
radius picked from three fixed sizes.

That is the whole format, on purpose. A theme people pass around is text from
a stranger, so it carries no CSS, no selectors, no URLs and no script: every
colour must be ``#rrggbb``, every other field is a short plain string or one
word from a fixed list, and unknown keys are refused rather than ignored. The
worst a submitted theme can do is look ugly, and it cannot even do that by
being unreadable -- text against its backgrounds has to clear WCAG contrast.

Built-in and community themes ship as JSON files in ``romarr/themes``; the ones
a user imports or builds in the editor are kept in settings so they follow the
user to another browser. Which theme is showing is a per-browser choice, like
the mode and accent already are.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SCHEMA = 1
SETTING_KEY = "custom_themes"
MAX_CUSTOM = 50
MAX_BYTES = 8 * 1024
MAX_NAME = 40
MAX_AUTHOR = 40
MAX_DESCRIPTION = 160

THEME_DIR = Path(__file__).with_name("themes")

# Order matters only for display: the editor lists them like this.
TOKENS = (
    "bg", "surface", "surface-2", "surface-3",
    "rail", "rail-2", "line", "line-soft",
    "fg", "fg-2", "dim",
    "ok", "warn", "bad", "info",
    "art", "accent",
)
TOKEN_LABELS = {
    "bg": "Page background", "surface": "Cards", "surface-2": "Raised cards",
    "surface-3": "Badges and scrollbars", "rail": "Sidebar",
    "rail-2": "Sidebar hover", "line": "Borders", "line-soft": "Faint borders",
    "fg": "Text", "fg-2": "Secondary text", "dim": "Muted text",
    "ok": "Success", "warn": "Warning", "bad": "Error", "info": "Info",
    "art": "Behind cover art", "accent": "Accent",
}
# The modes the stylesheet itself defines. A theme names one so it inherits
# that mode's shadows and colour-scheme; nothing else of the mode survives.
BASES = ("dark", "light", "sepia")
# Fixed sizes, never free numbers: a radius is the one non-colour a theme
# changes, and a list is the only way to promise it cannot break a layout.
RADII = {
    "sharp": ("3px", "5px", "7px"),
    "default": ("7px", "11px", "15px"),
    "round": ("10px", "16px", "22px"),
}
FIELDS = ("romarr_theme", "id", "name", "author", "description", "base",
          "radius", "colors")
REQUIRED = ("romarr_theme", "id", "name", "base", "colors")

# Text and the surface it sits on, with the contrast each must clear. Body text
# gets WCAG AA (4.5:1); muted text and status colours, which are never the only
# carrier of meaning here, get the 3:1 AA allows for large text and UI parts.
CONTRAST = (
    ("fg", "bg", 4.5), ("fg", "surface", 4.5), ("fg", "surface-2", 4.5),
    ("fg", "rail", 4.5), ("fg-2", "surface", 4.5), ("fg-2", "rail", 4.5),
    ("dim", "surface", 3.0),
    ("ok", "surface", 3.0), ("warn", "surface", 3.0),
    ("bad", "surface", 3.0), ("info", "surface", 3.0),
)

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# Plain prose only: angle brackets, braces and the rest of CSS/HTML syntax have
# no place in a name, and refusing them is simpler than proving every place
# that shows one escapes it.
_UNSAFE = re.compile(r"[<>{}\\`;]")


class ThemeError(ValueError):
    """A theme that does not validate; ``problems`` lists every reason."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _rgb(value: str) -> tuple[int, int, int]:
    h = value.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def luminance(value: str) -> float:
    """WCAG relative luminance of a ``#rrggbb`` colour."""
    def channel(c: int) -> float:
        v = c / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in _rgb(value))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio between two ``#rrggbb`` colours."""
    x, y = luminance(a), luminance(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


def _colour(value: Any) -> str | None:
    if not isinstance(value, str) or not _HEX.match(value.strip()):
        return None
    h = value.strip().lstrip("#").lower()
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return "#" + h


def _text(problems: list[str], field: str, value: Any, limit: int,
          required: bool) -> str:
    if value is None or value == "":
        if required:
            problems.append(f"{field} is required")
        return ""
    if not isinstance(value, str):
        problems.append(f"{field} must be text")
        return ""
    text = _CONTROL.sub(" ", value).strip()
    if len(text) > limit:
        problems.append(f"{field} is longer than {limit} characters")
    if _UNSAFE.search(text):
        problems.append(f"{field} may not contain < > {{ }} \\ ` or ;")
    return text[:limit]


def normalize(raw: Any) -> dict[str, Any]:
    """A checked, canonical theme, or ThemeError listing everything wrong."""
    if not isinstance(raw, dict):
        raise ThemeError(["a theme must be a JSON object"])
    problems: list[str] = []
    unknown = sorted(set(raw) - set(FIELDS))
    if unknown:
        problems.append("unknown field " + ", ".join(repr(k) for k in unknown)
                        + "; a theme holds only " + ", ".join(FIELDS))
    for field in REQUIRED:
        if field not in raw:
            problems.append(f"{field} is required")
    if "romarr_theme" in raw and raw.get("romarr_theme") != SCHEMA:
        problems.append(f"romarr_theme must be {SCHEMA}")

    ident = raw.get("id")
    if "id" in raw and (not isinstance(ident, str) or not _ID.match(ident)):
        problems.append("id must be 2-40 lowercase letters, digits or hyphens, "
                        "starting with a letter or digit")
        ident = ""
    name = _text(problems, "name", raw.get("name"), MAX_NAME, "name" in raw)
    author = _text(problems, "author", raw.get("author"), MAX_AUTHOR, False)
    description = _text(problems, "description", raw.get("description"),
                        MAX_DESCRIPTION, False)
    base = raw.get("base")
    if "base" in raw and base not in BASES:
        problems.append("base must be one of " + ", ".join(BASES))
    radius = raw.get("radius", "default")
    if radius not in RADII:
        problems.append("radius must be one of " + ", ".join(RADII))

    colours: dict[str, str] = {}
    given = raw.get("colors")
    if "colors" in raw and not isinstance(given, dict):
        problems.append("colors must be an object of token: #rrggbb")
        given = {}
    given = given or {}
    extra = sorted(set(given) - set(TOKENS))
    if extra:
        problems.append("unknown colour " + ", ".join(repr(k) for k in extra))
    for token in TOKENS:
        if token not in given:
            if "colors" in raw:
                problems.append(f"colors.{token} is missing")
            continue
        value = _colour(given[token])
        if value is None:
            problems.append(f"colors.{token} must be a hex colour like #1a2b3c")
        else:
            colours[token] = value

    if len(colours) == len(TOKENS):
        for fg, bg, need in CONTRAST:
            ratio = contrast(colours[fg], colours[bg])
            if ratio < need:
                problems.append(f"{fg} on {bg} is {ratio:.2f}:1; it needs "
                                f"{need:g}:1 to stay readable")
        if base in BASES:
            dark_bg = luminance(colours["bg"]) < luminance(colours["fg"])
            if base == "dark" and not dark_bg:
                problems.append("base is dark but the background is lighter "
                                "than the text; use base light or sepia")
            if base in ("light", "sepia") and dark_bg:
                problems.append(f"base is {base} but the background is darker "
                                "than the text; use base dark")
    if problems:
        raise ThemeError(problems)
    theme: dict[str, Any] = {"romarr_theme": SCHEMA, "id": ident, "name": name}
    if author:
        theme["author"] = author
    if description:
        theme["description"] = description
    theme.update({"base": base, "radius": radius, "colors": colours})
    return theme


def parse(text: str | bytes) -> dict[str, Any]:
    """A theme from a JSON document, size-capped before it is parsed."""
    if isinstance(text, str):
        text = text.encode("utf-8")
    if len(text) > MAX_BYTES:
        raise ThemeError([f"a theme file is at most {MAX_BYTES // 1024} KB"])
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ThemeError([f"not valid JSON: {exc}"]) from None
    return normalize(raw)


def dumps(theme: dict[str, Any]) -> str:
    """The canonical file form: what Download writes and the repo stores."""
    return json.dumps(theme, indent=2, ensure_ascii=False) + "\n"


def builtin() -> list[dict[str, Any]]:
    """Every theme shipped in ``romarr/themes``, the stylesheet's own first.

    A file that fails to validate is skipped rather than fatal, so one bad
    community theme can never stop the UI from loading; CI refuses such a file
    long before it ships (``tests/test_ui_themes.py``).
    """
    out = []
    for path in sorted(THEME_DIR.glob("*.json")):
        try:
            theme = parse(path.read_bytes())
        except (OSError, ThemeError):
            continue
        if theme["id"] != path.stem:
            continue
        out.append(theme)
    order = {b: i for i, b in enumerate(BASES)}
    out.sort(key=lambda t: (order.get(t["id"], len(order)), t["name"].casefold()))
    return out


def builtin_ids() -> set[str]:
    return {t["id"] for t in builtin()}


def custom(settings: dict[str, Any]) -> list[dict[str, Any]]:
    """The user's own themes as stored, dropping any that no longer validate."""
    out = []
    for entry in settings.get(SETTING_KEY) or []:
        try:
            out.append(normalize(entry))
        except ThemeError:
            continue
    return out[:MAX_CUSTOM]


def listing(settings: dict[str, Any]) -> dict[str, Any]:
    """What the Themes page shows: both lists, and the format's vocabulary."""
    plain = set(BASES)
    return {
        "schema": SCHEMA,
        "tokens": [{"id": t, "label": TOKEN_LABELS[t]} for t in TOKENS],
        "bases": list(BASES),
        "radii": list(RADII),
        "max_custom": MAX_CUSTOM,
        # "plain" marks the stylesheet's own modes: applying one clears any
        # theme rather than writing its colours inline.
        "builtin": [dict(t, source="builtin", plain=t["id"] in plain)
                    for t in builtin()],
        "custom": [dict(t, source="custom", plain=False)
                   for t in custom(settings)],
    }


def save(settings: dict[str, Any], raw: Any) -> list[dict[str, Any]]:
    """The new custom list with this theme added, or replacing one by id."""
    theme = normalize(raw)
    if len(json.dumps(theme)) > MAX_BYTES:
        raise ThemeError([f"a theme is at most {MAX_BYTES // 1024} KB"])
    if theme["id"] in builtin_ids():
        raise ThemeError([f"{theme['id']!r} is the id of a built-in theme; "
                          "give yours another id"])
    rest = [t for t in custom(settings) if t["id"] != theme["id"]]
    if len(rest) >= MAX_CUSTOM:
        raise ThemeError([f"at most {MAX_CUSTOM} themes of your own; "
                          "delete one first"])
    return rest + [theme]


def delete(settings: dict[str, Any], ident: Any) -> list[dict[str, Any]]:
    """The custom list without this id; KeyError when there is no such theme."""
    current = custom(settings)
    kept = [t for t in current if t["id"] != ident]
    if len(kept) == len(current):
        raise KeyError(ident)
    return kept
