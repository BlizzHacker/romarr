"""Optional watch-folder auto-importer for completed/orphaned single-file ROMs.

Scans a user-configured downloads directory (for example, when downloads finish
after a client stall timeout or are removed from qBittorrent/NZBGet), detects
each single-file ROM's canonical platform, and copies or moves it into the
matching library platform directory without overwriting existing files.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from pathlib import Path

from .library import platform_dir
from .platforms import resolve as resolve_platform

log = logging.getLogger(__name__)

_PARTIAL_EXTS = frozenset({
    ".!qb", ".part", ".crdownload", ".tmp", ".aria2", ".downloading", ".incomplete",
})
_IGNORE_EXTS = frozenset({
    ".txt", ".nfo", ".rtf", ".pdf", ".png", ".jpg", ".jpeg", ".webp",
    ".gif", ".xml", ".json", ".srt", ".url", ".lnk", ".bat", ".exe", ".dll",
    ".msi", ".torrent", ".nzb", ".sfv", ".md5", ".sha1", ".sha256",
})
_DOC_MD_STEMS = frozenset({"readme", "changelog", "license", "contributing", "notes"})
# Multi-file disc sheets and raw track files are never flattened individually.
_DISC_SHEET_EXTS = frozenset({".cue", ".gdi", ".m3u", ".m3u8", ".ccd", ".mds", ".bin", ".raw", ".img", ".sub"})

# Unambiguous single-file ROM extensions -> canonical ROMarr platform IDs.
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
    ".wbfs": "wii",
    ".wia": "wii",
    ".wua": "wiiu",
    ".wux": "wiiu",
    ".cso": "psp",
    ".xex": "xbox360",
    ".cdi": "dc",
    ".md": "genesis-slash-megadrive",
    ".gen": "genesis-slash-megadrive",
    ".smd": "genesis-slash-megadrive",
    ".sms": "sms",
    ".gg": "gamegear",
    ".32x": "sega32",
    ".pce": "turbografx16--1",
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

# Explicit platform markers in file or parent folder names (for ambiguous .iso/.chd/.rvz/.zip/.7z).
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

_AMBIGUOUS_SINGLE_EXTS = frozenset({".iso", ".chd", ".rvz", ".zip", ".7z", ".rar"})


def detect_platform(path: Path, parent_hint: str = "") -> str | None:
    """Detect canonical platform ID from unambiguous extension or explicit tags."""
    ext = path.suffix.lower()
    if ext in _PARTIAL_EXTS or ext in _IGNORE_EXTS or ext in _DISC_SHEET_EXTS:
        return None
    if ext == ".md" and path.stem.lower() in _DOC_MD_STEMS:
        return None
    slug = _EXT_TO_PLATFORM.get(ext)
    if not slug and ext in _AMBIGUOUS_SINGLE_EXTS:
        haystack = f"{parent_hint} {path.name}"
        for pattern, candidate in _TAG_PATTERNS:
            if pattern.search(haystack):
                slug = candidate
                break
    if not slug:
        return None
    resolved = resolve_platform(slug)
    return resolved.slug if resolved is not None else slug


def _has_partial_sibling(path: Path) -> bool:
    """Return True if a top-level file has an active partial-download sidecar."""
    parent = path.parent
    name = path.name
    for ext in _PARTIAL_EXTS:
        if (parent / f"{name}{ext}").exists():
            return True
    return False


def _folder_is_busy_or_disc_set(folder: Path) -> bool:
    """Skip folders containing partial downloads or multi-file disc sheets."""
    try:
        for child in folder.rglob("*"):
            if child.is_file():
                ext = child.suffix.lower()
                if ext in _PARTIAL_EXTS or ext in _DISC_SHEET_EXTS:
                    return True
    except OSError:
        return True
    return False


def _is_recent(path: Path, min_age_seconds: float, now: float) -> bool:
    if min_age_seconds <= 0:
        return False
    try:
        return (now - path.stat().st_mtime) < min_age_seconds
    except OSError:
        return True


def _is_excluded(path: Path, excluded_resolved: set[Path]) -> bool:
    if not excluded_resolved:
        return False
    try:
        res = path.resolve()
    except OSError:
        return True
    return any(res == ex or ex in res.parents or res in ex.parents for ex in excluded_resolved)


def _publish_no_clobber(src: Path, dst: Path, library_root: Path, *, move: bool) -> tuple[bool, str | None]:
    """Copy or move src -> dst atomically without ever overwriting an existing file.

    Returns (published, cleanup_error).
    """
    tmp: Path | None = None
    try:
        if src.is_symlink():
            return False, None
        src_size = src.stat().st_size
        if src_size <= 0:
            return False, None
        dst_parent = dst.parent
        dst_parent.mkdir(parents=True, exist_ok=True)
        resolved_root = library_root.resolve()
        resolved_dst = (dst_parent.resolve() / dst.name)
        if not resolved_dst.is_relative_to(resolved_root):
            return False, None
        if resolved_dst.exists():
            return False, None

        tmp = resolved_dst.with_name(f".{resolved_dst.name}.romarr-tmp")
        shutil.copy2(src, tmp)
        if tmp.stat().st_size != src_size:
            tmp.unlink(missing_ok=True)
            return False, None
        # Atomic no-clobber link + remove temp file (never overwrites an existing target).
        try:
            os.link(tmp, resolved_dst)
        except FileExistsError:
            tmp.unlink(missing_ok=True)
            return False, None
        except OSError:
            if resolved_dst.exists():
                tmp.unlink(missing_ok=True)
                return False, None
            os.replace(tmp, resolved_dst)
        else:
            tmp.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("Watch import failed for %s -> %s: %s", src, dst, exc)
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        return False, None

    if not move:
        return True, None
    try:
        src.unlink()
        return True, None
    except OSError as exc:
        log.warning("Watch import committed %s but could not remove source %s: %s", dst, src, exc)
        return True, f"imported {dst.name} but could not remove source: {exc}"


def _collect_candidates(watch_dir: Path, result: dict) -> list[tuple[Path, str]]:
    candidates: list[tuple[Path, str]] = []
    for entry in sorted(watch_dir.iterdir()):
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        if entry.is_file():
            if _has_partial_sibling(entry):
                result["skipped"] += 1
                continue
            candidates.append((entry, ""))
        elif entry.is_dir():
            if _folder_is_busy_or_disc_set(entry):
                result["skipped"] += 1
                continue
            for child in sorted(entry.iterdir()):
                if child.is_file() and not child.name.startswith(".") and not child.is_symlink():
                    candidates.append((child, entry.name))
    return candidates


def import_watch_folder(
    watch_dir: Path,
    library_root: Path,
    *,
    move: bool = False,
    layout: str = "flat",
    platform_folders: dict[str, str] | None = None,
    excluded_paths: tuple[Path, ...] | list[Path] = (),
    min_age_seconds: float = 60.0,
) -> dict:
    """Scan watch_dir and copy or move completed single-file ROMs into library_root."""
    result: dict = {"imported": [], "skipped": 0, "errors": [], "platforms": []}
    if not watch_dir or not watch_dir.is_dir() or watch_dir.is_symlink():
        return result
    if not library_root or not library_root.is_dir():
        return result
    try:
        w_res = watch_dir.resolve()
        l_res = library_root.resolve()
        if w_res == l_res or l_res in w_res.parents or w_res in l_res.parents:
            result["errors"].append("Watch folder must be outside the library directory.")
            return result
    except OSError:
        return result

    excluded_resolved: set[Path] = set()
    for p in excluded_paths:
        try:
            excluded_resolved.add(Path(p).resolve())
        except OSError:
            continue

    now = time.time()
    touched: set[str] = set()
    candidates = _collect_candidates(watch_dir, result)

    for src, parent_hint in candidates:
        if _is_excluded(src, excluded_resolved) or _is_recent(src, min_age_seconds, now):
            result["skipped"] += 1
            continue
        plat = detect_platform(src, parent_hint=parent_hint)
        if not plat:
            result["skipped"] += 1
            continue
        target_dir = platform_dir(library_root, plat, layout=layout, platform_folders=platform_folders)
        dst = target_dir / src.name
        published, cleanup_err = _publish_no_clobber(src, dst, library_root, move=move)
        if published:
            result["imported"].append({
                "source": str(src),
                "destination": str(dst),
                "platform": plat,
                "moved": move and cleanup_err is None,
            })
            touched.add(plat)
            if cleanup_err:
                result["errors"].append(cleanup_err)
        else:
            result["skipped"] += 1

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
