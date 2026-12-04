"""Read-only, bounded DAT verification for archives already in a folder library."""
from __future__ import annotations

import stat
import struct
import subprocess
import tarfile
import threading
import posixpath
import zipfile
from os import stat_result
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .dat import BAD_DUMP, UNKNOWN, VERIFIED, Match, cartridge_hashes, hash_file, hash_stream
from .selection import (_cue_and_gdi_names, _names_in_sheet, _playlist_names,
                       pick_all_rom_sets)

MAX_ARCHIVE_MEMBERS = 10_000
MAX_MEMBER_BYTES = 2 * 1024 * 1024 * 1024
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024 * 1024
MAX_CENTRAL_BYTES = 4 * 1024 * 1024
MAX_SHEET_BYTES = 1024 * 1024
EXTERNAL_ARCHIVES = {".7z": (b"7z\xbc\xaf\x27\x1c",),
                     ".rar": (b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00")}
EXTERNAL_ARCHIVE_TIMEOUT = 120
MAX_ARCHIVE_METADATA_BYTES = 16 * 1024


def _bounded_directory(source):
    """Inspect bounded EOCD metadata before zipfile allocates its member index.

    ZIP64 and split archives stay unknown rather than allocating unbounded metadata.
    """
    size = source.seek(0, 2)
    if size < 22:
        return False
    # Most ZIPs have no comment. Read the minimum footer first, especially
    # for libraries where every archive read goes across a network mount.
    source.seek(-22, 2)
    tail = source.read(22)
    at = 0
    if not tail.startswith(b"PK\x05\x06") or tail[-2:] != b"\0\0":
        source.seek(max(0, size - 65557))
        tail = source.read(65557)
        at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22:
        return False
    _, disk, start, local_count, count, central_size, offset, comment = struct.unpack_from("<4s4H2LH", tail, at)
    return (disk == start == 0 and local_count == count and count <= MAX_ARCHIVE_MEMBERS
            and central_size <= MAX_CENTRAL_BYTES and offset != 0xffffffff
            and at + 22 + comment == len(tail)
            and offset + central_size <= size - len(tail) + at)



def _safe_member(name: str) -> bool:
    path = name.replace(chr(92), "/")
    return (bool(path) and not path.startswith("/")
            and not any(part in ("", ".", "..") for part in path.split("/")))


_DOCUMENT_SUFFIXES = frozenset({".txt", ".nfo", ".diz", ".pdf"})


@contextmanager
def _single_rom_zip(path: Path):
    """Open one safe ROM member, allowing ordinary documentation alongside it."""
    if path.is_symlink():
        raise ValueError("ZIP symlinks are skipped")
    with path.open("rb") as source:
        if not _bounded_directory(source):
            raise ValueError("ZIP uses an unsupported directory layout")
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
        with archive.open(info) as stream:
            return cartridge_hashes(stream, PurePosixPath(info.filename).suffix,
                                    pad_nds=pad_nds)


def archive_file_stamp(stat: stat_result) -> tuple[int, ...]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def file_hash_variants(path: Path) -> tuple[dict, ...]:
    if path.suffix.lower() == ".nes":
        with path.open("rb") as stream:
            return cartridge_hashes(stream, path.suffix)
    return (hash_file(path),)


def lookup_hash_variants(dats, variants: tuple[dict, ...]) -> tuple[Match, dict]:
    match = Match(UNKNOWN)
    matched = variants[0]
    for hashes in variants:
        verdict = dats.lookup(**hashes)
        if verdict.status == VERIFIED:
            return verdict, hashes
        if verdict.status == BAD_DUMP and match.status == UNKNOWN:
            match, matched = verdict, hashes
    return match, matched


class _ArchiveEntry(tarfile.TarInfo):
    @classmethod
    def frombuf(cls, buf, encoding, errors):
        entry = super().frombuf(buf, encoding, errors)
        # Bound PAX metadata before tarfile reads it. PAX preserves long names.
        if entry.type == tarfile.XHDTYPE and 0 < entry.size <= MAX_ARCHIVE_METADATA_BYTES:
            return entry
        if entry.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
            raise ValueError("Archive contains a link or unsupported entry.")
        return entry


def single_external_rom_hashes(path: Path, platform, *, pad_nds: bool = False) -> tuple[dict, ...]:
    """Hash one cartridge in a 7z or RAR without materializing its members."""
    from .library import bsdtar_path

    tool = bsdtar_path()
    if not tool:
        raise ValueError("Install libarchive bsdtar to read 7z and RAR archives.")
    with path.open("rb") as source:
        if not source.read(8).startswith(EXTERNAL_ARCHIVES[path.suffix.lower()]):
            raise ValueError("File does not match its archive extension.")

    # bsdtar reads the named archive and converts it to a typed stream.
    # No member is selected by a shell pattern or written to the filesystem.
    command = [tool, "-cf", "-", "--format", "pax", "@" + str(path.absolute())]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        deadline = threading.Timer(EXTERNAL_ARCHIVE_TIMEOUT, proc.kill)
        deadline.daemon = True
        deadline.start()
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|", tarinfo=_ArchiveEntry) as stream:
                hashes = _read_single_rom(stream, platform, pad_nds)
            if proc.wait(timeout=5) or not hashes:
                raise ValueError("Could not read one complete ROM from the archive.")
            return hashes
        except (tarfile.TarError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Could not read the archive safely.") from exc
        finally:
            deadline.cancel()
            if proc.poll() is None:
                proc.kill()


def _read_single_rom(stream: tarfile.TarFile, platform, pad_nds: bool) -> tuple[dict, ...]:
    rom_suffixes = {"." + ext.lstrip(".").lower() for ext in platform.extensions}
    seen = set()
    total = 0
    hashes = ()
    for entry in stream:
        name = entry.name
        key = name.replace(chr(92), "/").casefold()
        if len(seen) >= MAX_ARCHIVE_MEMBERS or key in seen or not _safe_member(name):
            raise ValueError("Archive contains too many, duplicate or unsafe entries.")
        seen.add(key)
        total += entry.size
        if not 0 <= entry.size <= MAX_MEMBER_BYTES or total > MAX_ARCHIVE_BYTES:
            raise ValueError("Archive exceeds the library verification size limit.")
        if entry.isdir():
            continue
        suffix = PurePosixPath(name).suffix.lower()
        if suffix in _DOCUMENT_SUFFIXES:
            continue
        if hashes or suffix not in rom_suffixes or not entry.size:
            raise ValueError("Archive must contain one ROM for the selected platform.")
        with stream.extractfile(entry) as member:
            hashes = cartridge_hashes(member, suffix, pad_nds=pad_nds)
    return hashes


def audit_zip(path: Path, platform, dats):
    """Return the DAT verdict; unsafe or incomplete archives are unknown.

    Member reads reach EOF so zipfile checks CRC, and hash_stream keeps RAM bounded.
    """
    try:
        with path.open("rb") as source:
            if not _bounded_directory(source):
                return Match(UNKNOWN, detail="archive directory limit or unsupported ZIP layout")
        with zipfile.ZipFile(path) as archive:
            all_infos = archive.infolist()
            infos = [info for info in all_infos if not info.is_dir()]
            if len(all_infos) > MAX_ARCHIVE_MEMBERS:
                return Match(UNKNOWN, detail="archive member limit exceeded")
            total, by_name, seen = 0, {}, set()
            for info in infos:
                mode = info.external_attr >> 16
                if (not _safe_member(info.filename) or stat.S_ISLNK(mode)
                        or info.filename.replace(chr(92), "/").casefold() in seen
                        or info.file_size < 0 or info.file_size > MAX_MEMBER_BYTES):
                    return Match(UNKNOWN, detail="unsafe or ambiguous archive member")
                total += info.file_size
                if total > MAX_ARCHIVE_BYTES:
                    return Match(UNKNOWN, detail="archive size limit exceeded")
                by_name[info.filename] = info
                seen.add(info.filename.replace(chr(92), "/").casefold())

            def read_sheet(name):
                """Bound decompressed sheet reads before selection or reference parsing."""
                info = by_name.get(name)
                if info is None or info.file_size > MAX_SHEET_BYTES:
                    raise ValueError("archive sheet size limit exceeded")
                with archive.open(info) as stream:
                    data = stream.read(MAX_SHEET_BYTES + 1)
                if len(data) > MAX_SHEET_BYTES:
                    raise ValueError("archive sheet size limit exceeded")
                return data
            sets = pick_all_rom_sets(list(by_name), platform, read=read_sheet)
            if not sets:
                return Match(UNKNOWN)
            outcomes = []
            for rom_set in sets:
                for sheet in rom_set.members:
                    suffix = Path(sheet).suffix.lower()
                    parser = (_playlist_names if suffix == ".m3u" else
                              _cue_and_gdi_names if suffix in (".cue", ".gdi") else None)
                    if parser:
                        referenced = _names_in_sheet(sheet, read_sheet, parser)
                        parent = PurePosixPath(sheet.replace(chr(92), "/")).parent
                        selected = {n.replace(chr(92), "/").casefold() for n in rom_set.members}
                        def exact_reference(name, parent=parent):
                            """Keep sheet-relative directories instead of matching just basenames."""
                            name = name.replace(chr(92), "/")
                            if name.startswith("/"):
                                return ""
                            normalized = posixpath.normpath(str(parent / name))
                            return "" if normalized.startswith("../") else normalized.casefold()
                        if referenced is None or any(exact_reference(name) not in selected for name in referenced):
                            return Match(UNKNOWN, detail="incomplete archive set")
                verdicts = []
                for member in rom_set.members:
                    info = by_name.get(member)
                    if info is None:
                        return Match(UNKNOWN, detail="incomplete archive set")
                    with archive.open(info) as stream:
                        suffix = Path(member).suffix
                        if suffix.lower() == ".nes":
                            verdict, _ = lookup_hash_variants(dats, cartridge_hashes(stream, suffix))
                        else:
                            verdict = dats.lookup(**hash_stream(stream, suffix=suffix))
                    verdicts.append(verdict)
                if verdicts and all(v.status == VERIFIED for v in verdicts):
                    outcomes.append(verdicts[0])
                else:
                    bad = next((v for v in verdicts if v.status == BAD_DUMP), None)
                    outcomes.append(bad or Match(UNKNOWN))
            if outcomes and all(v.status == VERIFIED for v in outcomes):
                return outcomes[0]
            bad = next((v for v in outcomes if v.status == BAD_DUMP), None)
            return bad or Match(UNKNOWN)
    except Exception:
        return Match(UNKNOWN, detail="could not safely read ZIP archive")
