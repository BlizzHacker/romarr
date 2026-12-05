"""Read-only, bounded DAT verification for archives already in a folder library."""
from __future__ import annotations

import posixpath
import stat
import subprocess
import tarfile
import threading
import time
import zipfile
import zlib
from collections import Counter
from contextlib import contextmanager
from io import BytesIO
from os import stat_result
from pathlib import Path, PurePosixPath, PureWindowsPath

from .dat import (BAD_DUMP, UNKNOWN, VERIFIED, Match, cartridge_hashes,
                  hash_stream, lookup_hash_variants)
from .nested_zip import (MAX_EXPANDED_BYTES, MAX_FINAL_MEMBER_BYTES,
                         _bounded_alt_zipfile_reads, check_zip_central_directory)
from .selection import (_cue_and_gdi_names, _names_in_sheet, _playlist_names,
                        RomSet, pick_all_rom_sets)

# The duplicate/import verifier also uses these conservative cartridge limits.
MAX_ARCHIVE_MEMBERS = 10_000
MAX_MEMBER_BYTES = 2 * 1024 * 1024 * 1024
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024 * 1024
MAX_CENTRAL_BYTES = 4 * 1024 * 1024
MAX_SHEET_BYTES = 1024 * 1024
MAX_ARCHIVE_METADATA_BYTES = 16 * 1024
MAX_SHEETS_BYTES = 16 * 1024 * 1024
ZIP_ARCHIVES = frozenset({".zip", ".zipx"})
EXTERNAL_ARCHIVES = frozenset({".7z", ".rar"})
CHIP_ARCHIVES = frozenset({"arcade", "neogeoaes", "neogeomvs"})
_RAR4 = b"Rar!\x1a\x07\x00"
_RAR5 = b"Rar!\x1a\x07\x01\x00"
_SEVEN_ZIP = b"7z\xbc\xaf\x27\x1c"
EXTERNAL_ARCHIVE_TIMEOUT = 120

_SHEET_PARSERS = {".cue": _cue_and_gdi_names, ".gdi": _cue_and_gdi_names,
                  ".m3u": _playlist_names}
_REQUIRED_SIDECAR = {".ccd": ".img", ".mds": ".mdf"}


def _safe_member(name: str) -> bool:
    path = name.replace(chr(92), "/")
    return (bool(path) and not path.startswith("/") and not PureWindowsPath(path).drive
            and not any(part in ("", ".", "..") for part in path.split("/")))


_DOCUMENT_SUFFIXES = frozenset({".txt", ".nfo", ".diz", ".pdf"})


@contextmanager
def _single_rom_zip(path: Path):
    """Open one safe ROM member, allowing ordinary documentation alongside it."""
    if path.is_symlink():
        raise ValueError("ZIP symlinks are skipped")
    with path.open("rb") as source:
        check_zip_central_directory(path, max_members=MAX_ARCHIVE_MEMBERS, source=source)
        with zipfile.ZipFile(source) as archive:
            files = []
            seen = set()
            for info in archive.infolist():
                if info.is_dir():
                    continue
                name = info.orig_filename.replace(chr(92), "/")
                key = name.casefold()
                if (not _safe_member(name) or key in seen or info.flag_bits & 1
                        or stat.S_ISLNK(info.external_attr >> 16)
                        or not 0 <= info.file_size <= MAX_MEMBER_BYTES):
                    raise ValueError("ZIP contains an unsafe or ambiguous member")
                seen.add(key)
                files.append(info)
            roms = [info for info in files
                    if PurePosixPath(info.filename).suffix.lower() not in _DOCUMENT_SUFFIXES]
            if len(roms) != 1 or roms[0].file_size == 0:
                raise ValueError("ZIP must contain a single ROM file")
            yield archive, roms[0]


def single_zip_fingerprint(path: Path) -> tuple[int, str, str] | None:
    """Read a single ROM member's size, CRC and extension without decompressing it."""
    try:
        with _single_rom_zip(path) as (_, info):
            return info.file_size, f"{info.CRC:08x}", PurePosixPath(info.filename).suffix.lower()
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError):
        return None


def single_zip_rom_hashes(path: Path, *, pad_nds: bool = False) -> tuple[dict, ...]:
    """Read the ROM bytes through ZIP CRC verification without extracting files."""
    with _single_rom_zip(path) as (archive, info):
        with _zip_member(path, archive, info) as stream:
            return cartridge_hashes(stream, PurePosixPath(info.filename).suffix,
                                    pad_nds=pad_nds)


def archive_file_stamp(stat: stat_result) -> tuple[int, ...]:
    """Identify an unchanged physical library file on the same filesystem."""
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class _ArchiveEntry(tarfile.TarInfo):
    """Bound metadata in the TAR stream produced by libarchive."""

    @classmethod
    def frombuf(cls, buf, encoding, errors):
        entry = super().frombuf(buf, encoding, errors)
        # Bound PAX metadata before tarfile reads it. PAX preserves long names.
        if entry.type == tarfile.XHDTYPE and 0 < entry.size <= MAX_ARCHIVE_METADATA_BYTES:
            return entry
        if entry.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
            raise ValueError("Archive contains a link or unsupported entry.")
        return entry


def _rar5_field(data: bytes, offset: int) -> tuple[int, int]:
    """Read one bounded RAR5 header integer."""
    value = 0
    for index, byte in enumerate(data[offset:offset + 10]):
        value |= (byte & 0x7f) << (7 * index)
        if not byte & 0x80:
            return value, offset + index + 1
    raise ValueError("RAR header is incomplete or unsupported.")


def _check_external_header(path: Path) -> None:
    """Reject unsupported volumes before trusting a single-volume result."""
    with path.open("rb") as source:
        head = source.read(64)
    if path.suffix.lower() == ".7z" and head.startswith(_SEVEN_ZIP):
        return
    if path.suffix.lower() != ".rar":
        raise ValueError("File does not match its archive extension.")
    if head.startswith(_RAR4) and len(head) >= 14 and head[9] == 0x73:
        if head[10] & 1:
            raise ValueError("A split RAR needs all volumes and cannot be audited as one file.")
        return
    if head.startswith(_RAR5):
        _, offset = _rar5_field(head, len(_RAR5) + 4)
        kind, offset = _rar5_field(head, offset)
        flags, offset = _rar5_field(head, offset)
        if kind != 1 or flags & 2:
            raise ValueError("RAR main header is encrypted or unsupported.")
        if flags & 1:
            _, offset = _rar5_field(head, offset)
        volume_flags, _ = _rar5_field(head, offset)
        if volume_flags & 1:
            raise ValueError("A split RAR needs all volumes and cannot be audited as one file.")
        return
    raise ValueError("File does not have a supported RAR header.")


@contextmanager
def _archive_stdout(command: list[str]):
    """Stream helper output and stop on a stalled or unsuccessful decoder."""
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        finished = threading.Event()
        last_read = time.monotonic()

        class Output:
            def read(self, size: int) -> bytes:
                nonlocal last_read
                chunk = proc.stdout.read(size)
                last_read = time.monotonic()
                return chunk

        def watchdog():
            while not finished.wait(1):
                if time.monotonic() - last_read > EXTERNAL_ARCHIVE_TIMEOUT:
                    if proc.poll() is None:
                        proc.kill()
                    return

        guard = threading.Thread(target=watchdog, daemon=True)
        guard.start()
        try:
            yield Output()
            if proc.wait(timeout=EXTERNAL_ARCHIVE_TIMEOUT):
                raise ValueError("The archive tool could not read the complete archive.")
        except subprocess.TimeoutExpired as exc:
            raise ValueError("The archive tool did not finish.") from exc
        finally:
            if proc.poll() is None:
                proc.kill()
            finished.set()
            guard.join()


@contextmanager
def _tar_archive(path: Path):
    """Ask libarchive for a stream of typed archive members without writing files."""
    from .library import bsdtar_path

    tool = bsdtar_path()
    if not tool:
        raise ValueError("Install libarchive bsdtar to read this archive.")
    with _archive_stdout([tool, "-cf", "-", "--format", "pax", "@" + str(path.absolute())]) as output:
        try:
            with tarfile.open(fileobj=output, mode="r|", bufsize=64 * 1024,
                              tarinfo=_ArchiveEntry) as stream:
                yield stream
            # bsdtar finishes with a short record of zero padding. Consume it
            # so the helper can exit even if the pipe buffer filled after EOF.
            tail = output.read(64 * 1024 + 1)
            if len(tail) > 64 * 1024 or any(tail):
                raise ValueError("Unexpected data after the archive stream.")
        except tarfile.TarError as exc:
            raise ValueError("Could not read the archive safely.") from exc


def _tar_files(stream, *, max_member_bytes, max_archive_bytes):
    """Yield safe file entries under the audit's member and expanded-size bounds."""
    seen = set()
    total = 0
    for entry in stream:
        name = entry.name
        key = name.replace(chr(92), "/").casefold()
        if len(seen) >= MAX_ARCHIVE_MEMBERS or key in seen or not _safe_member(name):
            raise ValueError("Archive contains too many, duplicate or unsafe entries.")
        seen.add(key)
        total += entry.size
        if not 0 <= entry.size <= max_member_bytes or total > max_archive_bytes:
            raise ValueError("Archive exceeds the library verification size limit.")
        if not entry.isdir():
            yield entry


def single_external_rom_hashes(path: Path, platform, *, pad_nds: bool = False) -> tuple[dict, ...]:
    """Require exactly one cartridge for rename, preserving the existing archive bytes."""
    _check_external_header(path)
    with _tar_archive(path) as stream:
        hashes = ()
        for entry in _tar_files(stream, max_member_bytes=MAX_MEMBER_BYTES,
                                max_archive_bytes=MAX_ARCHIVE_BYTES):
            suffix = PurePosixPath(entry.name).suffix.lower()
            if suffix in _DOCUMENT_SUFFIXES:
                continue
            if hashes or suffix not in platform.extensions or not entry.size:
                raise ValueError("Archive must contain one ROM for the selected platform.")
            with stream.extractfile(entry) as member:
                hashes = cartridge_hashes(member, suffix, pad_nds=pad_nds)
        if not hashes:
            raise ValueError("Archive must contain one ROM for the selected platform.")
    return hashes


class _CheckedZipMember:
    """Bound an alternate decoder's output and check it against the ZIP directory."""

    def __init__(self, output, info: zipfile.ZipInfo):
        self.output = output
        self.remaining = info.file_size
        self.crc = 0

    def read(self, size: int) -> bytes:
        chunk = self.output.read(min(size, self.remaining + 1))
        self.remaining -= len(chunk)
        if self.remaining < 0:
            raise ValueError("Decoded ZIP member exceeds the declared size.")
        self.crc = zlib.crc32(chunk, self.crc)
        return chunk


@contextmanager
def _zip_member(path: Path, archive: zipfile.ZipFile, info: zipfile.ZipInfo):
    """Read standard ZIP entries directly and use an available alternate decoder."""
    if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or (
            _bounded_alt_zipfile_reads() and info.compress_type in (
                zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, getattr(zipfile, "ZIP_ZSTANDARD", 93), 20)
            and (info.compress_type not in (20, 93) or hasattr(zipfile, "ZIP_ZSTANDARD"))):
        with archive.open(info) as stream:
            yield stream
        return

    from .library import bsdtar_path, bsdtar_pattern, seven_zip_path

    seven_zip = seven_zip_path()
    bsdtar = bsdtar_path()
    libarchive_zip_codecs = {12, 14, 20, 93, 95, 98}
    if seven_zip and (info.compress_type not in libarchive_zip_codecs or not bsdtar):
        command = [seven_zip, "x", "-so", "-spd", "-bd", "-y",
                   "-i!" + info.filename, "--", str(path.absolute())]
    elif bsdtar and info.compress_type != 9:
        command = [bsdtar, "-xOf", str(path.absolute()), "--", bsdtar_pattern(info.filename)]
    else:
        raise ValueError("Install a compatible 7-Zip or bsdtar to read this ZIP member.")

    with _archive_stdout(command) as output:
        member = _CheckedZipMember(output, info)
        yield member
        if member.read(1) or member.remaining or member.crc != info.CRC:
            raise ValueError("Decoded ZIP member did not match its declared size and CRC.")


def _member_hashes(stream, name: str) -> tuple[dict, ...]:
    """Hash one member using the same copier-header rules for each format."""
    suffix = Path(name).suffix.lower()
    return cartridge_hashes(stream, suffix) if suffix == ".nes" else (
        hash_stream(stream, suffix=suffix),)


def _exact_reference(sheet: str, name: str) -> str:
    """Resolve a sheet reference within the archive without guessing by basename."""
    path = name.replace(chr(92), "/")
    if path.startswith("/") or PureWindowsPath(path).drive:
        return ""
    parent = PurePosixPath(sheet.replace(chr(92), "/")).parent
    normalized = posixpath.normpath(str(parent / path))
    return normalized.casefold() if _safe_member(normalized) else ""


def _complete_dat_members(dats, verified) -> dict[str, Match]:
    """Find complete DAT identities for each matched member."""
    covered = {}
    groups = {}
    sizes = {}
    catalogs = Counter(dat.name for dat in dats.dats)
    for name, (verdict, variants) in verified.items():
        if dats.game_rom_count(verdict, require_named=False) == 1:
            covered[name] = verdict
            continue
        # Tracks are often shared by revisions. Check every candidate game
        # rather than relying on the first match for each individual track.
        choices = {}
        for digest in variants:
            for candidate in dats.verified_candidates(**digest):
                # Match labels are not identifiers when two catalogs share a name.
                if catalogs[candidate.dat] != 1:
                    continue
                key = candidate.dat, candidate.game
                if key not in sizes:
                    sizes[key] = dats.game_rom_count(candidate, require_named=False)
                if sizes[key]:
                    choices.setdefault(key, {})[candidate.rom] = candidate
        for key, candidates in choices.items():
            if len(candidates) > 1:
                basename = PurePosixPath(name.replace(chr(92), "/")).name.casefold()
                candidates = {rom: match for rom, match in candidates.items()
                              if rom.name.replace(chr(92), "/").rsplit("/", 1)[-1].casefold() == basename}
            if len(candidates) == 1:
                rom, match = next(iter(candidates.items()))
                groups.setdefault(key, {}).setdefault(rom, {})[name] = match
    for key, roms in groups.items():
        if len(roms) == sizes[key]:
            for members in roms.values():
                for name, match in members.items():
                    covered.setdefault(name, match)
    return covered


def _verify_archive(names, platform, dats, read_sheet, get_hashes) -> Match:
    """Verify every selected ROM set, including the tracks named by its sheets."""
    chip_archive = platform.slug in CHIP_ARCHIVES
    if chip_archive:
        # The emulator needs the original archive. DATs generally list the
        # individual chip dumps, whose filenames need not have ROM extensions.
        chips = tuple(name for name in names
                      if PurePosixPath(name).suffix.lower() not in _DOCUMENT_SUFFIXES)
        sets = [RomSet(chips[0], chips)] if chips else []
    else:
        sets = pick_all_rom_sets(list(names), platform, read=read_sheet)
    if not sets:
        return Match(UNKNOWN)
    selected_names = {name for rom_set in sets for name in rom_set.members}
    if not chip_archive and any(PurePosixPath(rom_set.primary).suffix.lower() == ".m3u"
                                for rom_set in sets):
        sets.extend(pick_all_rom_sets([name for name in names if name not in selected_names],
                                      platform, read=read_sheet))
    verdicts = {}
    verified = {}
    for rom_set in sets:
        selected = {n.replace(chr(92), "/").casefold() for n in rom_set.members}
        for name in rom_set.members:
            suffix = Path(name).suffix.lower()
            parser = _SHEET_PARSERS.get(suffix) if not chip_archive else None
            if parser:
                referenced = _names_in_sheet(name, read_sheet, parser)
                targets = {_exact_reference(name, ref) for ref in referenced or ()}
                disallowed = {".m3u"} if suffix == ".m3u" else _SHEET_PARSERS
                if (not targets or not targets <= selected
                        or any(PurePosixPath(target).suffix in disallowed for target in targets)):
                    return Match(UNKNOWN, detail="incomplete archive set")
            required = _REQUIRED_SIDECAR.get(suffix) if not chip_archive else None
            if required:
                companion = PurePosixPath(name.replace(chr(92), "/")).with_suffix(required)
                if str(companion).casefold() not in selected:
                    return Match(UNKNOWN, detail="incomplete archive set")
            if name in verdicts:
                continue
            variants = get_hashes(name)
            if not variants:
                return Match(UNKNOWN, detail="incomplete archive set")
            verdict, _ = lookup_hash_variants(dats, variants)
            # Redump frequently lists tracks without the accompanying cue,
            # and user-made playlists are usually absent from the DAT.
            # Their references must still be valid before trusting any tracks.
            if parser and verdict.status == UNKNOWN:
                continue
            verdicts[name] = verdict
            if verdict.status == VERIFIED:
                verified[name] = (verdict, variants)
    bad = next((v for v in verdicts.values() if v.status == BAD_DUMP), None)
    if bad:
        return bad
    if not verified or len(verified) != len(verdicts):
        return Match(UNKNOWN)
    completed = _complete_dat_members(dats, verified)
    if len(completed) != len(verified):
        return Match(UNKNOWN)
    return completed[next(iter(verified))]


def audit_external(path: Path, platform, dats) -> tuple[Match, tuple[dict, ...]]:
    """Verify a 7z or RAR in one pass and retain a cartridge identity for planning."""
    _check_external_header(path)
    hashes = {}
    sheets = {}
    sheets_size = 0
    has_extra = False
    with _tar_archive(path) as stream:
        for entry in _tar_files(stream, max_member_bytes=MAX_FINAL_MEMBER_BYTES,
                                max_archive_bytes=MAX_EXPANDED_BYTES):
            name = entry.name
            suffix = Path(name).suffix.lower()
            if suffix in _DOCUMENT_SUFFIXES and platform.media != "digital":
                continue
            with stream.extractfile(entry) as member:
                if suffix in _SHEET_PARSERS:
                    sheets_size += entry.size
                    if entry.size > MAX_SHEET_BYTES or sheets_size > MAX_SHEETS_BYTES:
                        raise ValueError("Archive descriptor size limit exceeded.")
                    data = member.read()
                    sheets[name] = data
                    hashes[name] = _member_hashes(BytesIO(data), name)
                else:
                    hashes[name] = _member_hashes(member, name)
            has_extra |= suffix not in platform.extensions or not entry.size
    verdict = _verify_archive(hashes, platform, dats, sheets.get, hashes.get)
    single = (next(iter(hashes.values())) if len(hashes) == 1 and not has_extra
              and not platform.is_disc and not platform.archive_is_the_rom
              and verdict.status == VERIFIED else ())
    return verdict, single


def audit_zip(path: Path, platform, dats) -> Match:
    """Verify ZIP/ZIP64 contents within directory, size and stream limits."""
    try:
        with path.open("rb") as source:
            check_zip_central_directory(path, max_members=MAX_ARCHIVE_MEMBERS, source=source)
            with zipfile.ZipFile(source) as archive:
                total = 0
                by_name = {}
                seen = set()
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    name = info.orig_filename
                    key = name.replace(chr(92), "/").casefold()
                    if (not _safe_member(name) or key in seen or info.flag_bits & 1
                            or stat.S_ISLNK(info.external_attr >> 16)
                            or not 0 <= info.file_size <= MAX_FINAL_MEMBER_BYTES):
                        return Match(UNKNOWN, detail="unsafe or ambiguous archive member")
                    seen.add(key)
                    by_name[name] = info
                    total += info.file_size
                    if total > MAX_EXPANDED_BYTES:
                        return Match(UNKNOWN, detail="archive size limit exceeded")

                def read_sheet(name):
                    info = by_name[name]
                    if info.file_size > MAX_SHEET_BYTES:
                        raise ValueError("archive sheet size limit exceeded")
                    with _zip_member(path, archive, info) as stream:
                        return stream.read(MAX_SHEET_BYTES + 1)

                def get_hashes(name):
                    with _zip_member(path, archive, by_name[name]) as stream:
                        return _member_hashes(stream, name)

                return _verify_archive(by_name, platform, dats, read_sheet, get_hashes)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error):
        return Match(UNKNOWN, detail="could not safely read ZIP archive")
