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
from collections.abc import Callable
from pathlib import Path

from .revision_upgrades import normalize_base_title

_CUE_FILE_RE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', re.IGNORECASE)
_GDI_FILE_RE = re.compile(r'^\s*\d+\s+\d+\s+\d+\s+\d+\s+(?:"([^"]+)"|(\S+))')
_DISC_TRACK_RE = re.compile(r"\((?:dis[ck]|track)\s*([0-9ivx]+)\)", re.IGNORECASE)
_PAREN_RE = re.compile(r"\(([^()]+)\)")

DEFAULT_MAX_FILES = 100000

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


def _parse_gdi_tracks(gdi_path: Path, on_error: Callable[[OSError], None] | None = None) -> list[str]:
    tracks: list[str] = []
    try:
        lines = gdi_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        if on_error is not None:
            on_error(exc)
        return tracks
    for line in lines[1:]:
        m = _GDI_FILE_RE.match(line)
        if m:
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                tracks.append(ref)
    return tracks


def _parse_m3u_tracks(m3u_path: Path, on_error: Callable[[OSError], None] | None = None) -> list[str]:
    tracks: list[str] = []
    try:
        lines = m3u_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        if on_error is not None:
            on_error(exc)
        return tracks
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#"):
            tracks.append(s)
    return tracks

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


def _parse_cue_tracks(cue_path: Path, on_error: Callable[[OSError], None] | None = None) -> list[str]:
    tracks: list[str] = []
    try:
        text = cue_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        if on_error is not None:
            on_error(exc)
        return tracks
    for line in text.splitlines():
        m = _CUE_FILE_RE.match(line)
        if m:
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                tracks.append(ref)
    return tracks


def scan_library_health(
    root: Path,
    *,
    max_files: int | None = None,
    on_walk_error: Callable[[OSError], None] | None = None,
) -> dict:
    """Run a read-only Library Doctor health & storage audit on `root`.

    `on_walk_error` hears about anything the scan had to skip: a directory it
    could not list, a file it could not stat, or a .cue/.gdi/.m3u it could not
    read. The report itself is unchanged; callers use it to log a partial scan.
    """
    base = Path(root)
    if not base.exists() or not base.is_dir():
        return {
            "ok": False,
            "error": f"Library path does not exist: {base}",
            "health_score": 0,
        }

    limit = configured_max_files(max_files)
    total_files = 0
    total_bytes = 0
    truncated = False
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

    for dirpath, _dirnames, filenames in os.walk(base, onerror=on_walk_error):
        cur_dir = Path(dirpath)
        rel_dir = cur_dir.relative_to(base)
        platform = rel_dir.parts[0].lower() if rel_dir.parts else "root"

        # Pre-collect track paths owned by .cue / .gdi / .m3u in this folder
        owned_tracks: set[str] = set()
        for fname in filenames:
            low_ext = Path(fname).suffix.lower()
            refs: list[str] = []
            if low_ext == ".cue":
                refs = _parse_cue_tracks(cur_dir / fname, on_walk_error)
            elif low_ext == ".gdi":
                refs = _parse_gdi_tracks(cur_dir / fname, on_walk_error)
            elif low_ext == ".m3u":
                refs = _parse_m3u_tracks(cur_dir / fname, on_walk_error)
            for trk in refs:
                try:
                    owned_tracks.add(os.path.normcase(str((cur_dir / trk).resolve())))
                except OSError:
                    pass

        for fname in filenames:
            if total_files >= limit:
                truncated = True
                break
            total_files += 1
            fpath = cur_dir / fname
            try:
                st = fpath.stat()
            except OSError as exc:
                if on_walk_error is not None:
                    on_walk_error(exc)
                continue
            size = int(st.st_size)
            total_bytes += size
            rel = str(fpath.relative_to(base))
            ext = fpath.suffix.lower()

            if size == 0:
                empty_files.append(rel)
                continue

            if ext == ".cue":
                missing = []
                for trk in _parse_cue_tracks(fpath, on_walk_error):
                    try:
                        present = (cur_dir / trk).exists()
                    except OSError as exc:  # e.g. EACCES on an unsearchable folder
                        if on_walk_error is not None:
                            on_walk_error(exc)
                        continue
                    if not present:
                        missing.append(trk)
                if missing:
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
                try:
                    if os.path.normcase(str(fpath.resolve())) in owned_tracks:
                        continue
                except OSError:
                    pass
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
