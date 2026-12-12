"""Artwork compositor: cover art laid out at the sizes frontends ask for (#584).

Steam's library, Playnite and ES-DE each want a game's art at a different
shape: a tall grid card, a wide capsule, a hero banner and a square icon.
Most game managers leave the operator to make those by hand.  This module
builds each one as a self-contained SVG from the cover ROMarr already has,
so it works the same on Linux, Windows, macOS and Android (Termux), with no
image library to install.

The cover is embedded as a data URI.  Its bytes come from the metadata
provider's cover URL that ROMarr stored when it identified the game, never
from a URL the browser sends, and `scrape_media.fetch_image` already caps
the size and allows only http(s).  The bytes must sniff as an image before
they are embedded, so a provider that answers with HTML gets a plain card.
"""
from __future__ import annotations

import base64
from html import escape

from . import scrape_media

# name: (width, height, what it is for)
LAYOUTS: dict[str, tuple[int, int, str]] = {
    "grid": (600, 900, "Tall library card (Steam grid, Playnite cover)"),
    "wide": (920, 430, "Wide capsule (Steam horizontal grid)"),
    "hero": (1920, 620, "Banner across the top of a game page"),
    "square": (512, 512, "Square icon"),
}

MIME = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif",
        ".webp": "image/webp"}


def layouts() -> list[dict]:
    """The layouts on offer, for the UI to list."""
    return [{"layout": name, "width": w, "height": h, "label": label}
            for name, (w, h, label) in LAYOUTS.items()]


def data_uri(image: bytes) -> str:
    """A data URI for these image bytes, or "" when they aren't an image."""
    ext = scrape_media.sniff_image(image[:16])
    if not ext:
        return ""
    return f"data:{MIME[ext]};base64," + base64.b64encode(image).decode("ascii")


def cover_bytes(url: str, fetch=None) -> bytes:
    """The cover's bytes, or b"" when there is no cover or it can't be read."""
    if not url:
        return b""
    try:
        return (fetch or scrape_media.fetch_image)(url)
    except Exception:  # noqa: BLE001 - a missing cover still gets a card
        return b""


def _title_lines(title: str, per_line: int, most: int = 3) -> list[str]:
    words, lines, line = title.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if len(trial) > per_line and line:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    if len(lines) > most:
        lines = lines[:most]
        lines[-1] = lines[-1][:max(1, per_line - 1)].rstrip() + "…"
    return lines


def compose(title: str, platform: str, layout: str, image: bytes = b"",
            accent: str = "#7c5cff") -> str:
    """One layout as an SVG document.

    With a cover the art fills the frame (cropped to fit, like Steam does)
    and the title sits on a shaded strip; without one the card shows the
    title on the accent colour so the shelf never has a blank tile.
    """
    if layout not in LAYOUTS:
        raise ValueError(f"layout must be one of {', '.join(LAYOUTS)}")
    width, height, _ = LAYOUTS[layout]
    if not accent.startswith("#") or len(accent) not in (4, 7) or not all(
            c in "0123456789abcdefABCDEF" for c in accent[1:]):
        accent = "#7c5cff"
    uri = data_uri(image) if image else ""
    size = max(18, min(width, height) // (9 if layout == "hero" else 11))
    per_line = max(8, int(width / (size * 0.58)))
    lines = _title_lines(title or "Untitled", per_line)
    strip = size * (len(lines) + 1) + size // 2
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">',
        "<defs><linearGradient id=\"shade\" x1=\"0\" y1=\"0\" x2=\"0\" y2=\"1\">"
        "<stop offset=\"0\" stop-color=\"#000\" stop-opacity=\"0\"/>"
        "<stop offset=\"1\" stop-color=\"#000\" stop-opacity=\"0.85\"/>"
        "</linearGradient></defs>",
        f'<rect width="{width}" height="{height}" fill="{accent}"/>',
    ]
    if uri:
        parts.append(f'<image href="{uri}" x="0" y="0" width="{width}" height="{height}" '
                     'preserveAspectRatio="xMidYMid slice"/>')
    parts.append(f'<rect x="0" y="{height - strip}" width="{width}" height="{strip}" '
                 'fill="url(#shade)"/>')
    y = height - strip + size + size // 2
    for line in lines:
        parts.append(f'<text x="{size // 2 + 8}" y="{y}" font-family="system-ui, sans-serif" '
                     f'font-size="{size}" font-weight="700" fill="#fff">{escape(line)}</text>')
        y += size
    if platform:
        small = max(12, size // 2)
        parts.append(f'<text x="{width - small}" y="{small + 8}" text-anchor="end" '
                     f'font-family="system-ui, sans-serif" font-size="{small}" '
                     f'fill="#fff" opacity="0.9">{escape(platform)}</text>')
    parts.append("</svg>")
    return "".join(parts)
