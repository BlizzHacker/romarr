"""A shareable card of what's in a ROMarr library, and the friend leaderboard.

The card is an SVG the Stats page offers as a download, in the spirit of the
year-in-review cards Steam and Backloggd make: games on disk, completed,
playing, hours logged and the platforms imported most. SVG needs no imaging
library, scales cleanly and opens anywhere. Every value is escaped, so a game
or platform name can never inject markup into a file someone shares.

The same numbers, cut down to a few counts, are what a linked friend can see
on their leaderboard, and only when this install has turned on "Share my stats
with friends". Nothing here is ever public: the card is a file the user
chooses to post, and the summary is only served to confirmed friends.
"""

from __future__ import annotations

from html import escape

WIDTH = 800
HEIGHT = 418


def _num(value) -> str:
    try:
        return f"{int(value or 0):,}"
    except (TypeError, ValueError):
        return "0"


def summary(stats: dict, journal: dict | None = None, *, name: str = "ROMarr") -> dict:
    """The few counts a card and a leaderboard row show."""
    statuses = stats.get("statuses") or {}
    journal = journal or {}
    platforms = stats.get("imported_by_platform") or {}
    return {
        "name": str(name or "ROMarr")[:60],
        "games": int(stats.get("library_on_disk") or stats.get("library_games") or 0),
        "completed": int(statuses.get("completed") or 0),
        "playing": int(statuses.get("playing") or 0),
        "hours": round(int(journal.get("seconds", int(journal.get("minutes") or 0) * 60) or 0) / 3600, 1),
        "imported": int((stats.get("events") or {}).get("imported") or 0),
        "platforms": len(platforms),
        "top_platforms": [str(k)[:40] for k, _ in sorted(
            platforms.items(), key=lambda kv: (-int(kv[1] or 0), str(kv[0])))[:5]],
    }


def render_svg(card: dict, *, theme: str = "dark") -> str:
    """The card as a standalone SVG document."""
    dark = theme != "light"
    bg, fg, dim, accent, panel = (("#14161c", "#f2f4f8", "#9aa3b2", "#e8a33d", "#1f232c")
                                  if dark else
                                  ("#f6f7fb", "#141821", "#5a6372", "#c46f00", "#ffffff"))
    tiles = [
        ("Games", _num(card.get("games"))),
        ("Completed", _num(card.get("completed"))),
        ("Playing", _num(card.get("playing"))),
        ("Hours logged", f"{float(card.get('hours') or 0):,.1f}"),
    ]
    tile_svg = []
    for i, (label, value) in enumerate(tiles):
        x = 40 + i * 185
        tile_svg.append(
            f'<rect x="{x}" y="150" width="170" height="110" rx="14" fill="{panel}"/>'
            f'<text x="{x + 18}" y="205" font-size="38" font-weight="700" fill="{fg}">{escape(value)}</text>'
            f'<text x="{x + 18}" y="238" font-size="16" fill="{dim}">{escape(label)}</text>')
    platforms = ", ".join(card.get("top_platforms") or []) or "No imports yet"
    name = escape(str(card.get("name") or "ROMarr"))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif" '
        f'role="img" aria-label="{name} library stats">'
        f'<rect width="{WIDTH}" height="{HEIGHT}" rx="24" fill="{bg}"/>'
        f'<rect x="40" y="44" width="10" height="56" rx="5" fill="{accent}"/>'
        f'<text x="66" y="80" font-size="34" font-weight="700" fill="{fg}">{name}</text>'
        f'<text x="66" y="110" font-size="17" fill="{dim}">My game library, by the numbers</text>'
        + "".join(tile_svg) +
        f'<text x="40" y="312" font-size="16" fill="{dim}">Most imported</text>'
        f'<text x="40" y="340" font-size="20" fill="{fg}">{escape(platforms[:90])}</text>'
        f'<text x="40" y="388" font-size="14" fill="{dim}">{_num(card.get("platforms"))} platforms · '
        f'{_num(card.get("imported"))} imports · made with ROMarr</text>'
        '</svg>')


def leaderboard(rows: list[dict], *, sort: str = "completed") -> list[dict]:
    """Rank friend rows; private or unreachable ones sort last, never guessed."""
    key = sort if sort in ("completed", "hours", "games", "playing", "platforms") else "completed"

    def order(row):
        shared = row.get("shared") is True
        return (0 if shared else 1, -(float(row.get(key) or 0)) if shared else 0,
                str(row.get("name") or "").casefold())

    ranked = sorted(rows, key=order)
    place = 0
    for row in ranked:
        if row.get("shared") is True:
            place += 1
            row["rank"] = place
        else:
            row["rank"] = None
    return ranked
