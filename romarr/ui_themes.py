"""Themes for the web UI: the shipped gallery and the ones people make.

The stylesheet in ``romarr/ui.py`` already draws every colour from a small set
of custom properties -- a mode is nothing but a block of overrides. A theme is
that same block written down as data: one hex colour per token, a base mode
that supplies the shadows and the browser's ``color-scheme``, and a corner
radius picked from three fixed sizes.

On top of the colours a theme may pick a font, a look and a background
texture, each one word from a short fixed list. The stylesheet owns what every
word means (system font stacks only, effects drawn from the theme's own
colours), so a theme still carries no CSS of its own. Those three are written
to a file only when they are not the default, which keeps a colours-only theme
importable by ROMarr releases that predate them.

That is the whole format, on purpose. A theme people pass around is text from
a stranger, so it carries no CSS, no selectors, no URLs and no script: every
colour must be ``#rrggbb``, every other field is a short plain string or one
word from a fixed list, and unknown keys are refused rather than ignored. The
worst a submitted theme can do is look ugly, and it cannot even do that by
being unreadable -- text against its backgrounds has to clear WCAG contrast.
When it does not, :func:`autofix` and the problem messages name the nearest
colour that would.

Built-in and community themes ship as JSON files in ``romarr/themes``; the ones
a user imports or builds in the editor are kept in settings so they follow the
user to another browser. Which theme is showing is a per-browser choice, like
the mode and accent already are.
"""

from __future__ import annotations

import colorsys
from datetime import date, datetime
import json
import re
from html import escape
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
# Words, never values: each one names a rule the stylesheet in ui.py already
# has, and the first of each list is the default a theme gets by leaving the
# field out. Fonts are system stacks only -- nothing is downloaded, so a theme
# looks the same offline, in the desktop apps and on a phone, falling back to
# the platform's own font where a family is missing.
FONTS = ("system", "rounded", "serif", "mono")
STYLES = ("flat", "bevel", "glass", "neon")
TEXTURES = ("none", "glow", "grid", "dots", "scanlines")
FONT_LABELS = {"system": "System", "rounded": "Rounded", "serif": "Serif",
               "mono": "Monospace"}
STYLE_LABELS = {"flat": "Flat", "bevel": "Bevelled (classic desktop)",
                "glass": "Frosted glass", "neon": "Neon glow"}
TEXTURE_LABELS = {"none": "None", "glow": "Colour glow", "grid": "Grid",
                  "dots": "Dots", "scanlines": "Scanlines"}
CHOICES = {"font": FONTS, "style": STYLES, "texture": TEXTURES}
FIELDS = ("romarr_theme", "id", "name", "author", "description", "base",
          "radius", "font", "style", "texture", "colors")
REQUIRED = ("romarr_theme", "id", "name", "base", "colors")

from romarr.ui_themes_seasonal import (
    SEASON_REGIONS,
    SEASONAL_IDS,
    build_seasonal_info,
    detect_festivals,
    detect_hemisphere,
    seasonal_rules_payload,
)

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


def _hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02x}" for c in rgb)


# Which backgrounds each text token is read on, with the ratio it needs there.
_NEEDS: dict[str, list[tuple[str, float]]] = {}
for _fg, _bg, _need in CONTRAST:
    _NEEDS.setdefault(_fg, []).append((_bg, _need))


def nearest_readable(token: str, colours: dict[str, str],
                     needs: list[tuple[str, float]] | None = None) -> str | None:
    """The colour closest to ``colours[token]`` that clears all its checks.

    Same hue and saturation, lightness walked away from the backgrounds the
    token is read on, one percent at a time -- the smallest change that makes
    the text readable, so a fixed theme still looks like the one its author
    made. None when no lightness of that hue gets there.
    """
    needs = needs if needs is not None else _NEEDS.get(token)
    if not needs or token not in colours:
        return None
    if all(contrast(colours[token], colours[b]) >= n for b, n in needs):
        return colours[token]
    r, g, b = (c / 255 for c in _rgb(colours[token]))
    hue, light, sat = colorsys.rgb_to_hls(r, g, b)
    behind = sum(luminance(colours[b]) for b, _ in needs) / len(needs)
    step = 0.01 if behind < 0.18 else -0.01
    for i in range(1, 101):
        lit = light + step * i
        if not 0.0 <= lit <= 1.0:
            break
        candidate = _hex(colorsys.hls_to_rgb(hue, lit, sat))
        if all(contrast(candidate, colours[b]) >= n for b, n in needs):
            return candidate
    return None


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
    chosen: dict[str, str] = {}
    for field, allowed in CHOICES.items():
        value = raw.get(field, allowed[0])
        if value not in allowed:
            problems.append(f"{field} must be one of " + ", ".join(allowed))
        chosen[field] = value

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
                hint = nearest_readable(fg, colours)
                problems.append(
                    f"{fg} on {bg} is {ratio:.2f}:1; it needs {need:g}:1 to "
                    "stay readable" + (f" (try {hint} for {fg})" if hint else
                                       f" (change {bg} or {fg})"))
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
    theme.update({"base": base, "radius": radius})
    for field, allowed in CHOICES.items():
        if chosen[field] != allowed[0]:
            theme[field] = chosen[field]
    theme["colors"] = colours
    return theme


def autofix(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """The theme with every unreadable text colour moved to its nearest fix.

    Returns the checked theme and the tokens that changed. Only contrast is
    repaired -- a missing field or a bad colour is the author's to supply --
    so ThemeError still comes back for anything else, or when a colour has no
    readable lightness at all (then the background is what has to change).
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("colors"), dict):
        return normalize(raw), []
    colours = {t: _colour(v) for t, v in raw["colors"].items()}
    if any(colours.get(t) is None for t in TOKENS):
        return normalize(raw), []
    changed = []
    for token in _NEEDS:
        fixed = nearest_readable(token, colours)
        if fixed and fixed != colours[token]:
            colours[token] = fixed
            changed.append(token)
    return normalize(dict(raw, colors=colours)), changed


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


def fresh_default() -> dict[str, Any] | None:
    """The shipped fallback default, absent if the local pack cannot validate."""
    try:
        theme = parse((THEME_DIR / "sauron.json").read_bytes())
    except (OSError, ThemeError):
        return None
    return theme if theme["id"] == "sauron" else None


def seasonal_packs() -> dict[str, dict[str, Any]]:
    """Every validated seasonal theme shipped in ``romarr/themes``."""
    out: dict[str, dict[str, Any]] = {}
    for ident in SEASONAL_IDS:
        try:
            theme = parse((THEME_DIR / f"{ident}.json").read_bytes())
        except (OSError, ThemeError):
            continue
        if theme["id"] == ident:
            out[ident] = theme
    return out


def seasonal_info(when: date | datetime | None = None, *,
                  tz_name: str = "", locale: str = "",
                  region: str = "auto", dst_south: bool = False) -> dict[str, Any]:
    """Which seasonal theme applies for ``when`` and location metadata."""
    return build_seasonal_info(
        when, tz_name=tz_name, locale=locale, region=region,
        dst_south=dst_south, load_packs=seasonal_packs,
        load_fallback=fresh_default,
    )


def seasonal_default(when: date | datetime | None = None, *,
                     tz_name: str = "", locale: str = "",
                     region: str = "auto", dst_south: bool = False) -> dict[str, Any] | None:
    """The validated seasonal theme pack for ``when`` and location, or Sauron."""
    info = seasonal_info(when, tz_name=tz_name, locale=locale,
                         region=region, dst_south=dst_south)
    return seasonal_packs().get(info["id"]) or fresh_default()


def _compact_pack(theme: dict[str, Any]) -> dict[str, Any]:
    """Minimal validated pack fields needed by the head boot script."""
    out: dict[str, Any] = {
        "id": theme["id"],
        "name": theme["name"],
        "base": theme["base"],
        "radius": theme.get("radius", "default"),
        "colors": dict(theme["colors"]),
    }
    for field in CHOICES:
        if field in theme:
            out[field] = theme[field]
    return out


def seasonal_bundle() -> dict[str, Any]:
    """Compact seasonal packs and location rules embedded in the head script."""
    return {
        "packs": {tid: _compact_pack(pack) for tid, pack in seasonal_packs().items()},
        "rules": seasonal_rules_payload(),
    }


def builtin() -> list[dict[str, Any]]:
    """Every theme shipped in ``romarr/themes``, the default first.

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
    order = {b: i for i, b in enumerate(("sauron", *BASES))}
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
    seasonal = set(SEASONAL_IDS)
    return {
        "schema": SCHEMA,
        "tokens": [{"id": t, "label": TOKEN_LABELS[t]} for t in TOKENS],
        "bases": list(BASES),
        "radii": list(RADII),
        "choices": {field: [{"id": v, "label": labels[v]} for v in allowed]
                    for (field, allowed), labels in zip(
                        CHOICES.items(),
                        (FONT_LABELS, STYLE_LABELS, TEXTURE_LABELS))},
        "max_custom": MAX_CUSTOM,
        "seasonal": {
            "ids": list(SEASONAL_IDS),
            "regions": list(SEASON_REGIONS),
            "current": seasonal_info(),
        },
        # "plain" marks the stylesheet's own modes: applying one clears any
        # theme rather than writing its colours inline.
        "builtin": [dict(t, source="builtin", plain=t["id"] in plain,
                         seasonal=t["id"] in seasonal)
                    for t in builtin()],
        "custom": [dict(t, source="custom", plain=False, seasonal=False)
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


# --- preview pictures ---------------------------------------------------------
# A small drawing of ROMarr in a theme's colours, as SVG, for the places that
# cannot run the real page: CI attaches one per theme to a pull request, and
# ``scripts/validate_theme.py --preview`` writes them for a submitter. Every
# value written into the SVG is a checked hex colour, a number, or escaped
# text, because the theme it draws may come from anyone.

_SVG_FONTS = {
    "system": "-apple-system,'Segoe UI',Roboto,Arial,sans-serif",
    "rounded": "ui-rounded,'SF Pro Rounded','Nunito','Segoe UI',Roboto,sans-serif",
    "serif": "ui-serif,'Iowan Old Style','Palatino Linotype',Georgia,serif",
    "mono": "ui-monospace,'Cascadia Mono',Menlo,Consolas,'DejaVu Sans Mono',monospace",
}


def ink(accent: str) -> str:
    """Near-black or white, whichever reads better on the accent (as ui.py)."""
    return ("#141414" if contrast(accent, "#141414") >= contrast(accent, "#ffffff")
            else "#ffffff")


def accent_text(accent: str, bg: str) -> str:
    """The accent walked until it reads as text on ``bg`` (as ui.py)."""
    return nearest_readable("_accent", {"_accent": accent, "_bg": bg},
                            [("_bg", 4.5)]) or accent


def _mix(a: str, b: str, amount: float) -> str:
    """``amount`` of colour ``a`` over ``b``."""
    x, y = _rgb(a), _rgb(b)
    return _hex(tuple((amount * p + (1 - amount) * q) / 255 for p, q in zip(x, y)))


def preview_svg(theme: dict[str, Any], width: int = 480) -> str:
    """An SVG picture of the ROMarr shell painted in ``theme``.

    ``theme`` must already have passed :func:`normalize`.
    """
    c = theme["colors"]
    font = _SVG_FONTS[theme.get("font", "system")]
    style = theme.get("style", "flat")
    texture = theme.get("texture", "none")
    r = int(RADII[theme.get("radius", "default")][0].rstrip("px"))
    acc_text = accent_text(c["accent"], c["bg"])
    acc_ink = ink(c["accent"])
    h = round(width * 0.625)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{h}" '
           f'viewBox="0 0 480 300" role="img" aria-label="{escape(theme["name"])}" '
           f'font-family="{escape(font)}">',
           "<defs>",
           f'<radialGradient id="g1" cx="0.15" cy="0" r="0.8"><stop offset="0" '
           f'stop-color="{c["accent"]}" stop-opacity="0.28"/><stop offset="1" '
           f'stop-color="{c["accent"]}" stop-opacity="0"/></radialGradient>',
           f'<radialGradient id="g2" cx="1" cy="1" r="0.7"><stop offset="0" '
           f'stop-color="{c["info"]}" stop-opacity="0.22"/><stop offset="1" '
           f'stop-color="{c["info"]}" stop-opacity="0"/></radialGradient>',
           f'<pattern id="grid" width="16" height="16" patternUnits="userSpaceOnUse">'
           f'<path d="M16 0H0V16" fill="none" stroke="{c["accent"]}" '
           f'stroke-opacity="0.16"/></pattern>',
           f'<pattern id="dots" width="12" height="12" patternUnits="userSpaceOnUse">'
           f'<circle cx="6" cy="6" r="1" fill="{c["dim"]}" fill-opacity="0.45"/></pattern>',
           '<pattern id="scan" width="4" height="3" patternUnits="userSpaceOnUse">'
           '<rect width="4" height="1" fill="#000" fill-opacity="0.22"/></pattern>',
           '<filter id="glow" x="-30%" y="-60%" width="160%" height="220%">'
           '<feGaussianBlur stdDeviation="3"/><feMerge><feMergeNode/>'
           '<feMergeNode in="SourceGraphic"/></feMerge></filter>',
           "</defs>",
           f'<rect width="480" height="300" fill="{c["bg"]}"/>']
    if texture == "glow":
        out += ['<rect width="480" height="300" fill="url(#g1)"/>',
                '<rect width="480" height="300" fill="url(#g2)"/>']
    elif texture in ("grid", "dots"):
        out.append(f'<rect width="480" height="300" fill="url(#{texture})"/>')
    elif texture == "scanlines":
        out.append('<rect width="480" height="300" fill="url(#scan)"/>')

    glass = style == "glass"
    see = ' fill-opacity="0.8"' if glass else ""

    def panel(x: int, y: int, w: int, hh: int, fill: str, rad: int,
              sunken: bool = False) -> None:
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{hh}" rx="{rad}" '
                   f'fill="{fill}"{see} stroke="{c["line"]}"/>')
        if style == "bevel":
            hi, lo = _mix("#ffffff", fill, 0.45), _mix("#000000", fill, 0.5)
            a, b = (lo, hi) if sunken else (hi, lo)
            out.append(f'<path d="M{x + 1} {y + hh - 1}V{y + 1}H{x + w - 1}" fill="none" '
                       f'stroke="{a}" stroke-width="1.5"/>')
            out.append(f'<path d="M{x + 1} {y + hh - 1}H{x + w - 1}V{y + 1}" fill="none" '
                       f'stroke="{b}" stroke-width="1.5"/>')
        elif style == "neon":
            out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{hh}" rx="{rad}" '
                       f'fill="none" stroke="{c["accent"]}" stroke-opacity="0.45" '
                       f'filter="url(#glow)"/>')

    # The sidebar, with the brand and a few nav rows, one of them current.
    out.append(f'<rect width="128" height="300" fill="{c["rail"]}"{see}/>')
    out.append(f'<path d="M128 0V300" stroke="{c["line"]}"/>')
    out.append(f'<text x="16" y="30" font-size="17" font-weight="700" '
               f'fill="{c["fg"]}">ROM<tspan fill="{acc_text}">arr</tspan></text>')
    out.append(f'<text x="16" y="58" font-size="8" font-weight="600" '
               f'letter-spacing="1" fill="{c["dim"]}">LIBRARY</text>')
    for i, label in enumerate(("Games", "Wanted", "Queue", "Themes")):
        y = 68 + i * 24
        if i == 0:
            out.append(f'<rect x="8" y="{y}" width="112" height="20" rx="{r}" '
                       f'fill="{c["accent"]}" fill-opacity="0.16"/>')
        elif i == 1:
            out.append(f'<rect x="8" y="{y}" width="112" height="20" rx="{r}" '
                       f'fill="{c["rail-2"]}"/>')
        colour = acc_text if i == 0 else c["fg-2"]
        out.append(f'<text x="18" y="{y + 14}" font-size="11" fill="{colour}" '
                   f'font-weight="{600 if i == 0 else 400}">{label}</text>')

    # The page: a heading, a card of text and controls, and cover art tiles.
    out.append(f'<text x="146" y="32" font-size="15" font-weight="700" '
               f'fill="{c["fg"]}">Library</text>')
    panel(146, 44, 316, 104, c["surface"], r + 2)
    out.append(f'<text x="160" y="66" font-size="12" font-weight="650" '
               f'fill="{c["fg"]}">{escape(theme["name"][:34])}</text>')
    out.append(f'<text x="160" y="84" font-size="10" fill="{c["fg-2"]}">'
               "Secondary text reads like this.</text>")
    out.append(f'<text x="160" y="99" font-size="9.5" fill="{c["dim"]}">'
               "Muted details and hints</text>")
    bx = 160
    out.append(f'<rect x="{bx}" y="112" width="64" height="22" rx="{r}" '
               f'fill="{c["accent"]}"' + (' filter="url(#glow)"' if style == "neon" else "")
               + "/>")
    if style == "bevel":
        hi, lo = _mix("#ffffff", c["accent"], 0.5), _mix("#000000", c["accent"], 0.5)
        out.append(f'<path d="M{bx + 1} 133V113H{bx + 63}" fill="none" stroke="{hi}"/>')
        out.append(f'<path d="M{bx + 1} 133H{bx + 63}V113" fill="none" stroke="{lo}"/>')
    out.append(f'<text x="{bx + 32}" y="127" font-size="10.5" font-weight="600" '
               f'text-anchor="middle" fill="{acc_ink}">Search</text>')
    for i, (token, label) in enumerate((("ok", "Verified"), ("warn", "Waiting"),
                                        ("bad", "Failed"), ("info", "New"))):
        x = 236 + i * 56
        out.append(f'<rect x="{x}" y="114" width="50" height="18" rx="9" '
                   f'fill="{c[token]}" fill-opacity="0.16"/>')
        out.append(f'<text x="{x + 25}" y="126.5" font-size="9" font-weight="600" '
                   f'text-anchor="middle" fill="{c[token]}">{label}</text>')
    for i in range(5):
        x = 146 + i * 64
        panel(x, 162, 56, 120, c["surface-2"], r)
        out.append(f'<rect x="{x + 5}" y="167" width="46" height="62" rx="{max(r - 2, 2)}" '
                   f'fill="{c["art"]}"/>')
        out.append(f'<rect x="{x + 15}" y="186" width="26" height="22" rx="3" '
                   f'fill="{c["accent" if i % 2 else "info"]}" fill-opacity="0.55"/>')
        out.append(f'<rect x="{x + 6}" y="238" width="40" height="6" rx="3" '
                   f'fill="{c["fg"]}" fill-opacity="0.85"/>')
        out.append(f'<rect x="{x + 6}" y="250" width="28" height="5" rx="2.5" '
                   f'fill="{c["dim"]}"/>')
        out.append(f'<circle cx="{x + 46}" cy="266" r="4" '
                   f'fill="{c["ok" if i != 3 else "warn"]}"/>')
    out.append("</svg>")
    return "\n".join(out) + "\n"
