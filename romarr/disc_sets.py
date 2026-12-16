"""Group the disc files of one game into one library listing.

A two-disc game arrives from a library scan as two rows, `Game (Disc 1)` and
`Game (Disc 2)`. The library grid shows it once, under its first disc, and the
game page lists every disc. This is display only: each disc keeps its own
row, id and file, so tags, notes, versions and imports are unchanged.

Discs belong to one set only when they are files on disk that share a
library, platform, folder, format and exact title, and every disc number
appears once. Rows a library server publishes without a local path (RomM,
JellyEmu) never group: their folder is unknown. Anything less certain stays a
separate listing rather than hide a file behind the wrong game.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import PurePath

from .format_scan import disc_info


def _title_key(value: str) -> str:
    """`value` casefolded with its spacing collapsed; punctuation still counts.

    `A + B` and `A B` are different games, so only case and spacing are
    ignored when comparing set titles.
    """
    return " ".join(value.casefold().split())


def _set_key(game) -> tuple | None:
    """What a disc must share with its siblings, or None when it cannot be in a set.

    None for a game with no disc tag, and for a row with no local path: without
    one its folder is unknown, so two discs could be from different folders.
    """
    title, number, _ = disc_info(str(game.name or ""))
    path = str(getattr(game, "local_path", "") or "")
    if number is None or not path:
        return None
    folder = str(PurePath(path).parent)
    return (str(game.platform or "").casefold(), getattr(game, "library_id", ""),
            getattr(game, "source", ""), folder,
            str(getattr(game, "extension", "") or "").casefold(), _title_key(title))


def disc_number(game) -> int | None:
    """The disc number in a game's name, or None when it has none."""
    return disc_info(str(game.name or ""))[1]


def set_title(game) -> str:
    """A disc's name without its disc tag: `Game (Disc 2)` -> `Game`."""
    return disc_info(str(game.name or ""))[0]


def group_discs(games: Iterable) -> list[tuple[object, list]]:
    """Pair each listing with its discs, in the order the games came.

    Returns `(lead, discs)` per listing. A multi-disc set's lead is its
    lowest-numbered disc and it sits where the set's first disc came; every
    other game is its own lead with `discs == [game]`.
    """
    games = list(games)
    sets: dict[tuple, list] = {}
    for game in games:
        key = _set_key(game)
        if key is not None:
            sets.setdefault(key, []).append(game)
    member: dict[int, list] = {}
    for discs in sets.values():
        numbers = [disc_number(g) for g in discs]
        if len(discs) > 1 and len(set(numbers)) == len(numbers):
            ordered = sorted(discs, key=disc_number)
            for game in discs:
                member[id(game)] = ordered
    out: list[tuple[object, list]] = []
    placed: set[int] = set()
    for game in games:
        discs = member.get(id(game))
        if discs is None:
            out.append((game, [game]))
        elif id(discs) not in placed:
            placed.add(id(discs))
            out.append((discs[0], discs))
    return out


def disc_rows(discs: list, current: Callable[[object], bool] = lambda _: False) -> list[dict]:
    """The disc list the API returns for one set, `current` marking the open disc."""
    return [{"disc": disc_number(g), "id": str(g.id), "name": g.name,
             "file_name": getattr(g, "file_name", ""), "size_bytes": getattr(g, "size_bytes", None),
             "current": current(g)} for g in discs]
