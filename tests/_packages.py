"""Small stand-ins for game packages: real tables and records, no game data."""
from __future__ import annotations

import struct
from pathlib import Path


def nsp(title_id: str, version: int | None = None, *, ticket: bool = True,
        kind: str = "Patch", extra: list[tuple[str, bytes]] = ()) -> bytes:
    """An NSP whose ticket and, with `version`, `.cnmt.xml` name one title."""
    files = [("0" * 32 + ".nca", b"encrypted")]
    if ticket:
        files.append((f"{title_id}{'0' * 15}5.tik", b"ticket"))
    if version is not None:
        files.append(("a" * 32 + ".cnmt.xml",
                      f"<?xml version=\"1.0\"?>\n<ContentMeta>\n  <Type>{kind}</Type>\n"
                      f"  <Id>0x{title_id}</Id>\n  <Version>{version}</Version>\n"
                      "</ContentMeta>".encode()))
    files += extra
    names, entries, data = b"", b"", b""
    for name, body in files:
        entries += struct.pack("<QQII", len(data), len(body), len(names), 0)
        names += name.encode() + b"\0"
        data += body
    return b"PFS0" + struct.pack("<III", len(files), len(names), 0) + entries + names + data


def sfo(**values: str) -> bytes:
    """A `param.sfo` holding text values."""
    keys, body, rows = b"", b"", b""
    for key, value in values.items():
        raw = value.encode() + b"\0"
        rows += struct.pack("<HHIII", len(keys), 0x204, len(raw), len(raw), len(body))
        keys += key.encode() + b"\0"
        body += raw
    start = 20 + len(rows)
    return b"\0PSF" + struct.pack("<IIII", 0x101, start, start + len(keys), len(values)) + rows + keys + body


def ps4_pkg(serial: str, version: str, *, content_type: int = 0x1A,
            flags: int = 0x40000000) -> bytes:
    """A PS4 package: header, entry table and `param.sfo`."""
    record = sfo(APP_VER=version, CATEGORY="gp")
    table = 0x100
    head = bytearray(table)
    head[:4] = b"\x7fCNT"
    struct.pack_into(">I", head, 0x10, 1)
    struct.pack_into(">I", head, 0x18, table)
    head[0x40:0x64] = f"UP0000-{serial}_00-0000000000000000".encode()
    struct.pack_into(">II", head, 0x74, content_type, flags)
    entry = struct.pack(">6I8x", 0x1000, 0, 0, 0, table + 32, len(record))
    return bytes(head) + entry + record


def write(path: Path, data: bytes) -> Path:
    """Write a fixture file, making its folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
