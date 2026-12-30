"""Bounded IPS, BPS and UPS transforms, with no-clobber variant publishing.

Format references are in docs/ROM-PATCHES.md. This module does not fetch URLs,
invoke commands, unpack archives, or modify the base file.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import stat
import sys
import tempfile
import threading
import uuid
from contextlib import contextmanager
import zlib
from pathlib import Path

from .library import publish_staged
from .path_guard import confined

MAX_PATCH = 16 * 1024 * 1024
MAX_ROM = 64 * 1024 * 1024
MAX_BODY = ((MAX_PATCH + 2) // 3) * 4 + 8192
FORMATS = {".ips", ".bps", ".ups"}
SLOT = threading.BoundedSemaphore(1)
# Raw single-file cartridge dumps only. Never patch an archive, a disc track
# that may have companion files, or an installation/executable.
ROM_SUFFIXES = frozenset(".nes .unf .unif .fds .sfc .smc .fig .gb .gbc .gba .nds "
                         ".n64 .z64 .v64 .sms .gg .md .gen .smd .sg .a26 "
                         ".a52 .a78 .pce .sgx .ws .wsc .ngp .ngc .lyn .vb".split())


class PatchError(ValueError):
    pass


class Reader:
    def __init__(self, data: bytes, start: int, end: int):
        self.data, self.pos, self.end = data, start, end

    def take(self, size: int) -> bytes:
        end = self.pos + size
        if size < 0 or end > self.end:
            raise PatchError("Patch data is truncated.")
        out = self.data[self.pos:end]
        self.pos = end
        return out

    def integer(self, size: int) -> int:
        return int.from_bytes(self.take(size), "big")

    def number(self) -> int:
        # BPS and UPS share byuu's biased base-128 encoding.
        value, shift = 0, 1
        for _ in range(6):
            byte = self.integer(1)
            value += (byte & 127) * shift
            if byte & 128:
                return value
            shift <<= 7
            value += shift
        raise PatchError("Patch contains an oversized number.")


def _crc(data) -> int:
    return zlib.crc32(data) & 0xffffffff


def _bps(reader: Reader, base: bytes, size: int) -> bytearray:
    reader.take(reader.number())     # metadata is not interpreted
    out = bytearray()
    source_offset = target_offset = 0
    while len(out) < size:
        action = reader.number()
        kind, count = action & 3, (action >> 2) + 1
        if count > size - len(out):
            raise PatchError("BPS command exceeds the declared output size.")
        if kind == 0:
            start = len(out)
            if start + count > len(base):
                raise PatchError("BPS source read exceeds the base file.")
            out.extend(base[start:start + count])
        elif kind == 1:
            out.extend(reader.take(count))
        else:
            offset = reader.number()
            delta = -(offset >> 1) if offset & 1 else offset >> 1
            if kind == 2:
                source_offset += delta
                if source_offset < 0 or source_offset + count > len(base):
                    raise PatchError("BPS source copy exceeds the base file.")
                out.extend(base[source_offset:source_offset + count])
                source_offset += count
            else:
                target_offset += delta
                if not 0 <= target_offset < len(out):
                    raise PatchError("BPS target copy points outside the written output.")
                # Overlapping target copies repeat the available pattern.
                # Work in bounded chunks, even for a long one-byte repeat.
                while count:
                    take = min(count, len(out) - target_offset, 1024 * 1024)
                    if take < count and take < 1024 * 1024:
                        repeat = min(count // take, 1024 * 1024 // take)
                    else:
                        repeat = 1
                    out.extend(out[target_offset:target_offset + take] * repeat)
                    target_offset += take * repeat
                    count -= take * repeat
    return out


def _ups(reader: Reader, base: bytes, size: int) -> bytearray:
    out = bytearray(base[:size])
    if len(out) < size:
        out.extend(bytes(size - len(out)))
    offset = 0
    extent = max(size, len(base))
    while reader.pos < reader.end:
        offset += reader.number()
        if offset >= extent:
            raise PatchError("UPS patch offset exceeds the input and output sizes.")
        while byte := reader.integer(1):
            if offset >= extent:
                raise PatchError("UPS patch offset exceeds the input and output sizes.")
            if offset < size:
                out[offset] ^= byte
            offset += 1
        offset += 1
    return out


def _ips(base: bytes, patch: bytes) -> bytearray:
    reader = Reader(patch, 5, len(patch))
    out = bytearray(base)
    budget = MAX_ROM * 2
    while (raw := reader.take(3)) != b"EOF":
        offset = int.from_bytes(raw, "big")
        length = reader.integer(2)
        if length:
            data = reader.take(length)
        else:
            length = reader.integer(2)
            if not length:
                raise PatchError("IPS run is empty.")
            data = reader.take(1) * length
        end = offset + length
        budget -= length
        if end > MAX_ROM or budget < 0:
            raise PatchError("IPS patch exceeds the output work limit.")
        if len(out) < end:
            out.extend(bytes(end - len(out)))
        out[offset:end] = data
    if reader.pos < reader.end:
        size = reader.integer(3)
        if reader.pos != reader.end or not size:
            raise PatchError("Invalid IPS truncation footer.")
        if size > len(out):
            out.extend(bytes(size - len(out)))
        else:
            del out[size:]
    return out


def source_of(patch: bytes, suffix: str) -> tuple[int, int] | None:
    """The (size, CRC32) of the ROM a BPS or UPS patch is made for, or None.

    Both formats record it; IPS does not. None too for a patch whose own
    checksum does not match, so a damaged patch never names a base.
    """
    if (suffix.lower(), patch[:4]) not in {(".bps", b"BPS1"), (".ups", b"UPS1")} or len(patch) < 18:
        return None
    if _crc(memoryview(patch)[:-4]) != int.from_bytes(patch[-4:], "little"):
        return None
    try:
        size = Reader(patch, 4, len(patch) - 12).number()
    except PatchError:
        return None
    return size, int.from_bytes(patch[-12:-8], "little")


def apply(base: bytes, patch: bytes, suffix: str, expected_sha256: str = "") -> bytearray:
    if not base or len(base) > MAX_ROM:
        raise PatchError("Base ROM must be nonempty and at most 64 MiB.")
    if not patch or len(patch) > MAX_PATCH:
        raise PatchError("Patch must be nonempty and at most 16 MiB.")
    if expected_sha256 and (not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256)
            or not hmac.compare_digest(hashlib.sha256(base).hexdigest(), expected_sha256.lower())):
        raise PatchError("Base ROM does not match the expected SHA-256.")
    if suffix == ".ips" and patch.startswith(b"PATCH"):
        if not expected_sha256:
            raise PatchError("IPS contains no base checksum. Enter the expected base SHA-256.")
        return _ips(base, patch)
    if (suffix, patch[:4]) not in {(".bps", b"BPS1"), (".ups", b"UPS1")}:
        raise PatchError("Choose an IPS, BPS or UPS patch with the matching file extension.")
    if len(patch) < 18:
        raise PatchError("Patch checksum footer is truncated.")
    source_crc, target_crc, patch_crc = (int.from_bytes(patch[i:j], "little")
                                         for i, j in ((-12, -8), (-8, -4), (-4, None)))
    if _crc(memoryview(patch)[:-4]) != patch_crc:
        raise PatchError("Patch checksum does not match.")
    reader = Reader(patch, 4, len(patch) - 12)
    source_size, target_size = reader.number(), reader.number()
    if source_size != len(base) or _crc(base) != source_crc:
        raise PatchError("Wrong base ROM: input size or CRC32 does not match.")
    if not 0 < target_size <= MAX_ROM:
        raise PatchError("Patched ROM would exceed the output size limit or be empty.")
    out = _bps(reader, base, target_size) if suffix == ".bps" else _ups(reader, base, target_size)
    if reader.pos != reader.end or _crc(out) != target_crc:
        raise PatchError("Patched ROM does not match the target checksum.")
    return out


def base_path(path: str, root: Path) -> Path:
    given = Path(path)
    if not given.is_absolute() or given.is_symlink() or given.suffix.lower() not in ROM_SUFFIXES:
        raise PatchError("Pick an uncompressed cartridge ROM in a configured folder library.")
    try:
        real = Path(confined(str(given), [root]))
    except ValueError as exc:
        raise PatchError("The base ROM is outside its configured folder library.") from exc
    if not real.is_file():
        raise PatchError("The base ROM is no longer on disk.")
    return real


def patch_name(value: str) -> Path:
    if (not value or len(value) > 160 or any(ch in value for ch in "/\\:\x00")
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            or value.strip() != value or value.startswith(".")
            or Path(value).suffix.lower() not in FORMATS):
        raise PatchError("Choose a patch filename ending in .ips, .bps or .ups.")
    return Path(value)


@contextmanager
def patch_directory(base: Path):
    """Pin each canonical directory component where directory fds are supported."""
    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        yield None
        return
    parts = base.parent.parts
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    handle = os.open(parts[0], flags)
    try:
        for component in parts[1:]:
            child = os.open(component, flags, dir_fd=handle)
            os.close(handle)
            handle = child
        yield handle
    finally:
        os.close(handle)


def read_file(path: Path, limit: int, folder_fd: int | None = None) -> bytes:
    if path.is_symlink():
        raise PatchError("Patch input must be a regular file, not a symlink.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    descriptor = (os.open(path, flags) if folder_fd is None else
                  os.open(path.name, flags, dir_fd=folder_fd))
    with os.fdopen(descriptor, "rb") as handle:
        return _read_bounded(handle, limit)


def _read_bounded(handle, limit: int) -> bytes:
    info = os.fstat(handle.fileno())
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        raise PatchError("Input file is empty, not regular, or exceeds its size limit.")
    data = handle.read(limit + 1)
    after = os.fstat(handle.fileno())
    if len(data) != info.st_size or (info.st_size, info.st_mtime_ns) != (
            after.st_size, after.st_mtime_ns):
        raise PatchError("Input file changed during the read.")
    return data


def read_import_pair(source: Path, name: Path) -> tuple[bytes, bytes]:
    if sys.platform == "win32":
        from .file_reports import _PinnedLibrary
        try:
            with _PinnedLibrary(source.parent) as pins:
                location = pins.parent(source.name)
                patch_location = location[0], location[1], name.name
                with pins.open(location) as base, pins.open(patch_location) as patch:
                    data = _read_bounded(base, MAX_ROM), _read_bounded(patch, MAX_PATCH)
                    pins.validate()
                    return data
        except PatchError:
            raise
        except ValueError as exc:
            raise PatchError("Patch inputs must be regular files in the pinned import directory.") from exc
    with patch_directory(source) as source_fd:
        if source_fd is None:
            raise PatchError("This host cannot safely open patch import files.")
        return read_file(source, MAX_ROM, source_fd), read_file(source.with_name(name.name), MAX_PATCH, source_fd)


def import_destination_identity(root: Path) -> tuple[int, str] | None:
    """Bind a Windows review to the exact validated library directory object."""
    if sys.platform != "win32":
        return None
    from .file_reports import _PinnedLibrary
    try:
        with _PinnedLibrary(root) as pins:
            return pins.windows_root_id()
    except ValueError as exc:
        raise PatchError("Patch destination is not a pinned Windows library.") from exc


def write_import_variant(root: Path, base: Path, name: Path, result: bytearray, label: str,
                         *, expected_target: tuple[int, str] | None = None):
    if sys.platform == "win32":
        from .file_reports import _PinnedLibrary
        try:
            destination = variant_path(base, name, label=label).relative_to(root).as_posix()
            with _PinnedLibrary(root) as pins:
                if expected_target is None or pins.windows_root_id() != expected_target:
                    raise PatchError("Patch destination directory changed. Preview again.")
                pins.publish_new_windows(destination, result, create_parents=True)
        except PatchError:
            raise
        except ValueError as exc:
            raise PatchError("Patched output could not be published to the pinned library.") from exc
        return
    with import_destination(root, base.parent) as output_fd:
        write_variant(base, name, result, output_fd, label=label)


def variant_path(base: Path, name: Path, *, label: str | None = None) -> Path:
    # Keep the clean name visible and the patch title recognisable. Limit by
    # bytes, not characters, to stay below common 255-byte directory entries.
    title = re.sub(r"[^\w .()&'!+-]", "_", name.stem if label is None else label, flags=re.UNICODE).strip(" .")
    if not title:
        raise PatchError("The patch needs a title.")
    stem = base.stem.encode("utf-8", errors="replace")[:120].decode("utf-8", errors="ignore")
    title = title.encode("utf-8")[:96].decode("utf-8", errors="ignore").strip(" .")
    return base.with_name(f"{stem} [{title}]{base.suffix}")


@contextmanager
def import_destination(root: Path, destination: Path):
    """Create/open the contained output directory without following symlink children."""
    if not (hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd
            and os.mkdir in os.supports_dir_fd and os.link in os.supports_dir_fd):
        raise PatchError("This host cannot safely create a new patched import.")
    parts = destination.relative_to(root).parts
    with patch_directory(root / ".anchor") as anchor:
        handle = os.dup(anchor)
        try:
            for part in parts:
                try:
                    os.mkdir(part, mode=0o755, dir_fd=handle)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=handle)
                os.close(handle)
                handle = child
            yield handle
        finally:
            os.close(handle)


def write_variant(base: Path, name: Path, target: bytearray,
                  folder_fd: int | None = None, *, label: str | None = None) -> Path:
    destination = variant_path(base, name, label=label)
    if folder_fd is not None:
        # A dir-fd link atomically claims the new name without following a
        # moved or replaced parent directory. Fail closed if a mounted
        # filesystem cannot do a no-clobber hard link.
        staged_name = ".romarr-patch-" + uuid.uuid4().hex + ".tmp"
        fd = os.open(staged_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644,
                     dir_fd=folder_fd)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(target)
                out.flush()
                os.fsync(out.fileno())
            here = os.stat(base.parent, follow_symlinks=False)
            anchored = os.fstat(folder_fd)
            if (here.st_dev, here.st_ino) != (anchored.st_dev, anchored.st_ino):
                raise PatchError("Base ROM directory changed before the variant could be saved.")
            os.link(staged_name, destination.name, src_dir_fd=folder_fd,
                    dst_dir_fd=folder_fd, follow_symlinks=False)
        finally:
            os.unlink(staged_name, dir_fd=folder_fd)
        return destination
    fd, temporary = tempfile.mkstemp(prefix=".romarr-patch-", suffix=".tmp", dir=base.parent)
    staged = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(target)
            out.flush()
            os.fsync(out.fileno())
        publish_staged(staged, destination, overwrite=False)
    finally:
        staged.unlink(missing_ok=True)
    return destination
