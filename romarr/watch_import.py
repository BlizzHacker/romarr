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

# Exact bracketed tag or folder-name tokens -> platform slug (avoids title-word false positives).
_BRACKET_TAG_RE = re.compile(r"[\[(]([^\]()]+)[\])]")
_PSP_SERIAL_RE = re.compile(r"\b(?:ul[ju]s|ul[ju]m|np[ehuj]h)-?\d+\b", re.IGNORECASE)
_TAG_MAP: dict[str, str] = {
    "switch": "switch",
    "nintendo switch": "switch",
    "nsp": "switch",
    "xci": "switch",
    "nsz": "switch",
    "ps3": "ps3",
    "playstation 3": "ps3",
    "ps2": "ps2",
    "playstation 2": "ps2",
    "psx": "psx",
    "ps1": "psx",
    "psone": "psx",
    "playstation": "psx",
    "playstation 1": "psx",
    "psp": "psp",
    "playstation portable": "psp",
    "wiiu": "wiiu",
    "wii u": "wiiu",
    "wii": "wii",
    "gamecube": "ngc",
    "ngc": "ngc",
    "gcn": "ngc",
    "dreamcast": "dc",
    "dc": "dc",
    "saturn": "saturn",
    "sega saturn": "saturn",
    "segacd": "segacd",
    "sega cd": "segacd",
    "mega cd": "segacd",
    "xbox 360": "xbox360",
    "xbox360": "xbox360",
    "x360": "xbox360",
    "3ds": "3ds",
    "nds": "nds",
    "nintendo ds": "nds",
    "n64": "n64",
    "gba": "gba",
    "snes": "snes",
    "nes": "nes",
}

# Extensions shared across multiple platforms require explicit platform tag/folder evidence.
_AMBIGUOUS_SINGLE_EXTS = frozenset({".iso", ".chd", ".rvz", ".cso", ".xex", ".zip", ".7z", ".rar"})


def _normalize_tag(raw: str) -> str:
    return " ".join(raw.strip().lower().replace("_", " ").split())


def _platform_from_tags(filename: str, parent_hint: str) -> str | None:
    if parent_hint:
        norm_parent = _normalize_tag(parent_hint)
        if norm_parent in _TAG_MAP:
            return _TAG_MAP[norm_parent]
    haystack = f"{filename} {parent_hint}"
    for match in _BRACKET_TAG_RE.finditer(haystack):
        token = _normalize_tag(match.group(1))
        if token in _TAG_MAP:
            return _TAG_MAP[token]
    if _PSP_SERIAL_RE.search(haystack):
        return "psp"
    return None


def detect_platform(path: Path, parent_hint: str = "") -> str | None:
    """Detect canonical platform ID from unambiguous extension or explicit tags."""
    ext = path.suffix.lower()
    if ext in _PARTIAL_EXTS or ext in _IGNORE_EXTS or ext in _DISC_SHEET_EXTS:
        return None
    if ext == ".md" and path.stem.lower() in _DOC_MD_STEMS:
        return None
    slug = _EXT_TO_PLATFORM.get(ext)
    if not slug and ext in _AMBIGUOUS_SINGLE_EXTS:
        slug = _platform_from_tags(path.name, parent_hint)
    if not slug:
        return None
    resolved = resolve_platform(slug)
    return resolved.slug if resolved is not None else slug


def _has_partial_sibling(path: Path) -> bool:
    """Return True if a top-level file has an active partial-download sidecar."""
    parent = path.parent
    name = path.name
    return any((parent / f"{name}{ext}").exists() for ext in _PARTIAL_EXTS)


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


def _file_identity(st: os.stat_result) -> tuple[int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _publish_no_clobber(src: Path, dst: Path, library_root: Path, *, move: bool) -> tuple[bool, str | None]:
    """Copy or move src -> dst atomically without ever overwriting an existing file.

    Returns (published, cleanup_error).
    """
    tmp: Path | None = None
    try:
        if src.is_symlink():
            return False, None
        src_stat = src.stat()
        src_size = src_stat.st_size
        if src_size <= 0:
            return False, None
        src_id = _file_identity(src_stat)
        dst_parent = dst.parent
        dst_parent.mkdir(parents=True, exist_ok=True)
        resolved_root = library_root.resolve()
        resolved_dst = dst_parent.resolve() / dst.name
        if not resolved_dst.is_relative_to(resolved_root) or resolved_dst.exists():
            return False, None

        tmp = resolved_dst.with_name(f".{resolved_dst.name}.romarr-tmp")
        shutil.copy2(src, tmp)
        if tmp.stat().st_size != src_size:
            tmp.unlink(missing_ok=True)
            return False, None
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
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError as exc:
        log.warning("Watch import failed for %s -> %s: %s", src, dst, exc)
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return False, None

    if not move:
        return True, None
    try:
        if _file_identity(src.stat()) != src_id:
            return True, f"imported {dst.name} but source changed before removal"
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
