"""Reading a library folder the way a conversion has to: as sets, not files.

A game on disc is rarely one file. A cue sheet names the `.bin` tracks it
describes; a Dreamcast `.gdi` names its track files; a multi-disc game is
several of those tied together by an `.m3u` playlist; and a LibCrypt game
carries an `.sbi` that its player needs beside the image. Converting "the
file" and leaving the rest produces an image that looks right and does not
boot, or deletes the track files a cue sheet still points at.

This module only *reads*. It opens no file for writing, makes no network
call, and follows no symlink out of the folder it was given. What it returns
is the input to `format_plan`: source units (with their track files and
companions), playlists, and multi-disc sets.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath

from . import platforms
from .compressatorium import ROMZ_ROM_SUFFIXES
from .decompress_local import STAGING_PREFIX
from .format_catalog import COMPRESSED_FAMILY

#: A cue sheet, gdi or playlist larger than this is not one.
MAX_SHEET_BYTES = 1024 * 1024

KIND_CUE = "cue"
KIND_GDI = "gdi"
KIND_ISO = "iso"
KIND_RAW_CD = "raw-cd"
KIND_SWITCH = "switch"
KIND_3DS = "n3ds"
KIND_WUD = "wud"
KIND_CARTRIDGE = "cartridge"
KIND_COMPRESSED = "compressed"
KIND_UNSUPPORTED = "unsupported"

_DISC_MARKER = re.compile(
    r"\s*[(\[]\s*(?:disc|disk|cd)\s*(\d+)(?:\s*(?:of|/)\s*(\d+))?\s*[)\]]",
    re.IGNORECASE)
_CUE_FILE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))\s+(\w+)', re.IGNORECASE)
_CUE_TRACK = re.compile(r"^\s*TRACK\s+(\d+)\s+(\S+)", re.IGNORECASE)
_GDI_TRACK = re.compile(
    r'^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(?:"([^"]+)"|(\S+))\s+(\d+)')
_DRIVE_LETTER = re.compile(r"^[A-Za-z]:")

_UNSUPPORTED_IMAGES: dict[str, str] = {
    ".ccd": "CloneCD image (.ccd/.img/.sub): chdman cannot read it; convert it to bin/cue first",
    ".mds": "Alcohol 120% image (.mds/.mdf): chdman cannot read it; convert it to bin/cue first",
    ".cdi": "DiscJuggler image: chdman cannot read it; convert it to bin/cue or gdi first",
    ".nrg": "Nero image: Compressatorium does not accept it; convert it to bin/cue first",
    ".ciso": "CISO image: Compressatorium has no CISO mode; restore it to an ISO first",
    ".gcm": "GameCube .gcm: Compressatorium's dolphin tool takes .iso; rename it if it is a plain disc image",
}
_CONSUMED_BY = {".ccd": (".img", ".sub"), ".mds": (".mdf",)}

_ROLES: dict[str, tuple[str, ...]] = {
    "libcrypt": (".sbi", ".lsd"),
    "save": (".srm", ".sav", ".mcr", ".mcd", ".mc", ".dsv", ".sv", ".eep", ".fla"),
    "patch": (".ips", ".bps", ".ups", ".xdelta", ".ppf", ".rup", ".aps", ".ebp", ".vcdiff"),
    "cheat": (".cht", ".pnach"),
    "art": (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"),
    "info": (".nfo", ".txt", ".diz", ".md", ".pdf", ".xml", ".dat", ".ini"),
}
_PLAYLISTS = (".m3u", ".m3u8")

# Bare raw data tracks are not discs with a known table of contents. A probe
# can identify a narrow, plausible single-data-track shape, never reconstruct
# missing track metadata or prove the original disc layout.
RAW_CD_SUFFIXES = frozenset({".bin", ".img", ".mdf"})
RAW_CD_SIDECARS = frozenset({".cue", ".gdi", ".ccd", ".mds", ".sub", ".toc"})
RAW_SECTOR_BYTES = 2352
_CD_SYNC = b"\x00" + b"\xff" * 10 + b"\x00"
_MAX_RAW_SECTORS = 80 * 60 * 75


@dataclass(frozen=True)
class Companion:
    """A file that belongs beside a game but is not what gets converted."""

    path: Path
    role: str          # libcrypt | save | patch | cheat | art | info | other


@dataclass
class SourceUnit:
    """One thing to convert: a file, or a sheet with its track files."""

    primary: Path
    kind: str
    payload: list[Path] = field(default_factory=list)   # primary first
    companions: list[Companion] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    track_modes: tuple[str, ...] = ()
    family: str = ""            # for a compressed source: chd, rvz, ...
    title: str = ""
    disc: int | None = None
    disc_total: int | None = None
    playlist: Path | None = None
    unsupported: str = ""

    @cached_property
    def bytes(self) -> int:
        total = 0
        for path in self.payload:
            try:
                total += path.stat().st_size
            except OSError:
                pass
        return total


@dataclass
class PlaylistEntry:
    raw: str
    path: Path | None
    problem: str = ""


@dataclass
class Playlist:
    path: Path
    entries: list[PlaylistEntry] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass
class DiscSet:
    """A multi-disc game: its discs in order, its playlist, what is wrong."""

    title: str
    discs: list[SourceUnit] = field(default_factory=list)
    declared_total: int | None = None
    playlist: Playlist | None = None
    problems: list[str] = field(default_factory=list)


@dataclass
class ScanResult:
    root: Path
    units: list[SourceUnit] = field(default_factory=list)
    playlists: list[Playlist] = field(default_factory=list)
    sets: list[DiscSet] = field(default_factory=list)


# ------------------------------------------------------------- helpers --

def _read_sheet(path: Path) -> tuple[str, str]:
    """(text, problem) for a small text sheet."""
    try:
        if path.stat().st_size > MAX_SHEET_BYTES:
            return "", f"{path.name} is too large to be a sheet"
        return path.read_bytes().decode("utf-8-sig", errors="replace"), ""
    except OSError as exc:
        return "", f"{path.name} cannot be read: {exc.strerror or exc}"


def _member(base: Path, raw: str) -> tuple[Path | None, str]:
    """A path a sheet names, kept inside `base`, or why not."""
    name = raw.replace("\\", "/").strip()
    if not name:
        return None, "an empty file name"
    if name.startswith("/") or _DRIVE_LETTER.match(name):
        return None, f"{raw!r} is an absolute path"
    parts = PurePosixPath(name).parts
    if ".." in parts:
        return None, f"{raw!r} climbs out of its folder"
    path = base.joinpath(*parts)
    try:
        if not path.resolve().is_relative_to(base.resolve()):
            return None, f"{raw!r} resolves outside its folder"
    except OSError:
        return None, f"{raw!r} cannot be resolved"
    return path, ""


def disc_info(stem: str) -> tuple[str, int | None, int | None]:
    """`Game (Disc 2 of 3)` -> ("Game", 2, 3)."""
    match = _DISC_MARKER.search(stem)
    if not match:
        return stem.strip(), None, None
    title = (stem[:match.start()] + stem[match.end():]).strip()
    total = int(match.group(2)) if match.group(2) else None
    return title or stem.strip(), int(match.group(1)), total


def _role(path: Path) -> str:
    suffix = path.suffix.lower()
    for role, suffixes in _ROLES.items():
        if suffix in suffixes:
            return role
    if re.fullmatch(r"\.(state\d*|sta|ss\d)", suffix):
        return "save"
    return "other"


def _walk(root: Path) -> list[Path]:
    """Every regular, non-symlink file under `root`, skipping hidden folders."""
    found: list[Path] = []
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                         and not d.startswith(STAGING_PREFIX))
        for name in sorted(names):
            if name.startswith("."):
                continue
            path = Path(folder) / name
            if path.is_symlink() or not path.is_file():
                continue
            found.append(path)
    return found


def infer_platform(path: Path, root: Path, explicit: str = "") -> str:
    """The platform slug for `path`: the operator's word, a folder, or the file.

    A folder named for a platform wins over the extension, because `.cue` and
    `.iso` belong to a dozen systems. A file is only judged by its extension
    when nothing else says, and only when exactly one platform claims it.
    """
    if explicit:
        found = platforms.resolve(explicit)
        return found.slug if found else ""
    try:
        parts = list(path.relative_to(root).parent.parts)
    except ValueError:
        parts = []
    for part in [root.name, *parts][::-1]:
        found = platforms.resolve(part)
        if found:
            return found.slug
    suffix = path.suffix.lower()
    claims = {p.slug for p in platforms.PLATFORMS if suffix in p.extensions}
    return next(iter(claims)) if len(claims) == 1 else ""


def _bcd(number: int) -> int:
    """Pack an address component into the sector's binary-coded decimal."""
    return (number // 10) << 4 | (number % 10)


def raw_sector_matches(sector: bytes, index: int, mode: str) -> bool:
    """A full raw sector with the requested data mode and contiguous MSF."""
    minute, remain = divmod(index + 150, 60 * 75)
    second, frame = divmod(remain, 75)
    if mode not in ("MODE1/2352", "MODE2/2352") or not 0 <= index < _MAX_RAW_SECTORS:
        return False
    mode_byte = 1 if mode == "MODE1/2352" else 2
    if (len(sector) != RAW_SECTOR_BYTES or sector[:12] != _CD_SYNC
            or sector[12:16] != bytes((_bcd(minute), _bcd(second),
                                       _bcd(frame), mode_byte))):
        return False
    # XA Mode 2 repeats its subheader. It may contain Form 1 or Form 2 data.
    return mode_byte == 1 or sector[16:20] == sector[20:24]


def raw_cd_track_mode(suffix: str, size: int,
                      read_at: Callable[[int, int], bytes]) -> str | None:
    """Bounded probe for a raw data CD, not an inference of its missing TOC."""
    sectors, remainder = divmod(size, RAW_SECTOR_BYTES)
    if (suffix.lower() not in RAW_CD_SUFFIXES or remainder
            or not 18 <= sectors <= _MAX_RAW_SECTORS):
        return None
    first = read_at(0, RAW_SECTOR_BYTES)
    if len(first) != RAW_SECTOR_BYTES or first[15] not in (1, 2):
        return None
    mode = f"MODE{first[15]}/2352"
    last = read_at((sectors - 1) * RAW_SECTOR_BYTES, RAW_SECTOR_BYTES)
    if not raw_sector_matches(first, 0, mode) or not raw_sector_matches(last, sectors - 1, mode):
        return None
    data_offset = 16 if first[15] == 1 else 24
    primary = False
    # Read at most 32 volume descriptors. An ISO9660 data volume must describe
    # the whole file, not merely a data track followed by undisclosed audio.
    for index in range(16, min(sectors, 48)):
        sector = read_at(index * RAW_SECTOR_BYTES, RAW_SECTOR_BYTES)
        if not raw_sector_matches(sector, index, mode):
            return None
        if first[15] == 2 and sector[18] & 0x20:  # XA Form 2 is not a 2048-byte descriptor
            return None
        data = sector[data_offset:data_offset + 2048]
        if data[1:7] != b"CD001\x01":
            return None
        if data[0] == 1:
            if (primary or int.from_bytes(data[80:84], "little") != sectors
                    or int.from_bytes(data[84:88], "big") != sectors
                    or int.from_bytes(data[128:130], "little") != 2048
                    or int.from_bytes(data[130:132], "big") != 2048):
                return None
            primary = True
        elif data[0] == 255:
            return mode if primary else None
        elif data[0] not in (0, 2, 3):
            return None
    return None


def _raw_sidecars(folder: Path) -> set[str]:
    """Names whose images have sheet or subchannel metadata, even a symlink."""
    return {p.stem.casefold() for p in folder.iterdir()
            if p.suffix.lower() in RAW_CD_SIDECARS}


def raw_cd_sidecar(path: Path) -> bool:
    """Never treat a sheet-dependent or subchannel image as a loose track."""
    return path.stem.casefold() in _raw_sidecars(path.parent)


def open_raw_cd(path: Path):
    """Open a regular non-symlink file, checking the opened identity."""
    if path.is_symlink() or not path.is_file():
        raise OSError("raw CD image is not a regular file")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0)
                         | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        st = os.fstat(descriptor)
        named = path.lstat()
        if (not stat.S_ISREG(st.st_mode) or not stat.S_ISREG(named.st_mode)
                or not os.path.samestat(st, named)):
            raise OSError("raw CD image changed or is not a regular file")
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def _raw_cd_unit(path: Path, sidecar: bool) -> SourceUnit:
    """Recognise a plausible raw data track, or explain why it needs a sheet."""
    mode = None
    try:
        if not sidecar:
            with open_raw_cd(path) as source:
                def read_at(offset, length):
                    source.seek(offset)
                    return source.read(length)
                mode = raw_cd_track_mode(path.suffix, os.fstat(source.fileno()).st_size, read_at)
    except OSError:
        pass
    if mode:
        return SourceUnit(path, KIND_RAW_CD, [path], track_modes=(mode,))
    return SourceUnit(path, KIND_UNSUPPORTED, [path],
                      unsupported="a raw image without a supported single-data-track layout; "
                                  "a cue sheet or original image descriptor is required")


# -------------------------------------------------------------- sheets --

def _cue_unit(path: Path) -> tuple[SourceUnit, set[Path]]:
    unit = SourceUnit(path, KIND_CUE, [path])
    text, problem = _read_sheet(path)
    if problem:
        unit.problems.append(problem)
        return unit, set()
    modes: list[str] = []
    tracks: set[Path] = set()
    for line in text.splitlines():
        file_match = _CUE_FILE.match(line)
        if file_match:
            raw = file_match.group(1) or file_match.group(2)
            target, bad = _member(path.parent, raw)
            if bad:
                unit.problems.append(f"{path.name}: {bad}")
            elif target is None or not target.is_file():
                unit.problems.append(f"{path.name} names {raw!r}, which is not there")
            elif target not in tracks:
                tracks.add(target)
                unit.payload.append(target)
            continue
        track_match = _CUE_TRACK.match(line)
        if track_match:
            modes.append(track_match.group(2).upper())
    unit.track_modes = tuple(modes)
    if not tracks and not unit.problems:
        unit.problems.append(f"{path.name} names no track files")
    return unit, tracks


def _gdi_unit(path: Path) -> tuple[SourceUnit, set[Path]]:
    unit = SourceUnit(path, KIND_GDI, [path])
    text, problem = _read_sheet(path)
    if problem:
        unit.problems.append(problem)
        return unit, set()
    tracks: set[Path] = set()
    lines = [line for line in text.splitlines() if line.strip()]
    for line in lines[1:]:
        match = _GDI_TRACK.match(line)
        if not match:
            unit.problems.append(f"{path.name}: cannot read the line {line.strip()!r}")
            continue
        raw = match.group(5) or match.group(6)
        target, bad = _member(path.parent, raw)
        if bad:
            unit.problems.append(f"{path.name}: {bad}")
        elif target is None or not target.is_file():
            unit.problems.append(f"{path.name} names {raw!r}, which is not there")
        elif target not in tracks:
            tracks.add(target)
            unit.payload.append(target)
    if not tracks and not unit.problems:
        unit.problems.append(f"{path.name} names no track files")
    return unit, tracks


def _playlist(path: Path) -> Playlist:
    playlist = Playlist(path)
    text, problem = _read_sheet(path)
    if problem:
        playlist.problems.append(problem)
        return playlist
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        target, bad = _member(path.parent, raw)
        if bad:
            playlist.entries.append(PlaylistEntry(raw, None, bad))
            playlist.problems.append(f"{path.name}: {bad}")
        elif target is None or not target.is_file():
            playlist.entries.append(PlaylistEntry(raw, target, "missing"))
            playlist.problems.append(f"{path.name} lists {raw!r}, which is not there")
        else:
            playlist.entries.append(PlaylistEntry(raw, target))
    return playlist


# ----------------------------------------------------------------- scan --

def _classify(path: Path) -> SourceUnit | None:
    """The unit a standalone file makes, or None when it is not a source."""
    name = path.name.lower()
    suffix = path.suffix.lower()
    if name.endswith((".nkit.iso", ".nkit.gcz")):
        return SourceUnit(path, KIND_COMPRESSED, [path], family="nkit")
    if suffix in COMPRESSED_FAMILY:
        family = COMPRESSED_FAMILY[suffix]
        return SourceUnit(path, KIND_COMPRESSED, [path], family=family)
    if suffix == ".iso":
        return SourceUnit(path, KIND_ISO, [path])
    if suffix in (".nsp", ".xci"):
        return SourceUnit(path, KIND_SWITCH, [path])
    if suffix in (".cci", ".3ds", ".cia", ".cxi", ".3dsx"):
        return SourceUnit(path, KIND_3DS, [path])
    if suffix == ".wud":
        return SourceUnit(path, KIND_WUD, [path])
    if suffix in ROMZ_ROM_SUFFIXES:
        return SourceUnit(path, KIND_CARTRIDGE, [path])
    if suffix in _UNSUPPORTED_IMAGES:
        unit = SourceUnit(path, KIND_UNSUPPORTED, [path],
                          unsupported=_UNSUPPORTED_IMAGES[suffix])
        for extra in _CONSUMED_BY.get(suffix, ()):
            sibling = path.with_suffix(extra)
            if sibling.is_file():
                unit.payload.append(sibling)
        return unit
    return None


def scan(root: str | Path) -> ScanResult:
    """Read `root` and return its source units, playlists and disc sets."""
    base = Path(root)
    result = ScanResult(base)
    if not base.is_dir():
        return result
    files = _walk(base)
    consumed: set[Path] = set()
    units: list[SourceUnit] = []
    for path in files:
        suffix = path.suffix.lower()
        if suffix == ".cue":
            unit, tracks = _cue_unit(path)
        elif suffix == ".gdi":
            unit, tracks = _gdi_unit(path)
        else:
            continue
        units.append(unit)
        consumed.update(tracks)
    descriptors = {(p.parent, p.stem.casefold(), p.suffix.lower()) for p in files
                   if p.suffix.lower() in (".ccd", ".mds")}
    sidecars: dict[Path, set[str] | None] = {}
    for path in files:
        if path in consumed or path.suffix.lower() in (".cue", ".gdi"):
            continue
        if path.suffix.lower() in _PLAYLISTS:
            result.playlists.append(_playlist(path))
            continue
        if path.suffix.lower() in RAW_CD_SUFFIXES:
            # CloneCD and Alcohol descriptors are already reported as units.
            owner = {".img": ".ccd", ".mdf": ".mds"}.get(path.suffix.lower())
            if (path.parent, path.stem.casefold(), owner) in descriptors:
                continue
            if path.parent not in sidecars:
                try:
                    sidecars[path.parent] = _raw_sidecars(path.parent)
                except OSError:
                    sidecars[path.parent] = None
            names = sidecars[path.parent]
            units.append(_raw_cd_unit(path, names is None or path.stem.casefold() in names))
            continue
        unit = _classify(path)
        if unit is not None:
            units.append(unit)
    for unit in units:
        unit.title, unit.disc, unit.disc_total = disc_info(unit.primary.stem)
    _attach_companions(units, files, result.playlists)
    result.units = sorted(units, key=lambda u: str(u.primary).lower())
    result.sets = _disc_sets(result.units, result.playlists)
    return result


def _attach_companions(units: list[SourceUnit], files: list[Path],
                       playlists: list[Playlist]) -> None:
    taken = {p for unit in units for p in unit.payload}
    taken.update(pl.path for pl in playlists)
    listed = {entry.path: pl.path for pl in playlists for entry in pl.entries}
    by_dir: dict[Path, list[Path]] = {}
    for path in files:
        if path not in taken:
            by_dir.setdefault(path.parent, []).append(path)
    for unit in units:
        stem = unit.primary.stem.lower()
        for path in by_dir.get(unit.primary.parent, ()):
            other = path.stem.lower()
            if other == stem or other.startswith(stem + " ") or other.startswith(stem + "."):
                unit.companions.append(Companion(path, _role(path)))
        unit.playlist = listed.get(unit.primary)


def _disc_sets(units: list[SourceUnit], playlists: list[Playlist]) -> list[DiscSet]:
    sets: list[DiscSet] = []
    placed: set[Path] = set()
    by_primary = {unit.primary: unit for unit in units}
    for playlist in playlists:
        members = [by_primary[e.path] for e in playlist.entries
                   if e.path in by_primary]
        if len(playlist.entries) < 2 and len(members) < 2:
            continue
        found = DiscSet(playlist.path.stem, members, playlist=playlist)
        found.problems.extend(playlist.problems)
        sets.append(found)
        placed.update(m.primary for m in members)
    groups: dict[tuple[Path, str], list[SourceUnit]] = {}
    for unit in units:
        if unit.primary in placed or unit.disc is None:
            continue
        groups.setdefault((unit.primary.parent, unit.title.lower()), []).append(unit)
    for members in groups.values():
        members.sort(key=lambda u: (u.disc or 0, str(u.primary)))
        total = max((u.disc_total or 0 for u in members), default=0) or None
        found = DiscSet(members[0].title, members, declared_total=total)
        numbers = [u.disc for u in members]
        for number in sorted(set(n for n in numbers if numbers.count(n) > 1)):
            found.problems.append(f"disc {number} appears more than once")
        expected = total or max(n for n in numbers if n is not None)
        if expected > 64:
            found.problems.append(f"declared disc total ({expected}) exceeds maximum supported (64)")
        else:
            for number in range(1, expected + 1):
                if number not in numbers:
                    found.problems.append(f"disc {number} is missing")
        if len(members) > 1 or total:
            found.problems.append("no .m3u playlist ties these discs together")
            sets.append(found)
    return sorted(sets, key=lambda s: s.title.lower())
