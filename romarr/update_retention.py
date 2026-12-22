"""Keep only the newest N updates of a game.

Every update ROMarr imports for a PlayStation, Switch, 3DS or Wii U game lands
beside the ones before it in the game's ``update/`` folder. Most people only
ever run the newest, and a few versions of a large game can outweigh the game
itself. With ``keep_update_versions`` set to N (0, the default, keeps them
all), an import that files an update removes the older ones beyond N.

Only what can be proved is removed:

- the file is an update by its header, its title ID, its RomM folder or its
  name (``game_packages.imported_role``);
- its version can be read from its name or from inside a
  Switch or PS4 package whose name leaves something out; a file with no readable version is
  never removed, and neither is one that ties with a kept version;
- the newer ones count the same way: "1.0.3" and "[v131072]" say nothing
  about each other;
- it belongs to the same game as the newer ones: updates are grouped by
  their title ID family, and a file that states none counts only inside an
  ``update/`` folder, so two games sharing a folder never prune each other;
- it is a regular file, not a link, and not one this import just wrote.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from .game_packages import PART_FOLDERS, UPDATE, identify, imported_role
from .package_facts import of_file
from .update_versions import TITLE

SETTING_KEY = "keep_update_versions"
MAX_KEEP = 99

# Switch: "[v131072]" is the update's version as an integer (65536 per step).
_SWITCH_VERSION = re.compile(r"(?<![A-Za-z0-9])v(\d{5,})(?![A-Za-z0-9.])", re.I)
# PS4/PS5 content IDs: "-A0105-V0100" is application version 01.05.
_PS_APP_VERSION = re.compile(r"(?<![A-Za-z0-9])A(\d{2})(\d{2})(?=[-_ ]V\d{4})", re.I)
# Everything else: "v1.05", "Update 1.0.5", "1.05".
_DOTTED = re.compile(r"(?<![A-Za-z0-9.])v?(\d{1,4}(?:\.\d{1,5}){1,3})(?![A-Za-z0-9.])", re.I)


def parse_keep(value) -> int:
    try:
        keep = int(value or 0)
    except (TypeError, ValueError):
        raise ValueError("keep_update_versions must be a whole number") from None
    if not 0 <= keep <= MAX_KEEP:
        raise ValueError(f"keep_update_versions must be between 0 and {MAX_KEEP}")
    return keep


def version_key(name: str) -> tuple[int, ...] | None:
    """The version an update's file name declares, comparable, or None."""
    stem = str(name or "")
    found = _SWITCH_VERSION.search(stem)
    if found:
        return (int(found.group(1)),)
    found = _PS_APP_VERSION.search(stem)
    if found:
        return (int(found.group(1)), int(found.group(2)))
    versions = {tuple(int(p) for p in m.group(1).split(".")) for m in _DOTTED.finditer(stem)}
    # Two different dotted numbers ("1.05 for 2.0 base") say nothing certain.
    return versions.pop() if len(versions) == 1 else None


def superseded(folder: Path, keep: int, platform_slug: str,
               protect: Iterable[Path] = ()) -> list[Path]:
    """The update files in `folder` that are older than the newest `keep`."""
    if keep <= 0:
        return []
    folder = Path(folder)
    protected = {Path(p).resolve() for p in protect}
    groups: dict[tuple[str, bool], list[tuple[tuple[int, ...], Path]]] = {}
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    for path in entries:
        if path.name.startswith(".") or path.is_symlink() or not path.is_file():
            continue
        if imported_role(path, "", platform_slug) != UPDATE:
            continue
        version = version_key(path.stem)
        family = identify(path.name, platform_slug)[0]
        counted = _SWITCH_VERSION.search(path.stem) is not None
        if not family or version is None or (platform_slug.startswith("switch") and not counted):
            inside = of_file(path, platform_slug)
            if inside.role not in ("", UPDATE):
                continue        # DLC or a game somebody put in this folder
            if family and inside.family and family != inside.family:
                continue        # the name is about another title
            family = family or inside.family
            if inside.version is not None:
                version = tuple(map(int, inside.version.parts))
                counted = inside.version.scheme == TITLE
        if not family and folder.name.lower() != PART_FOLDERS[UPDATE]:
            continue            # in a shared folder it may be any game's
        if version is not None:
            groups.setdefault((family, counted), []).append((version, path))
    out: list[Path] = []
    for rows in groups.values():
        kept_versions = sorted({v for v, _ in rows}, reverse=True)[:keep]
        if not kept_versions:
            continue
        floor = kept_versions[-1]
        for version, path in rows:
            if version < floor and path.resolve() not in protected:
                out.append(path)
    return sorted(out)


def prune(folders: Iterable[Path], keep: int, platform_slug: str,
          protect: Iterable[Path] = ()) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Remove superseded updates. Returns (removed, [(path, error)])."""
    protect = list(protect)
    removed: list[Path] = []
    failed: list[tuple[Path, str]] = []
    for folder in dict.fromkeys(Path(f) for f in folders):
        for path in superseded(folder, keep, platform_slug, protect):
            try:
                path.unlink()
            except OSError as exc:
                failed.append((path, str(exc)))
            else:
                removed.append(path)
    return removed, failed
