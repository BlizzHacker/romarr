"""Library Doctor: automated ROM health diagnostics & storage savings analyzer.

Scans a local ROM directory (read-only, never modifies files) and produces a
0-100 health score with concrete, actionable diagnostics:
  - Broken multi-file disc sets (.cue referencing missing .bin/.img/.wav tracks)
  - Zero-byte or suspiciously truncated files
  - Uncompressed optical disc images (.iso/.bin/.img/.mdf) with CHD/RVZ savings estimate
  - Duplicate base titles per platform (reclaimable 1G1R space)
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .file_reports import _PinnedLibrary
from .revision_upgrades import normalize_base_title

_CUE_FILE_RE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', re.IGNORECASE)
_GDI_FILE_RE = re.compile(r'^\s*\d+\s+\d+\s+\d+\s+\d+\s+(?:"([^"]+)"|(\S+))')
_DISC_TRACK_RE = re.compile(r"\((?:dis[ck]|track)\s*([0-9ivx]+)\)", re.IGNORECASE)
_PAREN_RE = re.compile(r"\(([^()]+)\)")

DEFAULT_MAX_FILES = 100000

_MAX_DESCRIPTOR_BYTES = 8 * 1024 * 1024
_MAX_DESCRIPTOR_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_DESCRIPTOR_REFERENCES = 200000
_MAX_SCAN_DIRECTORIES = 250000
_MAX_SCAN_ENTRIES = 500000


@dataclass
class _InventoryBudget:
    """Bound directory traversal and descriptor work across the full scan."""

    directories: int = _MAX_SCAN_DIRECTORIES
    entries: int = _MAX_SCAN_ENTRIES
    descriptor_bytes: int = _MAX_DESCRIPTOR_TOTAL_BYTES
    references: int = _MAX_DESCRIPTOR_REFERENCES

_SAME_RELEASE_REGIONS = frozenset({
    "usa", "us", "u", "europe", "eu", "e", "japan", "jp", "j", "world", "w",
    "australia", "au", "canada", "ca", "france", "fr", "germany", "de",
    "spain", "es", "italy", "it", "korea", "kr", "china", "cn", "taiwan", "tw",
    "asia", "brazil", "br", "netherlands", "nl", "sweden", "se", "uk",
    "united kingdom", "scandinavia", "hong kong", "russia", "ru",
    "poland", "pl", "norway", "no", "denmark", "dk", "finland", "fi",
    "mexico", "mx", "greece", "gr", "portugal", "pt", "belgium", "be",
    "austria", "at", "switzerland", "ch", "ireland", "ie", "new zealand", "nz",
    "argentina", "ar", "latin america", "unknown", "pal", "ntsc",
})
_LANG_CODE_RE = re.compile(
    r"^(?:en|fr|de|es|it|ja|ko|zh|pt|nl|sv|no|da|fi|pl|ru|cs|hu|el|tr|he|ar|ca|hr|sk|sl|uk|vi|th|id|ms|bg|ro|sr|eu|gl|cy|ga|is|mt|lv|lt|et|hi)(?:-[a-z]{2,4})?$",
    re.IGNORECASE,
)
_SAME_RELEASE_TAG_RE = re.compile(
    r"^(?:rev\s*[0-9a-z.\-]+|v\d[\d.a-z\-]*|beta(?:\s*\d*)?|proto(?:\s*\d*)?|demo(?:\s*\d*)?|"
    r"sample(?:\s*\d*)?|kiosk(?:\s*\d*)?|promo(?:\s*\d*)?|unl|alt(?:\s*\d*)?|"
    r"aftermarket|pirate|reprint|rerelease|re-release|lodge\s*net|np)$",
    re.IGNORECASE,
)


def configured_max_files(max_files: int | None = None) -> int:
    """Resolve the Library Doctor file cap from an explicit argument or ROMARR_DOCTOR_MAX_FILES."""
    if max_files is not None:
        return max(1, int(max_files))
    raw = (os.environ.get("ROMARR_DOCTOR_MAX_FILES") or "").strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_MAX_FILES


def _is_same_release_paren(text: str) -> bool:
    """Return True when a parenthetical tag represents region, language, or revision/tier."""
    cleaned = text.strip()
    if not cleaned:
        return True
    if _SAME_RELEASE_TAG_RE.match(cleaned):
        return True
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if parts and all(p.lower() in _SAME_RELEASE_REGIONS for p in parts):
        return True
    if parts and all(_LANG_CODE_RE.match(p) for p in parts):
        return True
    return False


def _doctor_dedup_key(fname: str) -> str:
    """Build a duplicate-grouping key that keeps distinguishing variant/disc tags."""
    bt = normalize_base_title(fname)
    if not bt:
        return ""
    stem = Path(fname).stem
    extra_tags: list[str] = []
    for m in _PAREN_RE.finditer(stem):
        raw = m.group(1).strip()
        if not raw or _is_same_release_paren(raw):
            continue
        low = re.sub(r"\s+", " ", raw.lower())
        if re.search(rf"\b{re.escape(low)}\b", bt):
            continue
        extra_tags.append(low)
    m_dt = _DISC_TRACK_RE.search(fname)
    if m_dt:
        disc_tag = f"disc={m_dt.group(1).lower()}"
        extra_tags = [t for t in extra_tags if not re.match(r"^(?:dis[ck]|track)\s*[0-9ivx]+$", t)]
        extra_tags.append(disc_tag)
    if not extra_tags:
        return bt
    return f"{bt}#" + "#".join(extra_tags)


def _parse_gdi_lines(lines: list[str], *, stop_after: int | None = None) -> list[str]:
    """Extract track names, optionally stopping after a bounded prefix."""
    tracks: list[str] = []
    for line in lines[1:]:
        if stop_after is not None and len(tracks) >= stop_after:
            break
        m = _GDI_FILE_RE.match(line)
        if m:
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                tracks.append(ref)
    return tracks


def _parse_gdi_tracks(gdi_path: Path, on_error: Callable[[OSError], None] | None = None) -> list[str]:
    """Read a GDI track list using the shared parser."""
    try:
        return _parse_gdi_lines(gdi_path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError as exc:
        if on_error is not None:
            on_error(exc)
        return []


def _parse_m3u_lines(lines: list[str], *, stop_after: int | None = None) -> list[str]:
    """Extract track names, optionally stopping after a bounded prefix."""
    tracks: list[str] = []
    for line in lines:
        if stop_after is not None and len(tracks) >= stop_after:
            break
        s = line.strip()
        if s and not s.startswith("#"):
            tracks.append(s)
    return tracks


def _parse_m3u_tracks(m3u_path: Path, on_error: Callable[[OSError], None] | None = None) -> list[str]:
    """Read a M3U track list using the shared parser."""
    try:
        return _parse_m3u_lines(m3u_path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError as exc:
        if on_error is not None:
            on_error(exc)
        return []

# Uncompressed optical disc extensions -> recommended modern lossless format & typical ratio saved
_COMPRESSIBLE_DISC_EXTS: dict[str, tuple[str, float]] = {
    ".iso": ("CHD / RVZ", 0.45),
    ".bin": ("CHD", 0.50),
    ".img": ("CHD", 0.48),
    ".mdf": ("CHD", 0.48),
    ".nrg": ("CHD", 0.45),
    ".gdi": ("CHD", 0.50),
}

_MIN_COMPRESSIBLE_BYTES = 10 * 1024 * 1024  # 10 MiB threshold so tiny cartridge .bin files are skipped


def _parse_cue_lines(lines: list[str], *, stop_after: int | None = None) -> list[str]:
    """Extract track names, optionally stopping after a bounded prefix."""
    tracks: list[str] = []
    for line in lines:
        if stop_after is not None and len(tracks) >= stop_after:
            break
        m = _CUE_FILE_RE.match(line)
        if m:
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                tracks.append(ref)
    return tracks


def _parse_cue_tracks(cue_path: Path, on_error: Callable[[OSError], None] | None = None) -> list[str]:
    """Read a CUE track list using the shared parser."""
    try:
        return _parse_cue_lines(cue_path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError as exc:
        if on_error is not None:
            on_error(exc)
        return []


def _linked(info: os.stat_result) -> bool:
    """Identify links and Windows reparse points without traversing them."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _local_directory(path: Path) -> bool:
    """Returns true if the path is a local directory and not a symbolic link."""
    try:
        info = path.lstat()
        return stat.S_ISDIR(info.st_mode) and not _linked(info)
    except OSError:
        return False


@contextmanager
def _scoped_scandir(base: Path, folder: Path, identity: tuple[int, int]):
    """Enumerate through the existing pinned library directory guard."""
    with _PinnedLibrary(base, expected=identity) as pins:
        if folder == base:
            descriptor, path = pins.root_fd, base
        else:
            descriptor, path, _ = pins.parent((folder.relative_to(base) / ".listing").as_posix())
        pins.validate()
        # Windows uses the validated native directory binding; POSIX can
        # enumerate the descriptor directly.
        with os.scandir(path if pins.windows else descriptor) as entries:
            yield entries
        pins.validate()


def _scoped_stat(base: Path, path: Path, identity: tuple[int, int]) -> os.stat_result:
    """Inspect the final entry under pinned parents without following links."""
    with _PinnedLibrary(base, expected=identity) as pins:
        location = pins.parent(path.relative_to(base).as_posix())
        info = pins.entry_stat(location)
        pins.validate()
        return info


def _read_inventory_descriptor(base: Path, path: Path, expected: os.stat_result,
                               identity: tuple[int, int], limit: int) -> bytes:
    """Read only the bounded regular file whose metadata was inventoried."""
    with _PinnedLibrary(base, expected=identity) as pins:
        location = pins.parent(path.relative_to(base).as_posix())
        with pins.open(location) as stream:
            opened = os.fstat(stream.fileno())
            if (_linked(opened) or not os.path.samestat(opened, expected)
                    or opened.st_size != expected.st_size or opened.st_size > limit):
                raise ValueError("Descriptor changed since inventory")
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
            if (len(data) > limit or (after.st_size, after.st_mtime_ns)
                    != (opened.st_size, opened.st_mtime_ns)):
                raise ValueError("Descriptor changed during inventory")
            pins.validate()
            return data


def _contained_track(base: Path, parent: Path, name: str, identity: tuple[int, int],
                     *, missing: list[str] | None = None, budget: _InventoryBudget | None = None) -> Path | None:
    """Check descriptor path components in order, without following links."""
    if not name or any(ord(ch) < 32 for ch in name):
        return None
    track = Path(name)
    if track.is_absolute():
        if not track.is_relative_to(base):
            return None
        parts = track.relative_to(base).parts
        current = base
    elif track.anchor:
        return None
    else:
        parts = track.parts
        current = parent
    try:
        for index, part in enumerate(parts):
            if part == "..":
                if current == base:
                    return None
                current = current.parent
                continue
            current /= part
            if index < len(parts) - 1:
                if budget is not None:
                    if budget.references <= 0:
                        return None
                    budget.references -= 1
                info = _scoped_stat(base, current, identity)
                if _linked(info):
                    return None
                if not stat.S_ISDIR(info.st_mode):
                    if missing is not None:
                        missing.append(name)
                    return None
    except (FileNotFoundError, NotADirectoryError):
        if missing is not None:
            missing.append(name)
        return None
    except (OSError, ValueError):
        return None
    return current if current != base else None


def scan_library_health(
    root: Path,
    *,
    max_files: int | None = None,
    on_walk_error: Callable[[OSError], None] | None = None,
    inventory_budget: _InventoryBudget | None = None,
) -> dict:
    """Audit a local folder without modifying its files."""
    base = Path(root).absolute()
    if not _local_directory(base):
        return {"ok": False, "error": f"Library folder could not be checked: {base}", "health_score": 0}
    try:
        initial = base.lstat()
        resolved = base.resolve(strict=True)
        if not stat.S_ISDIR(initial.st_mode) or _linked(initial) or not os.path.samestat(initial, resolved.lstat()):
            raise ValueError("Library root changed")
    except (OSError, RuntimeError, ValueError):
        return {"ok": False, "error": "Library root could not be verified.", "health_score": 0}
    base, identity = resolved, (initial.st_dev, initial.st_ino)
    limit = configured_max_files(max_files)
    budget = inventory_budget if inventory_budget is not None else _InventoryBudget()
    partial = False
    def incomplete(error=None):
        """Marks the scan as incomplete and invokes the error callback if provided."""
        nonlocal partial
        partial = True
        if on_walk_error is not None and isinstance(error, OSError):
            on_walk_error(error)

    total_files = 0
    total_bytes = 0
    truncated = False
    directory_limit_reached = False
    empty_files: list[str] = []
    broken_cues: list[dict] = []
    compressible_files: list[dict] = []
    compressible_disc_count = 0
    compressible_bytes = 0
    estimated_savings_bytes = 0
    # (platform, dedup_key) -> {unit_key: (representative_rel, total_size)}
    # Files inside the same nested game folder share one unit_key so multi-file
    # game folders (e.g. .a0/.20 cartridge blocks or multi-track .bin discs)
    # are never flagged as duplicates of each other.
    by_platform_title: dict[tuple[str, str], dict[str, tuple[str, int]]] = {}

    pending = [base]
    parsers = {".cue": _parse_cue_lines, ".gdi": _parse_gdi_lines, ".m3u": _parse_m3u_lines}
    while pending:
        if not budget.directories or not budget.entries:
            truncated = True
            break
        budget.directories -= 1
        cur_dir = pending.pop()
        rel_dir = cur_dir.relative_to(base)
        platform = rel_dir.parts[0].lower() if rel_dir.parts else "root"
        selected = []
        children = []
        try:
            with _scoped_scandir(base, cur_dir, identity) as entries:
                for entry in entries:
                    if not budget.entries:
                        truncated = True
                        break
                    budget.entries -= 1
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if (os.name == "nt" and stat.S_ISREG(info.st_mode)
                                and Path(entry.name).suffix.lower() in parsers):
                            # Windows DirEntry.stat() does not provide file IDs.
                            info = _scoped_stat(base, cur_dir / entry.name, identity)
                    except (OSError, ValueError) as exc:
                        incomplete(exc)
                        continue
                    if _linked(info):
                        incomplete()
                    elif stat.S_ISDIR(info.st_mode):
                        if len(children) + len(pending) < budget.directories:
                            children.append(cur_dir / entry.name)
                        else:
                            directory_limit_reached = True
                            incomplete()
                    elif stat.S_ISREG(info.st_mode):
                        if total_files + len(selected) >= limit:
                            truncated = True
                            break
                        selected.append((entry.name, info))
        except (OSError, ValueError) as exc:
            if cur_dir == base:
                return {"ok": False, "error": "Library folder could not be read.", "health_score": 0}
            incomplete(exc)
            continue
        pending.extend(sorted(children, reverse=True))

        owned_tracks = set()
        missing_cues = {}
        for name, info in selected:
            path = cur_dir / name
            suffix = path.suffix.lower()
            if suffix not in parsers:
                continue
            allowance = min(_MAX_DESCRIPTOR_BYTES, budget.descriptor_bytes)
            if not allowance or info.st_size > allowance or not budget.references:
                incomplete()
                continue
            try:
                data = _read_inventory_descriptor(base, path, info, identity, allowance)
                budget.descriptor_bytes -= len(data)
            except (OSError, ValueError) as exc:
                budget.descriptor_bytes -= allowance
                incomplete(exc)
                continue
            refs = parsers[suffix](data.decode("utf-8", errors="replace").splitlines(),
                                   stop_after=budget.references + 1)
            if len(refs) > budget.references:
                budget.references = 0
                incomplete()
                continue
            budget.references -= len(refs)
            missing = [] if suffix == ".cue" else None
            for ref in refs:
                before = len(missing) if missing is not None else 0
                target = _contained_track(base, cur_dir, ref, identity, missing=missing, budget=budget)
                if target is None:
                    if missing is None or len(missing) == before:
                        incomplete()
                    continue
                owned_tracks.add(target)
                if missing is None:
                    continue
                try:
                    target_info = _scoped_stat(base, target, identity)
                    if _linked(target_info):
                        incomplete()
                    elif not stat.S_ISREG(target_info.st_mode):
                        missing.append(ref)
                except (FileNotFoundError, NotADirectoryError):
                    missing.append(ref)
                except (OSError, ValueError) as exc:
                    incomplete(exc)
            if missing:
                missing_cues[name] = missing

        for fname, st in selected:
            total_files += 1
            fpath = cur_dir / fname
            size = int(st.st_size)
            total_bytes += size
            rel = str(fpath.relative_to(base))
            ext = fpath.suffix.lower()

            if size == 0:
                empty_files.append(rel)
                continue

            if ext == ".cue" and (missing := missing_cues.get(fname)):
                broken_cues.append({"cue": rel, "missing_tracks": missing})

            if ext in _COMPRESSIBLE_DISC_EXTS and size >= _MIN_COMPRESSIBLE_BYTES:
                target_fmt, ratio = _COMPRESSIBLE_DISC_EXTS[ext]
                saved = int(size * ratio)
                compressible_disc_count += 1
                compressible_bytes += size
                estimated_savings_bytes += saved
                if len(compressible_files) < 200:
                    compressible_files.append({
                        "path": rel,
                        "size_bytes": size,
                        "recommended_format": target_fmt,
                        "estimated_savings_bytes": saved,
                    })

            if ext not in (".cue", ".gdi", ".m3u", ".txt", ".nfo", ".xml", ".png", ".jpg", ".jpeg", ".webp", ".json"):
                if fpath in owned_tracks:
                    continue
                subparts_lower = {part.lower() for part in rel_dir.parts[1:]}
                is_extra_folder = bool(subparts_lower & {
                    "update", "updates", "dlc", "dlcs", "patch", "patches", "extras", "translations",
                })
                is_arcade_chd = ext == ".chd" and (
                    platform in {"arcade", "mame", "fbneo", "neogeo"} or len(rel_dir.parts) >= 2
                )
                is_multifile_pc_dir = len(rel_dir.parts) >= 2 and platform in {
                    "scummvm", "dos", "pc", "win", "windows",
                }
                is_switch_extra_tag = bool(
                    re.search(r"\[v(?:[1-9]\d*)\]|\[(?:upd|update|dlc)\]", fname, re.IGNORECASE)
                )
                if not (is_extra_folder or is_arcade_chd or is_multifile_pc_dir or is_switch_extra_tag):
                    dedup_key = _doctor_dedup_key(fname)
                    if dedup_key:
                        units = by_platform_title.setdefault((platform, dedup_key), {})
                        is_structure_b_roms = len(rel_dir.parts) == 2 and rel_dir.parts[1].lower() == "roms"
                        unit_key = f"dir:{rel_dir}" if (len(rel_dir.parts) >= 2 and not is_structure_b_roms) else f"file:{rel}"
                        prev = units.get(unit_key)
                        if prev is None:
                            units[unit_key] = (rel, size)
                        else:
                            units[unit_key] = (prev[0], prev[1] + size)
        if truncated:
            break

    truncated = truncated or directory_limit_reached

    duplicate_groups: list[dict] = []
    duplicate_reclaim_bytes = 0
    for (plat, bt), units in by_platform_title.items():
        entries = list(units.values())
        if len(entries) > 1:
            entries_sorted = sorted(entries, key=lambda x: x[1], reverse=True)
            reclaim = sum(sz for _, sz in entries_sorted[1:])
            duplicate_reclaim_bytes += reclaim
            if len(duplicate_groups) < 200:
                duplicate_groups.append({
                    "platform": plat,
                    "title": bt,
                    "count": len(entries),
                    "files": [p for p, _ in entries_sorted],
                    "reclaimable_bytes": reclaim,
                })

    # Compute transparent 0-100 health score
    penalty = (
        min(40, len(broken_cues) * 10)
        + min(25, len(empty_files) * 5)
        + min(20, len(duplicate_groups) * 2)
        + (10 if estimated_savings_bytes > 1024 * 1024 * 1024 else 0)
    )
    score = max(0, 100 - penalty)

    return {
        "ok": True,
        "root": str(base),
        "health_score": score,
        "total_files": total_files,
        "max_files": limit,
        "total_bytes": total_bytes,
        "truncated": truncated,
        "coverage_complete": not (truncated or partial),
        "summary": {
            "broken_cues": len(broken_cues),
            "empty_files": len(empty_files),
            "duplicate_groups": len(duplicate_groups),
            "duplicate_reclaimable_bytes": duplicate_reclaim_bytes,
            "compressible_disc_count": compressible_disc_count,
            "compressible_bytes": compressible_bytes,
            "estimated_compression_savings_bytes": estimated_savings_bytes,
        },
        "broken_cues": broken_cues[:200],
        "empty_files": empty_files[:200],
        "duplicate_groups": duplicate_groups,
        "compressible_discs": compressible_files,
    }
