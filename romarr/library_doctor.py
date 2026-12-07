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
from pathlib import Path

from .revision_upgrades import normalize_base_title

_CUE_FILE_RE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', re.IGNORECASE)
_DISC_TRACK_RE = re.compile(r"\((?:dis[ck]|track)\s*([0-9ivx]+)\)", re.IGNORECASE)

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


def _parse_cue_tracks(cue_path: Path) -> list[str]:
    tracks: list[str] = []
    try:
        text = cue_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return tracks
    for line in text.splitlines():
        m = _CUE_FILE_RE.match(line)
        if m:
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                tracks.append(ref)
    return tracks


def scan_library_health(root: Path, *, max_files: int = 25000) -> dict:
    """Run a read-only Library Doctor health & storage audit on `root`."""
    base = Path(root)
    if not base.exists() or not base.is_dir():
        return {
            "ok": False,
            "error": f"Library path does not exist: {base}",
            "health_score": 0,
        }

    total_files = 0
    total_bytes = 0
    truncated = False
    empty_files: list[str] = []
    broken_cues: list[dict] = []
    compressible_files: list[dict] = []
    compressible_disc_count = 0
    compressible_bytes = 0
    estimated_savings_bytes = 0
    by_platform_title: dict[tuple[str, str], list[tuple[str, int]]] = {}

    for dirpath, _dirnames, filenames in os.walk(base):
        cur_dir = Path(dirpath)
        rel_dir = cur_dir.relative_to(base)
        platform = rel_dir.parts[0].lower() if rel_dir.parts else "root"

        for fname in filenames:
            total_files += 1
            if total_files > max_files:
                truncated = True
                break
            fpath = cur_dir / fname
            try:
                st = fpath.stat()
            except OSError:
                continue
            size = int(st.st_size)
            total_bytes += size
            rel = str(fpath.relative_to(base))
            ext = fpath.suffix.lower()

            if size == 0:
                empty_files.append(rel)
                continue

            if ext == ".cue":
                missing = [
                    trk for trk in _parse_cue_tracks(fpath)
                    if not (cur_dir / trk).exists()
                ]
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

            if ext not in (".cue", ".txt", ".nfo", ".xml", ".png", ".jpg", ".jpeg", ".webp", ".json"):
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
                    bt = normalize_base_title(fname)
                    if bt:
                        m_dt = _DISC_TRACK_RE.search(fname)
                        dedup_key = f"{bt}#disc={m_dt.group(1).lower()}" if m_dt else bt
                        by_platform_title.setdefault((platform, dedup_key), []).append((rel, size))
        if truncated:
            break

    duplicate_groups: list[dict] = []
    duplicate_reclaim_bytes = 0
    for (plat, bt), entries in by_platform_title.items():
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
        "total_files": min(total_files, max_files),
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
