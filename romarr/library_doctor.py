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
from dataclasses import dataclass, field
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


_NamedEntry = tuple[int, int, str, int, int]


@dataclass
class _InventoryBudget:
    """Bound directory traversal and descriptor work across the full scan."""

    directories: int = _MAX_SCAN_DIRECTORIES
    entries: int = _MAX_SCAN_ENTRIES
    descriptor_bytes: int = _MAX_DESCRIPTOR_TOTAL_BYTES
    references: int = _MAX_DESCRIPTOR_REFERENCES
    scanned_entries: set[_NamedEntry] | None = None
    broken_cues_seen: dict[tuple[_NamedEntry, tuple[str, ...]], dict] = field(default_factory=dict)
    classification_dirs: dict[tuple[Path, str, tuple[int, int]], Path] = field(default_factory=dict)
    classified_entries: dict[tuple[Path, str, str, _NamedEntry], tuple[Path, int]] = field(default_factory=dict)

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


class _ScopedEntry:
    """Keep directory-entry identity lookup bound to the enumerated pinned view."""

    def __init__(self, entry, pins, descriptor, path, identify_files):
        """Retain the listing location until the consumer inspects this entry."""
        self.name = entry.name
        self._entry = entry
        self._pins = pins
        self._location = (descriptor, path, entry.name)
        self._identify_files = identify_files

    def stat(self, *, follow_symlinks):
        """Inspect the entry and complete missing identity without following links."""
        if follow_symlinks:
            raise ValueError("Library inventory must not follow links.")
        info = self._entry.stat(follow_symlinks=False)
        if (stat.S_ISREG(info.st_mode) and not info.st_ino
                and (self._identify_files or Path(self.name).suffix.lower() in (".cue", ".gdi", ".m3u"))):
            # Windows DirEntry.stat() does not supply file identities.
            self._pins.validate()
            info = self._pins.entry_stat(self._location)
            self._pins.validate()
        return info


@contextmanager
def _scoped_scandir(base: Path, folder: Path, identity: tuple[int, int],
                    *, directory_ids: list[tuple[int, int]] | None = None):
    """Enumerate through the existing pinned library directory guard."""
    with _PinnedLibrary(base, expected=identity) as pins:
        if folder == base:
            descriptor, path = pins.root_fd, base
        else:
            descriptor, path, _ = pins.parent((folder.relative_to(base) / ".listing").as_posix())
        pins.validate()
        if directory_ids is not None:
            info = os.stat(path, follow_symlinks=False) if pins.windows else os.fstat(descriptor)
            if not stat.S_ISDIR(info.st_mode) or _linked(info):
                raise ValueError("Library directory changed.")
            if info.st_ino:
                directory_ids.append((info.st_dev, info.st_ino))
        # Inspect each mount view: directory identity alone does not establish
        # that mounted descendants are identical.
        with os.scandir(path if pins.windows else descriptor) as entries:
            yield (_ScopedEntry(entry, pins, descriptor, path, directory_ids is not None)
                   for entry in entries)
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


def _verified_root(root: Path) -> tuple[Path, tuple[int, int]]:
    """Resolve a configured directory without accepting a linked or changed root."""
    base = Path(root).absolute()
    if not _local_directory(base):
        raise ValueError(f"Library folder could not be checked: {base}")
    try:
        initial = base.lstat()
        resolved = base.resolve(strict=True)
        if not stat.S_ISDIR(initial.st_mode) or _linked(initial) or not os.path.samestat(initial, resolved.lstat()):
            raise ValueError("Library root changed")
    except (OSError, RuntimeError, ValueError):
        raise ValueError("Library root could not be verified.") from None
    return resolved, (initial.st_dev, initial.st_ino)


def _health_score(broken: int, empty: int, duplicates: int, savings: int) -> int:
    """Use the existing health-score penalties for the observed findings."""
    penalty = (min(40, broken * 10) + min(25, empty * 5)
               + min(20, duplicates * 2) + (10 if savings > 1024 * 1024 * 1024 else 0))
    return max(0, 100 - penalty)


@dataclass
class _DuplicateUnit:
    """A logical game unit and the physical named entries contributing to it."""

    representative: str
    size: int = 0
    members: set[_NamedEntry | Path] = field(default_factory=set)


_DuplicateUnits = dict[tuple[str, str], dict[str, _DuplicateUnit]]
_DuplicateSignature = tuple[str, str, frozenset[frozenset[_NamedEntry | Path]]]


def _path_rank(path: Path) -> tuple[int, str]:
    """Prefer the shallowest observed spelling, then a stable lexical tie-break."""
    return len(path.parts), str(path)


def _add_duplicate_unit(
    groups: _DuplicateUnits, platform: str, title: str, relative_dir: Path,
    member: _NamedEntry | Path, representative: str, size: int,
) -> None:
    """Assign a named member to a logical file or multi-file game unit."""
    units = groups.setdefault((platform, title), {})
    is_structure_b_roms = len(relative_dir.parts) == 2 and relative_dir.parts[1].lower() == "roms"
    unit_key = (f"dir:{relative_dir}" if len(relative_dir.parts) >= 2 and not is_structure_b_roms
                else f"file:{member}")
    unit = units.setdefault(unit_key, _DuplicateUnit(representative))
    if member not in unit.members:
        unit.members.add(member)
        unit.size += size


def _collect_classified_entries(
    budget: _InventoryBudget, units_by_library: dict[Path, _DuplicateUnits],
) -> None:
    """Group shared members once using the canonical observed physical directory."""
    for (library, platform, title, member), (path, size) in sorted(budget.classified_entries.items()):
        directory = budget.classification_dirs[(library, platform, member[:2])]
        _add_duplicate_unit(
            units_by_library[library], platform, title, directory, member, str(path), size,
        )


def _duplicate_findings(
    by_platform_title: _DuplicateUnits, seen: set[_DuplicateSignature] | None = None,
) -> tuple[list[dict], int, int]:
    """Report duplicate game units only after their entire library has been scanned."""
    duplicate_groups: list[dict] = []
    duplicate_group_count = 0
    duplicate_reclaim_bytes = 0
    for (plat, bt), units in by_platform_title.items():
        entries = list(units.values())
        if len(entries) > 1:
            if seen is not None:
                signature = (plat, bt, frozenset(frozenset(unit.members) for unit in entries))
                if signature in seen:
                    continue
                seen.add(signature)
            duplicate_group_count += 1
            entries_sorted = sorted(entries, key=lambda unit: -unit.size)
            reclaim = sum(unit.size for unit in entries_sorted[1:])
            duplicate_reclaim_bytes += reclaim
            if len(duplicate_groups) < 200:
                duplicate_groups.append({
                    "platform": plat,
                    "title": bt,
                    "count": len(entries),
                    "files": [unit.representative for unit in entries_sorted],
                    "reclaimable_bytes": reclaim,
                })
    return duplicate_groups, duplicate_group_count, duplicate_reclaim_bytes


def scan_library_health(
    root: Path,
    *,
    max_files: int | None = None,
    on_walk_error: Callable[[OSError], None] | None = None,
    inventory_budget: _InventoryBudget | None = None,
    exclude_roots: frozenset[Path] = frozenset(),
    classification_base: Path | None = None,
    duplicate_units: _DuplicateUnits | None = None,
    track_scope: tuple[Path, tuple[int, int]] | None = None,
    expected_identity: tuple[int, int] | None = None,
) -> dict:
    """Audit a local folder without modifying its files."""
    try:
        base, identity = _verified_root(root)
        if expected_identity is not None and identity != expected_identity:
            raise ValueError("Library root changed.")
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "health_score": 0}
    limit = configured_max_files(max_files)
    budget = inventory_budget if inventory_budget is not None else _InventoryBudget()
    classification_base = classification_base or base
    track_base, track_identity = track_scope or (base, identity)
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
    by_platform_title: _DuplicateUnits = duplicate_units if duplicate_units is not None else {}

    pending = [base]
    parsers = {".cue": _parse_cue_lines, ".gdi": _parse_gdi_lines, ".m3u": _parse_m3u_lines}
    while pending:
        if not budget.directories or not budget.entries:
            truncated = True
            break
        budget.directories -= 1
        cur_dir = pending.pop()
        rel_dir = cur_dir.relative_to(classification_base)
        platform = rel_dir.parts[0].lower() if rel_dir.parts else "root"
        selected = []
        selected_count = 0
        descriptors = []
        children = []
        directory_ids: list[tuple[int, int]] = []
        selected_keys: set[_NamedEntry] = set()
        try:
            listing = (_scoped_scandir(base, cur_dir, identity)
                       if budget.scanned_entries is None else
                       _scoped_scandir(base, cur_dir, identity, directory_ids=directory_ids))
            with listing as entries:
                for entry in entries:
                    if not budget.entries:
                        truncated = True
                        break
                    budget.entries -= 1
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except (OSError, ValueError) as exc:
                        incomplete(exc)
                        continue
                    if _linked(info):
                        incomplete()
                    elif stat.S_ISDIR(info.st_mode):
                        if cur_dir / entry.name in exclude_roots:
                            continue  # This configured subroot has its own scan.
                        if len(children) + len(pending) < budget.directories:
                            children.append(cur_dir / entry.name)
                        else:
                            directory_limit_reached = True
                            incomplete()
                    elif stat.S_ISREG(info.st_mode):
                        # A named entry may be exposed through several mount views.
                        # Keep hard links at different names/directories distinct, and
                        # do not conflate a mounted replacement with the hidden file.
                        entry_key = None
                        counted = True
                        if budget.scanned_entries is not None and directory_ids and info.st_ino:
                            entry_key = (*directory_ids[0], entry.name, info.st_dev, info.st_ino)
                            counted = (entry_key not in budget.scanned_entries
                                       and entry_key not in selected_keys)
                        if counted:
                            if total_files + selected_count >= limit:
                                truncated = True
                                break
                            selected_count += 1
                            if entry_key is not None:
                                selected_keys.add(entry_key)
                        # Every view needs descriptor resolution and duplicate
                        # classification even when its inventory totals overlap.
                        selected.append((entry.name, info, entry_key, counted))
                        if Path(entry.name).suffix.lower() in parsers:
                            descriptors.append((entry.name, info, entry_key))
        except (OSError, ValueError) as exc:
            if cur_dir == base:
                return {"ok": False, "error": "Library folder could not be read.", "health_score": 0}
            incomplete(exc)
            continue
        if budget.scanned_entries is not None:
            budget.scanned_entries.update(selected_keys)
        pending.extend(sorted(children, reverse=True))

        owned_tracks = set()
        for name, info, entry_key in descriptors:
            path = cur_dir / name
            suffix = path.suffix.lower()
            allowance = min(_MAX_DESCRIPTOR_BYTES, budget.descriptor_bytes)
            if not allowance or info.st_size > allowance or not budget.references:
                incomplete()
                continue
            try:
                # A child scan reads the descriptor through its own pinned root,
                # but an enclosing configured library may contain referenced tracks.
                # Verify that both pins expose the same child and descriptor before
                # using the wider (still configured) scope.
                if track_base != base:
                    child = _scoped_stat(track_base, base, track_identity)
                    scoped = _scoped_stat(track_base, path, track_identity)
                    if (_linked(child) or (child.st_dev, child.st_ino) != identity
                            or _linked(scoped) or not os.path.samestat(scoped, info)):
                        raise ValueError("Descriptor scope changed.")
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
                target = _contained_track(track_base, cur_dir, ref, track_identity,
                                          missing=missing, budget=budget)
                if target is None:
                    if missing is None or len(missing) == before:
                        incomplete()
                    continue
                owned_tracks.add(target)
                if missing is None:
                    continue
                try:
                    target_info = _scoped_stat(track_base, target, track_identity)
                    if _linked(target_info):
                        incomplete()
                    elif not stat.S_ISREG(target_info.st_mode):
                        missing.append(ref)
                except (FileNotFoundError, NotADirectoryError):
                    missing.append(ref)
                except (OSError, ValueError) as exc:
                    incomplete(exc)
            if missing and info.st_size:
                finding = {"cue": str(path.relative_to(base)), "missing_tracks": missing}
                if entry_key is not None:
                    finding_key = (entry_key, tuple(missing))
                    finding["cue"] = str(path)
                    previous = budget.broken_cues_seen.get(finding_key)
                    if previous is not None:
                        previous["cue"] = min(previous["cue"], finding["cue"])
                        continue
                    budget.broken_cues_seen[finding_key] = finding
                broken_cues.append(finding)

        for fname, st, entry_key, counted in selected:
            fpath = cur_dir / fname
            size = int(st.st_size)
            if counted:
                total_files += 1
                total_bytes += size
            rel = str(fpath.relative_to(base))
            ext = fpath.suffix.lower()

            if size == 0:
                if counted:
                    empty_files.append(rel)
                continue

            if counted and ext in _COMPRESSIBLE_DISC_EXTS and size >= _MIN_COMPRESSIBLE_BYTES:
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
                        # Defer shared-entry grouping until all mount views have
                        # contributed their directory context. One physical
                        # directory gets one canonical observed unit shape.
                        if entry_key is not None and duplicate_units is not None:
                            directory_key = (classification_base, platform, entry_key[:2])
                            previous_dir = budget.classification_dirs.get(directory_key)
                            if previous_dir is None or _path_rank(rel_dir) < _path_rank(previous_dir):
                                budget.classification_dirs[directory_key] = rel_dir
                            classification_key = (classification_base, platform, dedup_key, entry_key)
                            previous = budget.classified_entries.get(classification_key)
                            if previous is None or _path_rank(fpath) < _path_rank(previous[0]):
                                budget.classified_entries[classification_key] = (fpath, size)
                            continue
                        _add_duplicate_unit(
                            by_platform_title, platform, dedup_key, rel_dir, fpath,
                            str(fpath) if duplicate_units is not None else rel, size,
                        )
        if truncated:
            break

    truncated = truncated or directory_limit_reached

    # Configured roots sharing a classification base are summarized together
    # after all their disjoint scan portions have contributed their game units.
    duplicate_groups, duplicate_group_count, duplicate_reclaim_bytes = (
        _duplicate_findings(by_platform_title) if duplicate_units is None else ([], 0, 0)
    )

    # Compute transparent 0-100 health score
    score = _health_score(len(broken_cues), len(empty_files), duplicate_group_count,
                          estimated_savings_bytes)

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
            "duplicate_groups": duplicate_group_count,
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

def scan_configured_libraries(
    roots: list[Path], *, max_files: int | None = None,
    on_walk_error: Callable[[OSError], None] | None = None,
    selection_errors: tuple[tuple[str, str], ...] = (),
) -> dict:
    """Scan distinct configured roots with one shared file and inventory budget."""
    limit = configured_max_files(max_files)
    budget = _InventoryBudget(scanned_entries=set())
    selected: dict[Path, tuple[int, int]] = {}
    coverage = [{"path": path, "ok": False, "coverage_complete": False,
                 "files_checked": None, "error": error}
                for path, error in selection_errors]
    seen: set[Path] = set()
    for root in roots:
        path = Path(root).absolute()
        if path in seen:
            continue
        seen.add(path)
        try:
            path, identity = _verified_root(path)
        except ValueError as exc:
            coverage.append({"path": str(path), "ok": False, "coverage_complete": False,
                             "files_checked": None, "error": str(exc)})
            continue
        if path in selected:
            continue
        selected[path] = identity

    results: list[tuple[Path, dict]] = []
    units_by_library: dict[Path, _DuplicateUnits] = {}
    total_files = 0
    truncated = False
    for root, identity in selected.items():
        if total_files >= limit or not budget.directories or not budget.entries:
            truncated = True
            coverage.append({"path": str(root), "ok": False, "coverage_complete": False,
                             "files_checked": None, "error": "Scan limit reached."})
            continue
        children = frozenset(other for other in selected if root in other.parents)
        classification_base = min((other for other in selected if other == root or other in root.parents),
                                  key=lambda other: len(other.parts))
        report = scan_library_health(root, max_files=limit - total_files,
                                     on_walk_error=on_walk_error, inventory_budget=budget,
                                     exclude_roots=children, classification_base=classification_base,
                                     duplicate_units=units_by_library.setdefault(classification_base, {}),
                                     track_scope=(classification_base, selected[classification_base]),
                                     expected_identity=identity)
        if not report["ok"]:
            coverage.append({"path": str(root), "ok": False, "coverage_complete": False,
                             "files_checked": None, "error": report["error"]})
            continue
        total_files += report["total_files"]
        truncated = truncated or report["truncated"]
        coverage.append({"path": str(root), "ok": True,
                         "coverage_complete": report["coverage_complete"],
                         "files_checked": report["total_files"]})
        results.append((root, report))

    if not results:
        return {"ok": False, "error": "No configured library folder could be scanned.",
                "roots": coverage, "coverage_complete": False, "truncated": truncated}
    summary = {key: sum(report["summary"][key] for _, report in results)
               for key in results[0][1]["summary"]}
    complete = all(row["coverage_complete"] for row in coverage)
    # Keep findings scoped to their own library and disambiguate relative paths.
    empty = []
    broken = []
    duplicates = []
    discs = []
    for root, report in results:
        empty.extend(str(root / path) for path in report["empty_files"][:200 - len(empty)])
        broken.extend({**row, "cue": str(root / row["cue"])}
                      for row in report["broken_cues"][:200 - len(broken)])
        discs.extend({**row, "path": str(root / row["path"])}
                     for row in report["compressible_discs"][:200 - len(discs)])
    _collect_classified_entries(budget, units_by_library)
    seen_groups: set[_DuplicateSignature] = set()
    for base in sorted(units_by_library):
        groups, count, reclaim = _duplicate_findings(units_by_library[base], seen_groups)
        summary["duplicate_groups"] += count
        summary["duplicate_reclaimable_bytes"] += reclaim
        duplicates.extend(groups[:200 - len(duplicates)])
    return {
        "ok": True, "root": str(results[0][0]), "roots": coverage,
        "health_score": _health_score(summary["broken_cues"], summary["empty_files"],
                                      summary["duplicate_groups"], summary["estimated_compression_savings_bytes"]),
        "total_files": total_files, "max_files": limit,
        "total_bytes": sum(report["total_bytes"] for _, report in results),
        "truncated": truncated, "coverage_complete": complete,
        "summary": summary, "empty_files": empty, "broken_cues": broken,
        "duplicate_groups": duplicates, "compressible_discs": discs,
    }
