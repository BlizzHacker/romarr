"""Library Doctor: automated ROM health diagnostics & storage savings analyzer.

Scans a local ROM directory (read-only, never modifies files) and produces a
0-100 health score with concrete, actionable diagnostics:
  - Broken CUE/GDI disc sets and M3U/M3U8 playlists
  - Zero-byte or suspiciously truncated files
  - Complete disc sets and standalone ISO images with CHD/RVZ savings estimates
  - Loose image files requiring format review before estimating savings
  - Duplicate base titles per platform (reclaimable 1G1R space)
"""

from __future__ import annotations

import os
import re
import stat
import struct
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import format_scan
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
_Member = _NamedEntry | Path


@dataclass(frozen=True)
class _ObservedFile:
    """One regular named entry admitted to the bounded inventory."""

    member: _Member
    info: os.stat_result


@dataclass
class _DescriptorClaim:
    """A pinned descriptor's observed references in one mounted view."""

    path: Path
    member: _Member
    tracks: dict[Path, os.stat_result]
    usable: bool


@dataclass
class _InventoryBudget:
    """Bound directory traversal and descriptor work across the full scan."""

    directories: int = _MAX_SCAN_DIRECTORIES
    entries: int = _MAX_SCAN_ENTRIES
    descriptor_bytes: int = _MAX_DESCRIPTOR_TOTAL_BYTES
    references: int = _MAX_DESCRIPTOR_REFERENCES
    scanned_entries: set[_NamedEntry] | None = None
    broken_entries_seen: dict[tuple[_NamedEntry, tuple[str, ...]], dict] = field(default_factory=dict)
    classification_dirs: dict[tuple[Path, str, tuple[int, int]], Path] = field(default_factory=dict)
    classified_entries: dict[tuple[Path, str, str, _Member], tuple[Path, int]] = field(default_factory=dict)
    observed_files: dict[Path, _ObservedFile] = field(default_factory=dict)
    descriptors: list[_DescriptorClaim] = field(default_factory=list)
    track_roots: dict[Path, tuple[int, int]] = field(default_factory=dict)
    ownership_incomplete: set[Path] = field(default_factory=set)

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
        lines = gdi_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return _parse_gdi_lines([line for line in lines if line.strip()])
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

# The Conversion planner accepts standalone ISO images and complete CUE/GDI
# sets, not loose BIN/IMG/MDF/NRG files. Its preview still decides the format.
_MIN_COMPRESSIBLE_BYTES = 10 * 1024 * 1024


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

    def __init__(self, entry, pins, descriptor, path):
        """Retain the listing location until the consumer inspects this entry."""
        self.name = entry.name
        self._entry = entry
        self._pins = pins
        self._location = (descriptor, path, entry.name)

    def stat(self, *, follow_symlinks):
        """Inspect the entry and complete missing identity without following links."""
        if follow_symlinks:
            raise ValueError("Library inventory must not follow links.")
        info = self._entry.stat(follow_symlinks=False)
        if stat.S_ISREG(info.st_mode) and not info.st_ino:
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
            yield (_ScopedEntry(entry, pins, descriptor, path)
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
                    or (opened.st_size, opened.st_mtime_ns) != (expected.st_size, expected.st_mtime_ns)
                    or opened.st_size > limit):
                raise ValueError("Descriptor changed since inventory")
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
            if (len(data) > limit or (after.st_size, after.st_mtime_ns)
                    != (opened.st_size, opened.st_mtime_ns)):
                raise ValueError("Descriptor changed during inventory")
            pins.validate()
            return data


_INTEGRITY_EXTS = frozenset({".nsp", ".nsz", ".xci", ".chd", ".7z", ".rar", ".zip"})
_METADATA_EXTS = frozenset({
    ".txt", ".nfo", ".xml", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".json",
    ".db", ".sqlite", ".srm", ".sav", ".state", ".cfg", ".ini", ".md", ".pdf",
})
_DISC_PLAYABILITY_PLATFORMS = frozenset({
    "psx", "ps2", "ps3", "psp", "dc", "saturn", "segacd", "neo-geo-cd", "3do",
    "ngc", "wii", "wiiu", "xbox", "xbox360", "turbografx-cd",
    "turbografx-16-slash-pc-engine-cd", "pc-fx", "amiga-cd32", "jaguar-cd",
})
_ARCHIVE_EXTS = frozenset({".7z", ".rar", ".zip"})
_NON_ARCADE_PACKED = frozenset({".7z", ".rar"})
_ARCADE_PLATFORMS = frozenset({"arcade", "mame", "fbneo", "neogeoaes", "neogeomvs"})
_SWITCH_NEEDS_CONV = frozenset({".nsz", ".xcz"})
_HEADER_PROBE_BYTES = 512


def _read_inventory_head(base: Path, path: Path, expected: os.stat_result,
                         identity: tuple[int, int], max_bytes: int = _HEADER_PROBE_BYTES) -> bytes:
    """Read only the leading bytes of an inventoried regular file safely."""
    with _PinnedLibrary(base, expected=identity) as pins:
        location = pins.parent(path.relative_to(base).as_posix())
        with pins.open(location) as stream:
            opened = os.fstat(stream.fileno())
            if (_linked(opened) or not os.path.samestat(opened, expected)
                    or (opened.st_size, opened.st_mtime_ns) != (expected.st_size, expected.st_mtime_ns)):
                raise ValueError("File changed since inventory")
            data = stream.read(max_bytes)
            pins.validate()
            return data


def _inspect_rom_header(ext: str, size: int, head: bytes) -> str | None:
    """Validate leading container magic and catch HTML/error stubs masquerading as ROMs."""
    low = head[:128].lstrip().lower()
    if low.startswith((b"<!doctype html", b"<html", b'{"error"', b"404 not found", b"403 forbidden")):
        return "HTML/error response saved instead of a ROM"
    if ext == ".nsp":
        if not head.startswith(b"PFS0"):
            return "Invalid NSP header (missing PFS0 magic)"
        if len(head) >= 16:
            num_files, str_len = struct.unpack_from("<II", head, 4)
            if num_files == 0 or num_files > 5000:
                return f"Corrupt NSP table ({num_files} entries)"
            if 16 + num_files * 24 + str_len > size:
                return "Truncated NSP header table"
    elif ext == ".nsz":
        if not head.startswith(b"PFS0"):
            return "Invalid NSZ header (missing PFS0 magic)"
    elif ext == ".xci":
        if len(head) < 0x104 or head[0x100:0x104] != b"HEAD":
            return "Invalid XCI header (missing HEAD magic)"
    elif ext == ".chd":
        if not head.startswith(b"MComprHD"):
            return "Invalid CHD header (missing MComprHD magic)"
    elif ext == ".7z":
        if not head.startswith(b"7z\xbc\xaf\x27\x1c"):
            return "Invalid 7z archive header"
    elif ext == ".rar":
        if not head.startswith((b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00")):
            return "Invalid RAR archive header"
    elif ext == ".zip":
        if not head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            return "Invalid ZIP archive header"
    return None


def _needs_conversion_reason(platform: str, ext: str) -> str | None:
    """Return a short reason when a ROM is stored in a format that needs extraction or conversion to play."""
    if platform == "switch":
        if ext in _SWITCH_NEEDS_CONV:
            return "Compressed Switch archive (decompress to .nsp/.xci for broad emulator support)"
        if ext in _ARCHIVE_EXTS:
            return "Archived Switch image (extract to .nsp/.xci)"
    elif platform in _DISC_PLAYABILITY_PLATFORMS:
        if ext in _ARCHIVE_EXTS:
            return "Archived disc image (extract or convert to .chd/.rvz/.iso to play)"
    elif platform not in _ARCADE_PLATFORMS and ext in _NON_ARCADE_PACKED:
        return "Packed archive (extract or re-zip for direct emulator playback)"
    return None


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


def _descriptor_target(base: Path, parent: Path, name: str, identity: tuple[int, int],
                       budget: _InventoryBudget, missing: list[str]) -> tuple[Path, os.stat_result] | None:
    """Resolve a reference through a verified library, never an unconfigured directory."""
    # The Conversion reader accepts Windows-style separators in portable
    # descriptors. Keep the same spelling convention without following links.
    normalized = name.replace("\\", "/")
    if os.name != "nt" and (normalized.startswith("//") or re.match(r"^[A-Za-z]:", normalized)):
        return None
    track = Path(normalized)
    destination = Path(os.path.abspath(parent / track))
    scope = base
    scope_id = identity
    reference = normalized
    if not destination.is_relative_to(base):
        # Crossing a configured-root boundary is only safe for an absolute path
        # or leading parent components. Never collapse a linked intermediate
        # component (for example link/../track.bin) into an accepted destination.
        parts = track.parts
        if not track.anchor:
            first = 0
            while first < len(parts) and parts[first] == "..":
                first += 1
            parts = parts[first:]
        if ".." in parts or (track.anchor and not track.is_absolute()):
            return None
        matched = next((ancestor for ancestor in destination.parents if ancestor in budget.track_roots), None)
        if matched is None:
            return None
        scope = matched
        scope_id = budget.track_roots[scope]
        reference = str(destination)
    target = _contained_track(scope, parent, reference, scope_id, missing=missing, budget=budget)
    if target is None:
        return None
    try:
        info = _scoped_stat(scope, target, scope_id)
        if _linked(info):
            return None
        if not stat.S_ISREG(info.st_mode):
            missing.append(name)
            return None
        return target, info
    except (FileNotFoundError, NotADirectoryError):
        missing.append(name)
    except (OSError, ValueError):
        pass
    return None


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
    members: set[_Member] = field(default_factory=set)


_DuplicateUnits = dict[tuple[str, str], dict[str, _DuplicateUnit]]
_DuplicateSignature = tuple[str, str, frozenset[frozenset[_Member]]]


def _path_rank(path: Path) -> tuple[int, str]:
    """Prefer the shallowest observed spelling, then a stable lexical tie-break."""
    return len(path.parts), str(path)


def _add_duplicate_unit(
    groups: _DuplicateUnits, platform: str, title: str, relative_dir: Path,
    member: _Member, representative: str, size: int,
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
    owned: set[_Member], *, absolute: bool = True,
) -> None:
    """Group shared members once using the canonical observed physical directory."""
    for (library, platform, title, member), (path, size) in sorted(
            budget.classified_entries.items(), key=lambda item: str(item[1][0])):
        if member in owned:
            continue
        directory = (path.parent.relative_to(library) if isinstance(member, Path)
                     else budget.classification_dirs[(library, platform, member[:2])])
        _add_duplicate_unit(
            units_by_library[library], platform, title, directory, member,
            str(path if absolute else path.relative_to(library)), size,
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


def _conversion_shape(suffix: str, lines: list[str], refs: list[str], size: int) -> bool:
    """Check whether a descriptor has the safe local shape Conversion accepts."""
    if size > format_scan.MAX_SHEET_BYTES or suffix not in (".cue", ".gdi"):
        return False
    for ref in refs:
        normalized = ref.replace("\\", "/").strip()
        if (normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized)
                or ".." in PurePosixPath(normalized).parts):
            return False
    if suffix == ".cue":
        return sum(bool(format_scan._CUE_FILE.match(line)) for line in lines) == len(refs)
    return all(format_scan._GDI_TRACK.match(line) for line in lines[1:] if line.strip())


def _same_observation(first: os.stat_result, second: os.stat_result) -> bool:
    """Require the same file identity and metadata in descriptor checks and inventory."""
    return (os.path.samestat(first, second)
            and (first.st_size, first.st_mtime_ns, first.st_nlink)
            == (second.st_size, second.st_mtime_ns, second.st_nlink))


def _consistent_observations(budget: _InventoryBudget) -> bool:
    """Reject a named entry whose identity or metadata differs across mount views."""
    if budget.scanned_entries is None:
        return True
    first: dict[_Member, tuple[Path, os.stat_result]] = {}
    for path, observed in budget.observed_files.items():
        previous_path, previous = first.setdefault(observed.member, (path, observed.info))
        if not _same_observation(previous, observed.info):
            budget.ownership_incomplete.update((previous_path, path))
    return not budget.ownership_incomplete


def _disc_ownership(budget: _InventoryBudget) -> tuple[set[_Member], dict, list[dict], list[dict], bool]:
    """Resolve ownership after all roots, and count each unambiguous disc only once."""
    owned: set[_Member] = set()
    disc_tracks: set[_Member] = set()
    owners: dict[_Member, set[_Member]] = {}
    views: dict[_Member, list[tuple[Path, frozenset[_Member], bool]]] = {}
    sizes: dict[_Member, int] = {}
    complete = True
    for claim in budget.descriptors:
        members: set[_Member] = set()
        is_disc = claim.path.suffix.lower() in (".cue", ".gdi")
        usable = claim.usable
        for path, snapshot in claim.tracks.items():
            observed = budget.observed_files.get(path)
            if observed is None or not _same_observation(snapshot, observed.info):
                complete = False
                budget.ownership_incomplete.add(claim.path)
                usable = False
                continue
            member = observed.member
            members.add(member)
            owned.add(member)
            if is_disc:
                disc_tracks.add(member)
                owners.setdefault(member, set()).add(claim.member)
                sizes.setdefault(member, int(observed.info.st_size))
                if (path.suffix.lower() not in {".bin", ".img", ".iso", ".mdf", ".nrg", ".wav", ".raw"}
                        or not observed.info.st_size or observed.info.st_nlink > 1):
                    usable = False
        if is_disc:
            views.setdefault(claim.member, []).append((claim.path, frozenset(members), usable))
    counts = {"compressible_disc_count": 0, "compressible_bytes": 0,
              "estimated_compression_savings_bytes": 0, "compression_review_file_count": 0}
    examples: list[dict] = []
    review_files: list[dict] = []

    def add(path: Path, size: int, fmt: str, ratio: float) -> None:
        """Record a bounded example and the full estimated totals."""
        if size < _MIN_COMPRESSIBLE_BYTES:
            return
        saved = int(size * ratio)
        counts["compressible_disc_count"] += 1
        counts["compressible_bytes"] += size
        counts["estimated_compression_savings_bytes"] += saved
        if len(examples) < 200:
            examples.append({"path": str(path), "size_bytes": size,
                             "recommended_format": fmt, "estimated_savings_bytes": saved})

    # Complete mount views must agree. A broken view can lack tracks without
    # hiding a complete compatible view, but cannot nominate another candidate.
    # Shared tracks across distinct descriptors have ambiguous independent savings.
    for alternatives in sorted(views.values(), key=lambda rows: min(_path_rank(row[0]) for row in rows)):
        valid_views = [view for view in alternatives if view[2] and view[1]]
        if not valid_views:
            continue
        path, members, _ = min(valid_views, key=lambda row: _path_rank(row[0]))
        if (any(other != members for _, other, _ in valid_views)
                or any(not other.issubset(members) for _, other, _ in alternatives)
                or any(len(owners[member]) != 1 for member in members)):
            continue
        add(path, sum(sizes[member] for member in members), "CHD", 0.50)

    seen: set[_Member] = set()
    for path, observed in sorted(budget.observed_files.items(), key=lambda row: _path_rank(row[0])):
        member = observed.member
        ext = path.suffix.lower()
        if ext not in {".iso", ".bin", ".img", ".mdf", ".nrg"} or member in seen or member in disc_tracks:
            continue
        size = int(observed.info.st_size)
        seen.add(member)
        if ext == ".iso":
            if observed.info.st_nlink <= 1 and not path.name.lower().endswith(".nkit.iso"):
                add(path, size, "CHD / RVZ", 0.45)
        elif size >= _MIN_COMPRESSIBLE_BYTES:
            # A filename is not evidence of disc geometry or conversion
            # compatibility. Show these files separately from savings estimates.
            counts["compression_review_file_count"] += 1
            if len(review_files) < 200:
                review_files.append({"path": str(path), "size_bytes": size})
    return owned, counts, examples, review_files, complete


def _complete_estimates(
    budget: _InventoryBudget, units_by_library: dict[Path, _DuplicateUnits],
    complete: bool, *, relative_to: Path | None = None,
) -> tuple[dict, list[dict], list[dict], list[dict], bool]:
    """Publish savings and format review only after complete descriptor inventory."""
    unknown = dict.fromkeys(("duplicate_groups", "duplicate_reclaimable_bytes",
                             "compressible_disc_count", "compressible_bytes",
                             "estimated_compression_savings_bytes", "compression_review_file_count"))
    if not complete or not _consistent_observations(budget):
        return unknown, [], [], [], False
    owned, summary, discs, review_files, ownership_complete = _disc_ownership(budget)
    if not ownership_complete:
        return unknown, [], [], [], False
    summary.update(duplicate_groups=0, duplicate_reclaimable_bytes=0)
    duplicates: list[dict] = []
    _collect_classified_entries(budget, units_by_library, owned, absolute=relative_to is None)
    seen: set[_DuplicateSignature] = set()
    for base in sorted(units_by_library):
        groups, count, reclaim = _duplicate_findings(units_by_library[base], seen)
        summary["duplicate_groups"] += count
        summary["duplicate_reclaimable_bytes"] += reclaim
        duplicates.extend(groups[:200 - len(duplicates)])
    if relative_to is not None:
        for row in discs + review_files:
            row["path"] = str(Path(row["path"]).relative_to(relative_to))
    return summary, duplicates, discs, review_files, True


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
    budget.track_roots.setdefault(track_base, track_identity)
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
    broken_descriptors: list[dict] = []
    corrupt_files: list[dict] = []
    needs_conversion_files: list[dict] = []
    playable_files = 0
    needs_conversion_count = 0
    corrupt_count = 0
    # (platform, dedup_key) -> {unit_key: (representative_rel, total_size)}
    # Files inside the same nested game folder share one unit_key so multi-file
    # game folders (e.g. .a0/.20 cartridge blocks or multi-track .bin discs)
    # are never flagged as duplicates of each other.
    by_platform_title: _DuplicateUnits = duplicate_units if duplicate_units is not None else {}

    pending = [base]
    parsers = {".cue": _parse_cue_lines, ".gdi": _parse_gdi_lines}
    parsers.update(dict.fromkeys(format_scan._PLAYLISTS, _parse_m3u_lines))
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
            try:
                lines = data.decode("utf-8-sig").splitlines()
            except UnicodeDecodeError:
                incomplete()
                continue
            if suffix == ".gdi":
                # Match Conversion: blank lines do not consume the track-count header.
                lines = [line for line in lines if line.strip()]
            refs = parsers[suffix](lines, stop_after=budget.references + 1)
            if len(refs) > budget.references:
                budget.references = 0
                incomplete()
                continue
            budget.references -= len(refs)
            # Unparsed reference declarations must not be treated as independent
            # tracks. A valid GDI also declares its complete track count.
            if suffix == ".gdi":
                expected = lines[0].strip() if lines else ""
                well_formed = (expected.isdecimal() and expected.lstrip("0") == str(len(refs))
                               and len(refs) == sum(bool(line.strip()) for line in lines[1:]))
            elif suffix == ".cue":
                well_formed = len(refs) == sum(bool(re.match(r"^\s*FILE(?:\s|$)", line, re.I))
                                               for line in lines)
            else:
                well_formed = True
            if not refs or not well_formed:
                incomplete()
            missing: list[str] = []
            tracks: dict[Path, os.stat_result] = {}
            usable = bool(refs) and well_formed and _conversion_shape(suffix, lines, refs, len(data))
            for ref in refs:
                before = len(missing)
                resolved = _descriptor_target(track_base, cur_dir, ref, track_identity, budget, missing)
                if resolved is None:
                    usable = False
                    if len(missing) == before or suffix in format_scan._PLAYLISTS:
                        incomplete()
                    continue
                target, target_info = resolved
                tracks[target] = target_info
            budget.descriptors.append(_DescriptorClaim(path, entry_key or path, tracks, usable))
            if missing and info.st_size:
                # Preserve the legacy CUE-only field; GDI and playlist issues
                # use a separate list with the same missing-track information.
                path_key = "cue" if suffix == ".cue" else "descriptor"
                finding = {path_key: str(path.relative_to(base)), "missing_tracks": missing}
                if entry_key is not None:
                    finding_key = (entry_key, tuple(missing))
                    finding[path_key] = str(path)
                    previous = budget.broken_entries_seen.get(finding_key)
                    if previous is not None:
                        previous[path_key] = min(previous[path_key], finding[path_key])
                        continue
                    budget.broken_entries_seen[finding_key] = finding
                (broken_cues if suffix == ".cue" else broken_descriptors).append(finding)

        for fname, st, entry_key, counted in selected:
            fpath = cur_dir / fname
            size = int(st.st_size)
            if counted:
                total_files += 1
                total_bytes += size
            rel = str(fpath.relative_to(base))
            ext = fpath.suffix.lower()
            member = entry_key or fpath
            budget.observed_files[fpath] = _ObservedFile(member, st)

            if size == 0:
                if counted:
                    empty_files.append(rel)
                continue

            if counted and ext not in parsers and ext not in _METADATA_EXTS:
                bad_reason: str | None = None
                if ext in _INTEGRITY_EXTS:
                    try:
                        head = _read_inventory_head(base, fpath, st, identity)
                        bad_reason = _inspect_rom_header(ext, size, head)
                    except (OSError, ValueError):
                        bad_reason = None
                if bad_reason:
                    corrupt_count += 1
                    if len(corrupt_files) < 200:
                        corrupt_files.append({
                            "path": rel,
                            "platform": platform,
                            "size_bytes": size,
                            "reason": bad_reason,
                        })
                else:
                    conv_reason = _needs_conversion_reason(platform, ext)
                    if conv_reason:
                        needs_conversion_count += 1
                        if len(needs_conversion_files) < 200:
                            needs_conversion_files.append({
                                "path": rel,
                                "platform": platform,
                                "size_bytes": size,
                                "reason": conv_reason,
                            })
                    else:
                        playable_files += 1

            if ext not in parsers and ext not in (".txt", ".nfo", ".xml", ".png", ".jpg", ".jpeg", ".webp", ".json"):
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
                        # Classification is deferred until every descriptor in every
                        # admitted root has supplied its ownership information.
                        if entry_key is not None:
                            directory_key = (classification_base, platform, entry_key[:2])
                            previous_dir = budget.classification_dirs.get(directory_key)
                            if previous_dir is None or _path_rank(rel_dir) < _path_rank(previous_dir):
                                budget.classification_dirs[directory_key] = rel_dir
                        classification_key = (classification_base, platform, dedup_key, member)
                        previous = budget.classified_entries.get(classification_key)
                        if previous is None or _path_rank(fpath) < _path_rank(previous[0]):
                            budget.classified_entries[classification_key] = (fpath, size)
        if truncated:
            break

    truncated = truncated or directory_limit_reached

    # Configured roots finalize together after all their scans have completed.
    complete = not (truncated or partial)
    estimates = {"duplicate_groups": 0, "duplicate_reclaimable_bytes": 0,
                 "compressible_disc_count": 0, "compressible_bytes": 0,
                 "estimated_compression_savings_bytes": 0, "compression_review_file_count": 0}
    duplicate_groups: list[dict] = []
    compressible_files: list[dict] = []
    review_files: list[dict] = []
    if duplicate_units is None:
        estimates, duplicate_groups, compressible_files, review_files, complete = _complete_estimates(
            budget, {classification_base: by_platform_title}, complete, relative_to=base)

    score = _health_score(len(broken_cues) + len(broken_descriptors), len(empty_files), estimates["duplicate_groups"] or 0,
                          estimates["estimated_compression_savings_bytes"] or 0)

    return {
        "ok": True,
        "root": str(base),
        "health_score": score,
        "total_files": total_files,
        "max_files": limit,
        "total_bytes": total_bytes,
        "truncated": truncated,
        "coverage_complete": complete,
        "summary": {
            "broken_cues": len(broken_cues),
            "broken_descriptors": len(broken_descriptors),
            "empty_files": len(empty_files),
            "corrupt_files": corrupt_count,
            "playable_files": playable_files,
            "needs_conversion_files": needs_conversion_count,
            **estimates,
        },
        "broken_cues": broken_cues[:200],
        "broken_descriptors": broken_descriptors[:200],
        "empty_files": empty_files[:200],
        "corrupt_files": corrupt_files[:200],
        "needs_conversion_files": needs_conversion_files[:200],
        "duplicate_groups": duplicate_groups,
        "compressible_discs": compressible_files,
        "compression_review_files": review_files,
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

    budget.track_roots = selected.copy()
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
    other_broken = []
    corrupt = []
    needs_conv = []
    for root, report in results:
        empty.extend(str(root / path) for path in report["empty_files"][:200 - len(empty)])
        broken.extend({**row, "cue": str(root / row["cue"])}
                      for row in report["broken_cues"][:200 - len(broken)])
        other_broken.extend({**row, "descriptor": str(root / row["descriptor"])}
                            for row in report["broken_descriptors"][:200 - len(other_broken)])
        corrupt.extend({**row, "path": str(root / row["path"])}
                       for row in report.get("corrupt_files", [])[:200 - len(corrupt)])
        needs_conv.extend({**row, "path": str(root / row["path"])}
                          for row in report.get("needs_conversion_files", [])[:200 - len(needs_conv)])
    estimates, duplicates, discs, review_files, complete = _complete_estimates(budget, units_by_library, complete)
    summary.update(estimates)
    incomplete_roots = {next((root for root in path.parents if root in selected), None)
                        for path in budget.ownership_incomplete}
    for row in coverage:
        if row["ok"] and Path(row["path"]) in incomplete_roots:
            row["coverage_complete"] = False
    return {
        "ok": True, "root": str(results[0][0]), "roots": coverage,
        "health_score": _health_score(summary["broken_cues"] + summary["broken_descriptors"], summary["empty_files"],
                                      summary["duplicate_groups"] or 0, summary["estimated_compression_savings_bytes"] or 0),
        "total_files": total_files, "max_files": limit,
        "total_bytes": sum(report["total_bytes"] for _, report in results),
        "truncated": truncated, "coverage_complete": complete,
        "summary": summary, "empty_files": empty, "broken_cues": broken,
        "broken_descriptors": other_broken, "corrupt_files": corrupt,
        "needs_conversion_files": needs_conv, "duplicate_groups": duplicates, "compressible_discs": discs,
        "compression_review_files": review_files,
    }
