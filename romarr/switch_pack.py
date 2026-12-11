"""Switch package tools: convert, merge, split, join and inspect XCI/XCZ/NSP/NSZ.

This is ROMarr's replacement for the container work Switch Army Knife (SAK,
by kempa) does through 4NXCI, hactool and nsz. It is fresh code; nothing is
copied from SAK, 4NXCI, hactool or nsz.

Formats:

* NSP is a PFS0: a header, then the files (NCAs, tickets, certificates).
* NSZ is an NSP whose NCAs are NCZs (see `switch_nsz`).
* XCI is a game card image: a card header, then a root HFS0 whose files are
  partitions ("update", "normal", "secure", sometimes "logo"), each an HFS0
  of its own. The game's NCAs are in "secure"; "update" holds system
  firmware.
* XCZ is an XCI whose secure partition holds NCZs.

None of the conversions here need keys: XCI to NSP repackages the secure
partition's NCAs as they are, and XCZ to XCI or NSP rebuilds each NCA the
way `switch_nsz` does, from the keys the NCZ carries. Every NCA whose name
is its ID is hashed and checked, and nothing is kept when one fails.
Outputs go beside the source, are written to a staging name first and never
overwrite an existing file.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import switch_crypto
from .switch_nsz import (
    CHUNK, NszError, Outcome, _require_engine, _staging, _verified, _Window,
    nca_size_of, pfs0_header, read_pfs0, rebuild_nca,
)

MEDIA_UNIT = 0x200
XCI_MAGIC_AT = 0x100
# FAT32 tops out at 4 GiB - 1; installers and Atmosphère read 0xFFFF0000 parts.
SPLIT_SIZE = 0xFFFF0000

PACKAGE_SUFFIXES = (".nsp", ".nsz", ".xci", ".xcz")
ACTIONS = ("convert", "verify", "merge", "split", "join", "firmware")
# What each source can become with the built-in tools.
CONVERSIONS = {
    ".xci": (".nsp",),
    ".xcz": (".xci", ".nsp", ".nsz"),
    ".nsz": (".nsp", ".xci"),
    ".nsp": (".xci",),
}
# These need the user's keys file; the rest need no keys.
NEEDS_KEYS = {(".nsp", ".xci"), (".nsz", ".xci")}
_SPLIT_PART = re.compile(r"^(?:0\d|[1-9]\d)$")
_XCI_PART = re.compile(r"\.xc(\d)$", re.IGNORECASE)
_NSP_PART = re.compile(r"\.ns(\d)$", re.IGNORECASE)
_RIGHTS_ID = re.compile(r"^([0-9a-f]{16})([0-9a-f]{16})\.(tik|cert)$", re.IGNORECASE)


class PackError(NszError):
    """A package that cannot be read or written; the message says why."""


# ------------------------------------------------------------------ HFS0 --

@dataclass
class Hfs0Entry:
    name: str
    offset: int        # absolute, in the file
    size: int
    hashed_size: int
    digest: bytes


@dataclass
class Hfs0:
    entries: list[Hfs0Entry]
    header_size: int
    string_table_size: int


def read_hfs0(f, base: int, limit: int | None = None) -> Hfs0:
    """Parse the HFS0 at `base` in `f`; refuses malformed or unsafe tables."""
    f.seek(base)
    head = f.read(0x10)
    if len(head) < 0x10 or head[:4] != b"HFS0":
        raise PackError("a partition table is missing (no HFS0 header)")
    count, table_size = struct.unpack_from("<II", head, 4)
    if count > 0x10000 or table_size > 0x100000:
        raise PackError("a partition table is corrupt")
    raw = f.read(0x40 * count)
    table = f.read(table_size)
    if len(raw) < 0x40 * count or len(table) < table_size:
        raise PackError("a partition table is truncated")
    header_size = 0x10 + 0x40 * count + table_size
    entries = []
    for index in range(count):
        offset, size, name_offset, hashed = struct.unpack_from("<QQII", raw, index * 0x40)
        digest = raw[index * 0x40 + 0x20:index * 0x40 + 0x40]
        if name_offset >= table_size:
            raise PackError("a partition name table is corrupt")
        end = table.find(b"\0", name_offset)
        name = table[name_offset:end if end >= 0 else table_size].decode("utf-8", "replace")
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise PackError(f"a partition holds an unsafe file name: {name!r}")
        start = base + header_size + offset
        if limit is not None and start + size > limit:
            raise PackError(f"{name} runs past the end of the file")
        entries.append(Hfs0Entry(name, start, size, hashed, digest))
    return Hfs0(entries, header_size, table_size)


def hfs0_header(files: list[tuple[str, int, int, bytes]], string_table_size: int | None = None) -> bytes:
    """An HFS0 header for (name, size, hashed_size, sha256) laid out back to back.

    The header is padded to a whole media unit, as game cards lay it out;
    `string_table_size` keeps a source's size when the names still fit.
    """
    names = b"".join(name.encode("utf-8") + b"\0" for name, *_ in files)
    fixed = 0x10 + 0x40 * len(files)
    if string_table_size is None or string_table_size < len(names):
        string_table_size = len(names)
        string_table_size += -(fixed + string_table_size) % MEDIA_UNIT
    out = bytearray(b"HFS0" + struct.pack("<II", len(files), string_table_size) + b"\0" * 4)
    offset = name_offset = 0
    for name, size, hashed, digest in files:
        out += struct.pack("<QQIIQ", offset, size, name_offset, hashed, 0) + digest.ljust(32, b"\0")[:32]
        offset += size
        name_offset += len(name.encode("utf-8")) + 1
    out += names + b"\0" * (string_table_size - len(names))
    return bytes(out)


# ------------------------------------------------------------------- XCI --

@dataclass
class Xci:
    root_offset: int
    root: Hfs0
    partitions: dict[str, Hfs0]

    def files(self, partition: str) -> list[Hfs0Entry]:
        found = self.partitions.get(partition)
        return list(found.entries) if found else []


def read_xci(f, total: int) -> Xci:
    """Parse a game card image's header and partitions."""
    f.seek(XCI_MAGIC_AT)
    header = f.read(0x100)
    if len(header) < 0x100 or header[:4] != b"HEAD":
        raise PackError("not an XCI/XCZ file (no card header)")
    root_offset, root_size = struct.unpack_from("<QQ", header, 0x30)
    if root_offset < 0x200 or root_offset >= total or not 0x10 <= root_size <= 0x100000:
        raise PackError("the card header points at no partition table")
    root = read_hfs0(f, root_offset, total)
    if not root.entries:
        raise PackError("the card's partition table is empty")
    partitions = {}
    for entry in root.entries:
        name = entry.name.lower()
        if name in partitions:
            raise PackError(f"the card holds the {name} partition twice")
        if entry.size == 0:
            continue
        partitions[name] = read_hfs0(f, entry.offset, entry.offset + entry.size)
    if "secure" not in partitions:
        raise PackError("the card has no secure partition, so it holds no game")
    return Xci(root_offset, root, partitions)


# ---------------------------------------------------------------- inspect --

def _kind(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix not in PACKAGE_SUFFIXES:
        raise PackError("only .nsp, .nsz, .xci and .xcz files are Switch packages")
    return suffix[1:]


def _file_role(name: str) -> str:
    lower = name.lower()
    if lower.endswith((".cnmt.nca", ".cnmt.ncz")):
        return "metadata"
    if lower.endswith((".nca", ".ncz")):
        return "content"
    if lower.endswith(".tik"):
        return "ticket"
    if lower.endswith(".cert"):
        return "certificate"
    return "other"


def _content(f, path: Path, total: int) -> tuple[list[tuple[str, int, int]], Xci | None]:
    """The package's game files as (name, absolute offset, size), and the XCI."""
    if path.suffix.lower() in (".xci", ".xcz"):
        xci = read_xci(f, total)
        return [(e.name, e.offset, e.size) for e in xci.files("secure")], xci
    pfs = read_pfs0(f, total)
    return [(e.name, e.offset, e.size) for e in pfs.entries], None


def inspect(source: str | Path) -> dict:
    """What a package holds. Title IDs come from ticket names when there are any."""
    path = Path(source)
    kind = _kind(path)
    total = path.stat().st_size
    with open(path, "rb") as f:
        files, xci = _content(f, path, total)
    titles = sorted({m.group(1).lower() for name, _, _ in files
                     if (m := _RIGHTS_ID.match(name))})
    info = {
        "path": str(path), "name": path.name, "kind": kind, "size": total,
        "compressed": any(name.lower().endswith(".ncz") for name, _, _ in files),
        "files": [{"name": name, "size": size, "role": _file_role(name)} for name, _, size in files],
        "title_ids": titles, "partitions": {},
        "conversions": [s[1:] for s in CONVERSIONS.get(path.suffix.lower(), ())],
        "needs_keys": [s[1:] for s in CONVERSIONS.get(path.suffix.lower(), ())
                       if (path.suffix.lower(), s) in NEEDS_KEYS],
    }
    if xci is not None:
        info["partitions"] = {name: {"files": len(part.entries),
                                     "size": sum(e.size for e in part.entries)}
                              for name, part in xci.partitions.items()}
        info["has_firmware"] = bool(xci.files("update"))
    return info


# ---------------------------------------------------------------- writing --

@dataclass
class _Item:
    """One file to write: copied as it is, or an NCZ rebuilt into its NCA."""
    name: str
    f: object
    offset: int
    size: int
    rebuild: bool = False
    out_size: int = 0
    hashed_size: int = MEDIA_UNIT
    patch: bytes = b""     # replaces the first bytes written (a rewritten NCA header)


def _items(f, files: list[tuple[str, int, int]], *, decompress: bool,
           hashed: dict[str, int] | None = None) -> list[_Item]:
    items = []
    for name, offset, size in files:
        item = _Item(name, f, offset, size, out_size=size,
                     hashed_size=(hashed or {}).get(name, MEDIA_UNIT))
        if decompress and name.lower().endswith(".ncz"):
            item.rebuild = True
            item.name = name[:-4] + ".nca"
            item.out_size = nca_size_of(_Window(f, offset, size))
        items.append(item)
    return items


def _write_item(item: _Item, out, engine, tick) -> tuple[str, bytes]:
    """Write one item to `out` (or only hash it when None).

    Returns (sha256 hex of the item as the source holds it, sha256 of the
    first `hashed_size` bytes as written). A patched header changes what is
    written, never what is verified.
    """
    window = _Window(item.f, item.offset, item.size)
    head = _HeadHash(item.hashed_size)
    sink = _Tee(out, head)
    if item.patch:
        sink = _Patch(sink, item.patch)
    if item.rebuild:
        zstd, aes = engine
        written, digest = rebuild_nca(window, sink, zstd=zstd, aes=aes)
    else:
        whole = hashlib.sha256()
        written = 0
        while part := window.read(CHUNK):
            whole.update(part)
            sink.write(part)
            written += len(part)
        digest = whole.hexdigest()
    if written != item.out_size:
        raise PackError(f"{item.name} came out at {written} bytes, expected {item.out_size}")
    tick(item.size)
    return digest, head.digest()


class _Patch:
    """Writes `patch` in place of the first len(patch) bytes passed through."""

    def __init__(self, out, patch: bytes):
        self.out, self.patch, self.at = out, patch, 0

    def write(self, data) -> int:
        data = bytes(data)
        if self.at < len(self.patch):
            take = min(len(data), len(self.patch) - self.at)
            data = self.patch[self.at:self.at + take] + data[take:]
            self.at += take
        self.out.write(data)
        return len(data)


class _HeadHash:
    """SHA-256 of only the first `limit` bytes fed to it."""

    def __init__(self, limit: int):
        self.left, self.hash = max(limit, 0), hashlib.sha256()

    def update(self, data) -> None:
        if self.left:
            piece = bytes(data[:self.left])
            self.hash.update(piece)
            self.left -= len(piece)

    def digest(self) -> bytes:
        return self.hash.digest()


class _Tee:
    """Writes to `out` (when given) and to a `_HeadHash`."""

    def __init__(self, out, head: _HeadHash):
        self.out, self.head = out, head

    def write(self, data) -> int:
        self.head.update(data)
        if self.out is not None:
            self.out.write(data)
        return len(data)


def _check(results: list[tuple[str, str]], outcome: Outcome) -> None:
    """Count verified NCAs; raise on the first whose hash is not its name."""
    for name, digest in results:
        outcome.files += 1
        if not name.lower().endswith(".nca"):
            outcome.unchecked += 1
            continue
        check = _verified(name, digest)
        if check is None:
            outcome.unchecked += 1
        elif check:
            outcome.verified += 1
        else:
            raise PackError(f"{name} failed verification: its contents hash to "
                            f"{digest[:32]}, not its name; the file is corrupt")


def _write_pfs0(items: list[_Item], out, engine, tick) -> list[tuple[str, str]]:
    names = [item.name.lower() for item in items]
    if len(set(names)) != len(names):
        raise PackError("the package would hold the same file twice")
    out.write(pfs0_header([(item.name, item.out_size) for item in items]))
    return [(item.name, _write_item(item, out, engine, tick)[0]) for item in items]


@dataclass
class _Part:
    """One root partition of a card being written: copied, given, or the secure one."""
    name: str
    size: int
    hashed_size: int = 0
    digest: bytes = b""
    source: tuple | None = None        # (file, offset) to copy from
    data: bytes = b""                  # an HFS0 given whole (an empty partition)
    items: list[_Item] | None = None   # the secure partition's files
    table_size: int | None = None


def _write_card(out, prefix: bytearray, root_offset: int, root_table: int | None,
                parts: list[_Part], engine, tick) -> list[tuple[str, str]]:
    """Write a card image; hashes are filled in after the data is written.

    The secure partition's, the root's and the card header's hashes are
    rewritten to match. The card header's signature covers those hashes, so
    it no longer matches, as with every rebuilt XCI; installers and
    emulators do not check it.
    """
    out.write(bytes(prefix[:root_offset]))

    def root_header() -> bytes:
        return hfs0_header([(p.name, p.size, p.hashed_size, p.digest) for p in parts], root_table)

    for part in parts:
        if part.items is not None:
            header = hfs0_header([(i.name, i.out_size, i.hashed_size, b"") for i in part.items],
                                 part.table_size)
            part.size = len(header) + sum(i.out_size for i in part.items)
            part.hashed_size = len(header)
    out.write(root_header())
    results: list[tuple[str, str]] = []
    for part in parts:
        if part.items is not None:
            at = out.tell()
            out.write(b"\0" * part.hashed_size)
            heads = []
            for item in part.items:
                digest, head = _write_item(item, out, engine, tick)
                results.append((item.name, digest))
                heads.append(head)
            header = hfs0_header([(i.name, i.out_size, i.hashed_size, h)
                                  for i, h in zip(part.items, heads)], part.table_size)
            end = out.tell()
            out.seek(at)
            out.write(header)
            out.seek(end)
            part.digest = hashlib.sha256(header).digest()
        elif part.source is not None:
            window = _Window(part.source[0], part.source[1], part.size)
            while chunk := window.read(CHUNK):
                out.write(chunk)
            tick(part.size)
        else:
            out.write(part.data)
            part.digest = hashlib.sha256(part.data).digest()
    end = out.tell()
    padding = -end % MEDIA_UNIT
    out.write(b"\xff" * padding)
    end += padding
    root = root_header()
    out.seek(root_offset)
    out.write(root)
    struct.pack_into("<Q", prefix, XCI_MAGIC_AT + 0x18, end // MEDIA_UNIT - 1)
    struct.pack_into("<QQ", prefix, XCI_MAGIC_AT + 0x30, root_offset, len(root))
    prefix[XCI_MAGIC_AT + 0x40:XCI_MAGIC_AT + 0x60] = hashlib.sha256(root).digest()
    if prefix[XCI_MAGIC_AT + 0x0D] == 0:
        prefix[XCI_MAGIC_AT + 0x0D] = _rom_size_code(end)
    out.seek(0)
    out.write(bytes(prefix[:root_offset]))
    out.seek(end)
    return results


def _rom_size_code(size: int) -> int:
    """The card header's ROM size byte for the smallest card that holds `size` bytes."""
    for limit, code in ((1, 0xFA), (2, 0xF8), (4, 0xF0), (8, 0xE0), (16, 0xE1), (32, 0xE2)):
        if size <= limit << 30:
            return code
    raise PackError("the card image would be larger than 32 GiB, the largest Switch card")


def _rebuild_card(f, xci: Xci, secure: list[_Item], out, engine, tick) -> list[tuple[str, str]]:
    """The source card with a new secure partition: header and other partitions kept."""
    f.seek(0)
    prefix = bytearray(f.read(xci.root_offset))
    parts = []
    for entry in xci.root.entries:
        if entry.name.lower() == "secure":
            parts.append(_Part(entry.name, 0, items=secure,
                               table_size=xci.partitions["secure"].string_table_size))
        else:
            parts.append(_Part(entry.name, entry.size, entry.hashed_size, entry.digest,
                               source=(f, entry.offset)))
    return _write_card(out, prefix, xci.root_offset, xci.root.string_table_size, parts, engine, tick)


NEW_CARD_ROOT = 0xF000


def _new_card(items: list[_Item], out, engine, tick) -> list[tuple[str, str]]:
    """A new card image holding `items` in its secure partition.

    Update and normal partitions are empty: the card carries no firmware.
    The card header is unsigned and its encrypted card info is left blank,
    which emulators and installers accept.
    """
    prefix = bytearray(NEW_CARD_ROOT)
    prefix[XCI_MAGIC_AT:XCI_MAGIC_AT + 4] = b"HEAD"
    struct.pack_into("<II", prefix, XCI_MAGIC_AT + 4, NEW_CARD_ROOT // MEDIA_UNIT, 0xFFFFFFFF)
    struct.pack_into("<III", prefix, XCI_MAGIC_AT + 0x80, 1, 2, 0)
    empty = hfs0_header([])
    parts = [_Part("update", len(empty), len(empty), data=empty),
             _Part("normal", len(empty), len(empty), data=empty),
             _Part("secure", 0, items=items)]
    return _write_card(out, prefix, NEW_CARD_ROOT, None, parts, engine, tick)


def _target(source: Path, suffix: str) -> Path:
    return source.with_suffix(suffix if source.suffix.islower() else suffix.upper())


def _run(source: Path, target: Path, writer, progress, *, total_in: int) -> Outcome:
    """Run `writer(out, tick)` into a staging file, check, then move into place."""
    started = time.monotonic()
    outcome = Outcome(str(source), "failed")
    staged: Path | None = None
    try:
        if target.exists() or target.is_symlink():
            outcome.status, outcome.output = "skipped", str(target)
            outcome.error = f"{target.name} already exists; it was left as it is"
            return outcome
        outcome.bytes_in = total_in
        done = 0

        def tick(n: int) -> None:
            nonlocal done
            done += n
            if progress is not None:
                progress(done, total_in)

        staged = _staging(target)
        with open(staged, "xb") as out:
            results = writer(out, tick)
            out.flush()
            os.fsync(out.fileno())
            outcome.bytes_out = out.tell()
        _check(results, outcome)
        if target.exists() or target.is_symlink():
            raise PackError(f"{target.name} appeared while converting; it was left as it is")
        os.replace(staged, target)
        staged = None
        outcome.status, outcome.output = "converted", str(target)
    except NszError as exc:
        outcome.error = str(exc)
    except OSError as exc:
        outcome.error = f"{type(exc).__name__}: {exc.strerror or exc}"
    except Exception as exc:  # noqa: BLE001 - a zstd backend's own error for damaged data
        outcome.error = f"the file is damaged or truncated ({type(exc).__name__})"
    finally:
        if staged is not None:
            with contextlib.suppress(OSError):
                staged.unlink()
        outcome.seconds = round(time.monotonic() - started, 2)
    return outcome


def _failed(source: Path, error: str) -> Outcome:
    return Outcome(str(source), "failed", error=error)


# ------------------------------------------------------------ conversions --

def _tickets(f, files: list[tuple[str, int, int]]) -> dict[bytes, bytes]:
    """Rights ID to encrypted title key, from the package's tickets."""
    found = {}
    for name, offset, size in files:
        if name.lower().endswith(".tik"):
            if size > 0x4000:
                raise PackError(f"{name} is too large to be a ticket")
            f.seek(offset)
            rights, key = switch_crypto.ticket_title_key(f.read(size))
            found[rights] = key
    return found


def _nca_items(items: list[_Item]) -> list[_Item]:
    return [i for i in items if i.name.lower().endswith((".nca", ".ncz"))]


def _patch_for_card(items: list[_Item], keys, tickets: dict[bytes, bytes]) -> int:
    """Rewrite each NCA's header as game card content; returns how many changed."""
    changed = 0
    for item in items:
        item.f.seek(item.offset)
        encrypted = item.f.read(switch_crypto.NCA_HEADER_LEN)
        header = switch_crypto.read_header(keys, encrypted)
        header = switch_crypto.make_card_header(keys, header, tickets)
        patch = switch_crypto.write_header(keys, header)
        if patch != encrypted:
            item.patch = patch
            changed += 1
    return changed


def _patch_for_download(items: list[_Item], keys) -> int:
    """Mark game card NCAs as downloaded content, as installers expect of an NSP."""
    changed = 0
    for item in _nca_items(items):
        item.f.seek(item.offset)
        encrypted = item.f.read(switch_crypto.NCA_HEADER_LEN)
        header = switch_crypto.read_header(keys, encrypted)
        if header.distribution == switch_crypto.DIST_GAMECARD:
            header.distribution = switch_crypto.DIST_DOWNLOAD
            item.patch = switch_crypto.write_header(keys, header)
            changed += 1
    return changed


def convert(source: str | Path, to: str, *, keys_path: str = "",
            progress: Callable[[int, int], None] | None = None) -> Outcome:
    """Convert a package beside itself.

    Without keys: XCI to NSP, XCZ to XCI/NSP/NSZ, NSZ to NSP. With the
    user's keys file: NSP or NSZ to XCI (title keys go back into each NCA and
    tickets are dropped, as a game card holds them), and XCI/XCZ to NSP/NSZ
    also marks the NCAs as downloaded content, which installers expect.
    Compressing (NSP to NSZ, XCI to XCZ) uses the nsz tool (`switch_nsz`).
    """
    path = Path(source)
    suffix = path.suffix.lower()
    to = "." + str(to).lower().lstrip(".")
    if to not in CONVERSIONS.get(suffix, ()):
        return _failed(path, f"{path.suffix or 'this file'} cannot be converted to {to} "
                             "by the built-in tools")
    target = _target(path, to)
    decompress = to in (".nsp", ".xci")
    keys = None
    note = ""
    try:
        total = path.stat().st_size
        engine = _require_engine() if decompress and suffix in (".nsz", ".xcz") else None
        if (suffix, to) in NEEDS_KEYS:
            keys = switch_crypto.load_keys(keys_path)
        elif suffix in (".xci", ".xcz") and to in (".nsp", ".nsz"):
            if keys_path:
                keys = switch_crypto.load_keys(keys_path)
            else:
                note = ("No keys file is set, so the NCAs still say they came from a game card; "
                        "DBI and Tinfoil install them, other installers may not.")
    except NszError as exc:
        return _failed(path, str(exc))
    except OSError as exc:
        return _failed(path, f"{type(exc).__name__}: {exc.strerror or exc}")

    def writer(out, tick):
        nonlocal note
        with open(path, "rb") as f:
            files, xci = _content(f, path, total)
            if to == ".xci" and xci is not None:
                hashed = {e.name: e.hashed_size for e in xci.files("secure")}
                items = _items(f, files, decompress=True, hashed=hashed)
                return _rebuild_card(f, xci, items, out, engine, tick)
            items = _items(f, files, decompress=decompress)
            if to == ".xci":
                items = _nca_items(items)
                changed = _patch_for_card(items, keys, _tickets(f, files))
                note = (f"Rewrote {changed} NCA header(s) for a game card; their names stay "
                        "as the NSP had them, so they no longer match their contents.") if changed else ""
                return _new_card(items, out, engine, tick)
            if keys is not None and xci is not None:
                changed = _patch_for_download(items, keys)
                if changed:
                    note = f"Marked {changed} NCA(s) as downloaded content for installers."
            return _write_pfs0(items, out, engine, tick)

    outcome = _run(path, target, writer, progress, total_in=total)
    outcome.note = note if outcome.status == "converted" else ""
    return outcome


def verify(source: str | Path, *, progress: Callable[[int, int], None] | None = None) -> Outcome:
    """Hash every NCA in any package (rebuilding NCZs) and check it against its name."""
    started = time.monotonic()
    path = Path(source)
    outcome = Outcome(str(path), "failed")
    try:
        _kind(path)
        total = path.stat().st_size
        outcome.bytes_in = total
        done = 0

        def tick(n: int) -> None:
            nonlocal done
            done += n
            if progress is not None:
                progress(done, total)

        with open(path, "rb") as f:
            files, _ = _content(f, path, total)
            compressed = any(name.lower().endswith(".ncz") for name, _, _ in files)
            engine = _require_engine() if compressed else None
            items = _items(f, files, decompress=True)
            results = [(item.name, _write_item(item, None, engine, tick)[0]) for item in items]
        _check(results, outcome)
        outcome.status = "verified"
    except NszError as exc:
        outcome.error = str(exc)
    except OSError as exc:
        outcome.error = f"{type(exc).__name__}: {exc.strerror or exc}"
    except Exception as exc:  # noqa: BLE001
        outcome.error = f"the file is damaged or truncated ({type(exc).__name__})"
    finally:
        outcome.seconds = round(time.monotonic() - started, 2)
    return outcome


def merge(sources: list[str | Path], stem: str, *, to: str = "nsp", decompress: bool = False,
          keys_path: str = "", progress: Callable[[int, int], None] | None = None) -> Outcome:
    """Put a base game, its updates and its DLC into one package named `stem`.

    Sources can be any mix of NSP, NSZ, XCI and XCZ; a card image gives its
    secure partition. The same file in two sources is kept once. The output
    goes beside the first source. As an NSP it is an NSZ when any part stays
    compressed; DBI, Tinfoil and other installers install every title in it.
    As an XCI (`to="xci"`, which needs the user's keys file) it is a game
    card holding every title, as Switch Army Knife's "update XCI" makes.
    """
    paths = [Path(s) for s in sources]
    first = paths[0] if paths else Path(str(stem))
    name = str(stem).strip()
    to = str(to).lower().lstrip(".")
    if len(paths) < 2:
        return _failed(first, "pick at least two packages to merge")
    if not name or "/" in name or "\\" in name or name.startswith(".") or "\0" in name:
        return _failed(first, "the merged package needs a plain file name")
    if to not in ("nsp", "xci"):
        return _failed(first, "a merge makes an NSP or an XCI")
    note = ""
    with contextlib.ExitStack() as stack:
        try:
            keys = switch_crypto.load_keys(keys_path) if to == "xci" or keys_path else None
            items: list[_Item] = []
            tickets: dict[bytes, bytes] = {}
            seen: dict[str, int] = {}
            total = 0
            for path in paths:
                _kind(path)
                size = path.stat().st_size
                total += size
                f = stack.enter_context(open(path, "rb"))
                files, xci = _content(f, path, size)
                tickets.update(_tickets(f, files) if to == "xci" else {})
                fresh = []
                for item in _items(f, files, decompress=decompress or to == "xci"):
                    key = item.name.lower().rsplit(".", 1)[0]
                    if key in seen:
                        if seen[key] != item.out_size and not item.name.lower().endswith((".nca", ".ncz")):
                            raise PackError(f"{item.name} differs between the packages being merged")
                        continue
                    seen[key] = item.out_size
                    fresh.append(item)
                if keys is not None and xci is not None and to == "nsp":
                    _patch_for_download(fresh, keys)
                items += fresh
            if to == "xci":
                items = _nca_items(items)
                changed = _patch_for_card(items, keys, tickets)
                if changed:
                    note = f"Rewrote {changed} NCA header(s) for a game card."
            compressed = any(i.name.lower().endswith(".ncz") for i in items)
            engine = _require_engine() if any(i.rebuild for i in items) else None
        except NszError as exc:
            return _failed(first, str(exc))
        except OSError as exc:
            return _failed(first, f"{type(exc).__name__}: {exc.strerror or exc}")
        if to == "xci":
            target = first.with_name(name + ".xci")
            outcome = _run(first, target, lambda out, tick: _new_card(items, out, engine, tick),
                           progress, total_in=total)
        else:
            target = first.with_name(name + (".nsz" if compressed else ".nsp"))
            outcome = _run(first, target, lambda out, tick: _write_pfs0(items, out, engine, tick),
                           progress, total_in=total)
        outcome.note = note if outcome.status == "converted" else ""
        return outcome


# ------------------------------------------------------- split and join --

def split(source: str | Path, *, part_size: int = SPLIT_SIZE,
          progress: Callable[[int, int], None] | None = None) -> Outcome:
    """Split a package for a FAT32 SD card into a "<name> split" folder beside it.

    An NSP or NSZ becomes a folder named like the package holding 00, 01, ...
    (set that folder's archive bit when you copy it to the card, so Atmosphère
    reads it as one file). An XCI or XCZ becomes name.xc0, name.xc1, ...
    """
    started = time.monotonic()
    path = Path(source)
    outcome = Outcome(str(path), "failed")
    staged: Path | None = None
    try:
        kind = _kind(path)
        if not MEDIA_UNIT <= part_size <= SPLIT_SIZE or part_size % MEDIA_UNIT:
            raise PackError("the part size must be whole 0x200 units, up to 0xFFFF0000 bytes")
        total = path.stat().st_size
        outcome.bytes_in = total
        if total <= part_size:
            outcome.status = "skipped"
            outcome.error = f"{path.name} already fits on a FAT32 card; there is nothing to split"
            return outcome
        count = -(-total // part_size)
        if count > 10 and kind in ("xci", "xcz"):
            raise PackError("the card image would need more than ten parts")
        folder = path.with_name(f"{path.stem} split")
        if folder.exists() or folder.is_symlink():
            outcome.status, outcome.output = "skipped", str(folder)
            outcome.error = f"{folder.name} already exists; it was left as it is"
            return outcome
        staged = _staging(folder)
        staged.mkdir()
        if kind in ("xci", "xcz"):
            parts = [staged / f"{path.stem}.{kind[:2]}{n}" for n in range(count)]
        else:
            (staged / path.name).mkdir()
            parts = [staged / path.name / f"{n:02d}" for n in range(count)]
        done = 0
        with open(path, "rb") as f:
            for part in parts:
                with open(part, "xb") as out:
                    left = part_size
                    while left and (chunk := f.read(min(CHUNK, left))):
                        out.write(chunk)
                        left -= len(chunk)
                        done += len(chunk)
                        if progress is not None:
                            progress(done, total)
                    out.flush()
                    os.fsync(out.fileno())
        if done != total:
            raise PackError("the file changed while it was being split")
        if folder.exists() or folder.is_symlink():
            raise PackError(f"{folder.name} appeared while splitting; it was left as it is")
        os.replace(staged, folder)
        staged = None
        outcome.bytes_out, outcome.files = done, len(parts)
        outcome.status, outcome.output = "converted", str(folder)
    except NszError as exc:
        outcome.error = str(exc)
    except OSError as exc:
        outcome.error = f"{type(exc).__name__}: {exc.strerror or exc}"
    finally:
        if staged is not None:
            _remove_tree(staged)
        outcome.seconds = round(time.monotonic() - started, 2)
    return outcome


def _remove_tree(root: Path) -> None:
    """Remove a staging folder this module made (files and folders only, no links)."""
    with contextlib.suppress(OSError):
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink():
                _remove_tree(child)
            else:
                child.unlink()
        root.rmdir()


def split_parts(source: str | Path) -> tuple[list[Path], Path]:
    """The parts of a split package and the file they join into.

    `source` is a split NSP folder (named like Game.nsp, holding 00, 01, ...)
    or the first part of a split card image (Game.xc0). Inside a "<name>
    split" folder made by `split`, the joined file goes beside that folder;
    otherwise it goes beside the parts with " joined" added to its name.
    """
    path = Path(source)
    if path.is_dir():
        suffix = path.suffix.lower()
        if suffix not in PACKAGE_SUFFIXES:
            raise PackError("a split NSP folder is named after the package, like Game.nsp")
        parts = sorted((p for p in path.iterdir() if _SPLIT_PART.match(p.name)),
                       key=lambda p: int(p.name))
        if not parts or [int(p.name) for p in parts] != list(range(len(parts))):
            raise PackError("the folder does not hold parts 00, 01, ... in order")
        stem, holder = path.stem, path.parent
    else:
        match = _XCI_PART.search(path.name) or _NSP_PART.search(path.name)
        if not match or match.group(1) != "0":
            raise PackError("pick a split NSP folder or the first part of a card image (.xc0)")
        suffix = {"xc": ".xci", "ns": ".nsp"}[path.suffix[1:3].lower()]
        parts = []
        for n in range(10):
            part = path.with_suffix(f"{path.suffix[:3]}{n}")
            if not part.is_file():
                break
            parts.append(part)
        stem, holder = path.stem, path.parent
    if holder.name.lower().endswith(" split"):
        return parts, holder.parent / f"{stem}{suffix}"
    return parts, holder / f"{stem} joined{suffix}"


def join(source: str | Path, *, progress: Callable[[int, int], None] | None = None) -> Outcome:
    """Join a split package back into one file beside the parts; the parts stay."""
    path = Path(source)
    try:
        parts, target = split_parts(path)
        sizes = [p.stat().st_size for p in parts]
    except NszError as exc:
        return _failed(path, str(exc))
    except OSError as exc:
        return _failed(path, f"{type(exc).__name__}: {exc.strerror or exc}")

    def writer(out, tick):
        for part in parts:
            with open(part, "rb") as f:
                while chunk := f.read(CHUNK):
                    out.write(chunk)
                    tick(len(chunk))
        out.flush()
        out.seek(0)
        total = out.seek(0, os.SEEK_END)
        with open(out.name, "rb") as check:
            if target.suffix.lower() in (".xci", ".xcz"):
                read_xci(check, total)
            else:
                read_pfs0(check, total)
        return []

    return _run(path, target, writer, progress, total_in=sum(sizes))


# --------------------------------------------------------------- firmware --

def extract_firmware(source: str | Path, *,
                     progress: Callable[[int, int], None] | None = None) -> Outcome:
    """Copy a card image's update partition (system firmware) into a folder beside it.

    The folder ("<name> firmware") holds the firmware NCAs as the card has
    them, ready for Daybreak or an emulator's firmware installer.
    """
    started = time.monotonic()
    path = Path(source)
    outcome = Outcome(str(path), "failed")
    staged: Path | None = None
    try:
        if path.suffix.lower() not in (".xci", ".xcz"):
            raise PackError("only card images (.xci, .xcz) carry firmware")
        total = path.stat().st_size
        folder = path.with_name(f"{path.stem} firmware")
        if folder.exists() or folder.is_symlink():
            outcome.status, outcome.output = "skipped", str(folder)
            outcome.error = f"{folder.name} already exists; it was left as it is"
            return outcome
        with open(path, "rb") as f:
            xci = read_xci(f, total)
            files = xci.files("update")
            if not files:
                raise PackError("this card carries no firmware update")
            size = sum(e.size for e in files)
            outcome.bytes_in = size
            staged = _staging(folder)
            staged.mkdir()
            done = 0
            results = []
            for entry in files:
                digest = hashlib.sha256()
                with open(staged / entry.name, "xb") as out:
                    window = _Window(f, entry.offset, entry.size)
                    while part := window.read(CHUNK):
                        digest.update(part)
                        out.write(part)
                        done += len(part)
                        if progress is not None:
                            progress(done, size)
                    out.flush()
                    os.fsync(out.fileno())
                results.append((entry.name, digest.hexdigest()))
        _check(results, outcome)
        outcome.bytes_out = done
        if folder.exists() or folder.is_symlink():
            raise PackError(f"{folder.name} appeared while extracting; it was left as it is")
        os.replace(staged, folder)
        staged = None
        outcome.status, outcome.output = "converted", str(folder)
    except NszError as exc:
        outcome.error = str(exc)
    except OSError as exc:
        outcome.error = f"{type(exc).__name__}: {exc.strerror or exc}"
    finally:
        if staged is not None:
            _remove_tree(staged)
        outcome.seconds = round(time.monotonic() - started, 2)
    return outcome
