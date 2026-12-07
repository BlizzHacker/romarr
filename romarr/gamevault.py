"""GameVault as a library: file PC games where GameVault's watcher finds them.

GameVault (gamevau.lt) indexes the files in its ``/files`` volume itself: it
watches that volume and updates its index when files are added, changed or
removed, so the integration is a folder, as with Gameyfin. What GameVault
adds is a naming convention it reads metadata from::

    Title (Version) (EarlyAccess) (GameType) (NoCache) (ReleaseYear).zip

Only the title is required, the parentheses are part of the convention and
GameVault strips round brackets inside the title. So a file ROMarr imports
into a GameVault library is renamed to ``Title (vX) (YYYY).ext``: round
brackets in the title become square ones (``Game [GOTY]``), characters
GameVault's docs say to avoid are dropped, and the version and year are
added only when ROMarr knows them.

GameVault indexes one file per game version (an archive, an ``.iso`` or a
single ``.exe``/``.sh``/``.appimage``); it has no ROM or emulator game type
yet. A multi-file install set filed as a folder is left as it is, because
GameVault would see each file in it as a separate game.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

#: Platforms GameVault can index today: Windows and Linux PC games.
PC_PLATFORMS = frozenset({"win", "pc", "windows", "linux", "dos"})

_FORBIDDEN = re.compile(r'[/<>:"\\|?*\x00-\x1f]')
_VERSION = re.compile(r"(?<![A-Za-z0-9])v?(\d+(?:\.\d+){1,3})(?![A-Za-z0-9]|\.\d)", re.I)
_EARLY_ACCESS = re.compile(r"(?<![A-Za-z0-9])early[\s._-]*access(?![A-Za-z0-9])", re.I)
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
             *(f"lpt{i}" for i in range(1, 10))}


def is_early_access(name: str) -> bool:
    """Whether a release or title declares itself an Early Access build."""
    return bool(_EARLY_ACCESS.search(str(name or "")))


def clean_title(title: str) -> str:
    text = str(title or "").replace("(", "[").replace(")", "]")
    text = _FORBIDDEN.sub(" ", text)
    text = " ".join(text.split()).rstrip(" .")
    if text.casefold() in _RESERVED:
        text = f"{text}_"
    return text


def filename(title: str, extension: str, *, version: str = "", year: str | int = "",
             early_access: bool = False) -> str:
    """GameVault's file name for one game version, or "" without a title."""
    base = clean_title(title)
    if not base:
        return ""
    found = _VERSION.fullmatch(str(version or "").strip())
    if found:
        base += f" (v{found.group(1)})"
    if early_access:
        base += " (EarlyAccess)"
    year_text = str(year or "").strip()
    if re.fullmatch(r"(19|20)\d\d", year_text):
        base += f" ({year_text})"
    ext = str(extension or "")
    return base + (ext if ext.startswith(".") or not ext else f".{ext}")


def version_in(name: str) -> str:
    """The one version a release or file name declares, or ""."""
    found = {m.group(1) for m in _VERSION.finditer(str(name or ""))}
    return found.pop() if len(found) == 1 else ""


def rename_outcomes(outcomes, platform_slug: str, title: str, *,
                    release: str = "", year: str | int = ""):
    """Rename each imported single file to GameVault's convention.

    Returns the outcomes with destinations updated. A folder, a non-PC
    platform, a failed outcome and a name that is already taken are left as
    they are; a rename that fails keeps the original name.
    """
    if str(platform_slug or "").casefold() not in PC_PLATFORMS:
        return list(outcomes)
    version = version_in(release)
    early_access = is_early_access(release) or is_early_access(title)
    out = []
    for outcome in outcomes:
        dest = getattr(outcome, "destination", None)
        if not outcome.ok or dest is None or not Path(dest).is_file() or Path(dest).is_symlink():
            out.append(outcome)
            continue
        dest = Path(dest)
        # GameVault reads only the last extension (".gz", not ".tar.gz").
        name = filename(title or dest.stem, dest.suffix, version=version, year=year,
                        early_access=early_access)
        target = dest.with_name(name) if name else dest
        if target == dest or target.exists():
            out.append(outcome)
            continue
        try:
            dest.rename(target)
        except OSError:
            out.append(outcome)
            continue
        out.append(replace(outcome, destination=target))
    return out
