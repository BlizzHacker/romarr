"""Optional watch-folder auto-importer for completed/orphaned ROM downloads.

Scans a user-configured downloads directory (for example, when downloads finish
after a client stall timeout or are removed from qBittorrent/NZBGet), detects
each file's target platform from unambiguous ROM extensions or explicit tags,
and copies or moves it into the matching library/RomM platform folder.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from pathlib import Path

log = logging.getLogger(__name__)

_PARTIAL_EXTS = frozenset({
    ".!qb", ".part", ".crdownload", ".tmp", ".aria2", ".downloading", ".incomplete",
})
_IGNORE_EXTS = frozenset({
    ".txt", ".nfo", ".rtf", ".md", ".pdf", ".png", ".jpg", ".jpeg", ".webp",
    ".gif", ".xml", ".json", ".srt", ".url", ".lnk", ".bat", ".exe", ".dll",
    ".msi", ".torrent", ".nzb", ".sfv", ".md5", ".sha1", ".sha256",
})

# Unambiguous ROM extensions -> canonical ROMarr/RomM platform slug.
_EXT_TO_PLATFORM: dict[str, str] = {
    ".nsp": "switch",
    ".nsz": "switch",
    ".xci": "switch",
    ".xcz": "switch",
    ".nds": "nds",
    ".dsi": "nds",
    ".3ds": "3ds",
    ".cia": "3ds",
    ".cci": "3ds",
    ".gba": "gba",
    ".gbc": "gbc",
    ".gb": "gb",
    ".nes": "nes",
    ".fds": "fds",
    ".sfc": "snes",
    ".smc": "snes",
    ".n64": "n64",
    ".z64": "n64",
    ".v64": "n64",
    ".rvz": "wii",
    ".wbfs": "wii",
    ".wia": "wii",
    ".wua": "wiiu",
    ".wux": "wiiu",
    ".cso": "psp",
    ".xex": "xbox360",
    ".gdi": "dc",
    ".cdi": "dc",
    ".md": "genesis",
    ".gen": "genesis",
    ".smd": "genesis",
    ".sms": "sms",
    ".gg": "gamegear",
    ".32x": "sega32",
    ".pce": "turbografx16",
    ".a26": "atari2600",
    ".a52": "atari5200",
    ".a78": "atari7800",
    ".lnx": "lynx",
    ".j64": "jaguar",
    ".jag": "jaguar",
    ".ws": "wonderswan",
    ".wsc": "wonderswan-color",
    ".ngp": "neo-geo-pocket",
    ".ngc": "neo-geo-pocket-color",
    ".vb": "virtualboy",
    ".d64": "c64",
    ".t64": "c64",
    ".adf": "amiga",
}

# Explicit platform markers in file or parent folder names (used for generic .iso/.chd/.zip/.7z).
_TAG_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:\b|\[|\()(?:switch|nsp|xci|nsz)(?:\b|\]|\))", re.IGNORECASE), "switch"),
    (re.compile(r"(?:\b|\[|\()(?:ps3|playstation\s*3)(?:\b|\]|\))", re.IGNORECASE), "ps3"),
    (re.compile(r"(?:\b|\[|\()(?:ps2|playstation\s*2)(?:\b|\]|\))", re.IGNORECASE), "ps2"),
    (re.compile(r"(?:\b|\[|\()(?:psx|ps1|psone|playstation\s*1?)(?:\b|\]|\))", re.IGNORECASE), "psx"),
    (re.compile(r"(?:\b|\[|\()(?:psp|ul[ju]s-?\d+|ul[ju]m-?\d+|np[ehuj]h-?\d+)(?:\b|\]|\))", re.IGNORECASE), "psp"),
    (re.compile(r"(?:\b|\[|\()(?:wii\s*u|wiiu)(?:\b|\]|\))", re.IGNORECASE), "wiiu"),
    (re.compile(r"(?:\b|\[|\()(?:wii)(?:\b|\]|\))", re.IGNORECASE), "wii"),
    (re.compile(r"(?:\b|\[|\()(?:gamecube|ngc|gcn)(?:\b|\]|\))", re.IGNORECASE), "ngc"),
    (re.compile(r"(?:\b|\[|\()(?:dreamcast|dc)(?:\b|\]|\))", re.IGNORECASE), "dc"),
    (re.compile(r"(?:\b|\[|\()(?:saturn)(?:\b|\]|\))", re.IGNORECASE), "saturn"),
    (re.compile(r"(?:\b|\[|\()(?:sega\s*cd|segacd|mega\s*cd)(?:\b|\]|\))", re.IGNORECASE), "segacd"),
    (re.compile(r"(?:\b|\[|\()(?:xbox\s*360|x360)(?:\b|\]|\))", re.IGNORECASE), "xbox360"),
    (re.compile(r"(?:\b|\[|\()(?:3ds)(?:\b|\]|\))", re.IGNORECASE), "3ds"),
    (re.compile(r"(?:\b|\[|\()(?:nds|nintendo\s*ds)(?:\b|\]|\))", re.IGNORECASE), "nds"),
    (re.compile(r"(?:\b|\[|\()(?:n64)(?:\b|\]|\))", re.IGNORECASE), "n64"),
    (re.compile(r"(?:\b|\[|\()(?:gba)(?:\b|\]|\))", re.IGNORECASE), "gba"),
    (re.compile(r"(?:\b|\[|\()(?:snes|sfc)(?:\b|\]|\))", re.IGNORECASE), "snes"),
    (re.compile(r"(?:\b|\[|\()(?:nes)(?:\b|\]|\))", re.IGNORECASE), "nes"),
)

_GENERIC_ROM_EXTS = frozenset({".iso", ".chd", ".bin", ".cue", ".zip", ".7z", ".rar"})


def detect_platform(path: Path, parent_hint: str = "") -> str | None:
    """Detect the target platform slug from extension or explicit filename/folder tags."""
    ext = path.suffix.lower()
    if ext in _PARTIAL_EXTS or ext in _IGNORE_EXTS:
        return None
    if ext in _EXT_TO_PLATFORM:
        return _EXT_TO_PLATFORM[ext]
    if ext not in _GENERIC_ROM_EXTS:
        return None
    haystack = f"{parent_hint} {path.name}"
    for pattern, slug in _TAG_PATTERNS:
        if pattern.search(haystack):
            return slug
    return None


def _is_recent(path: Path, min_age_seconds: float, now: float) -> bool:
    if min_age_seconds <= 0:
        return False
    try:
        return (now - path.stat().st_mtime) < min_age_seconds
    except OSError:
        return True


def _folder_has_partial(folder: Path) -> bool:
    try:
        for child in folder.rglob("*"):
            if child.is_file() and child.suffix.lower() in _PARTIAL_EXTS:
                return True
    except OSError:
        return True
    return False


def _safe_copy_or_move(src: Path, dst: Path, *, move: bool) -> bool:
    """Copy or move src -> dst safely; never overwrite a same-or-larger existing file."""
    if src.is_symlink():
        return False
    src_size = src.stat().st_size
    if src_size <= 0:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        if dst.stat().st_size >= src_size:
            return False
    tmp = dst.with_name(f".{dst.name}.romarr-tmp")
    try:
        if move and os.stat(src).st_dev == os.stat(dst.parent).st_dev:
            os.replace(src, dst)
            return True
        shutil.copy2(src, tmp)
        if tmp.stat().st_size != src_size:
            tmp.unlink(missing_ok=True)
            return False
        os.replace(tmp, dst)
        if move:
            src.unlink(missing_ok=True)
        return True
    except OSError as exc:
        log.warning("Watch import failed for %s -> %s: %s", src, dst, exc)
        tmp.unlink(missing_ok=True)
        return False


def import_watch_folder(
    watch_dir: Path,
    library_root: Path,
    *,
    move: bool = False,
    platform_folders: dict[str, str] | None = None,
    min_age_seconds: float = 60.0,
) -> dict:
    """Scan watch_dir and copy or move completed ROMs into library_root/<platform>/."""
    result = {"imported": [], "skipped": 0, "errors": [], "platforms": []}
    if not watch_dir or not watch_dir.is_dir() or watch_dir.is_symlink():
        return result
    if not library_root or not library_root.is_dir():
        return result
    # Never watch the library root itself or a parent/child of it.
    try:
        w_res = watch_dir.resolve()
        l_res = library_root.resolve()
        if w_res == l_res or l_res in w_res.parents or w_res in l_res.parents:
            result["errors"].append("Watch folder must be outside the library directory.")
            return result
    except OSError:
        return result

    now = time.time()
    folder_map = platform_folders or {}
    touched: set[str] = set()

    candidates: list[tuple[Path, str]] = []
    for entry in sorted(watch_dir.iterdir()):
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        if entry.is_file():
            candidates.append((entry, ""))
        elif entry.is_dir():
            if _folder_has_partial(entry):
                result["skipped"] += 1
                continue
            for child in sorted(entry.iterdir()):
                if child.is_file() and not child.name.startswith(".") and not child.is_symlink():
                    candidates.append((child, entry.name))

    for src, parent_hint in candidates:
        if _is_recent(src, min_age_seconds, now):
            result["skipped"] += 1
            continue
        plat = detect_platform(src, parent_hint=parent_hint)
        if not plat:
            result["skipped"] += 1
            continue
        dest_folder = folder_map.get(plat) or plat
        dst = library_root / dest_folder / src.name
        if _safe_copy_or_move(src, dst, move=move):
            result["imported"].append({
                "source": str(src),
                "destination": str(dst),
                "platform": plat,
                "moved": move,
            })
            touched.add(plat)
        else:
            result["skipped"] += 1

    # Remove emptied 1-level subfolders when move=True
    if move:
        for entry in sorted(watch_dir.iterdir()):
            if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith("."):
                try:
                    if not any(entry.iterdir()):
                        entry.rmdir()
                except OSError:
                    pass

    result["platforms"] = sorted(touched)
    return result
