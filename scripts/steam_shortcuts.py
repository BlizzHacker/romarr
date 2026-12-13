#!/usr/bin/env python3
"""Preview or create an offline merged COPY of Steam shortcuts.vdf."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import unicodedata
import zipfile

MAX_INPUT = 16 * 1024 * 1024
MAX_ADDITIONS = 2_000
MANIFEST = "romarr-steam-shortcuts.json"
FIXED_TYPES = {2: 4, 3: 4, 4: 4, 6: 4, 7: 8, 10: 8}
BASE = {"native": "/usr/bin/retroarch", "flatpak": "/usr/bin/flatpak"}


@dataclass
class Field:
    kind: int
    value: bytes | Container


@dataclass
class Container:
    fields: dict[bytes, Field]
    end: int


class Reader:
    """Validate binary KeyValues v1 and capture exact object boundary offsets."""

    def __init__(self, data: bytes):
        if not 0 < len(data) <= MAX_INPUT:
            raise ValueError("Copied VDF has an unsupported size")
        self.data, self.pos, self.fields = data, 0, 0

    def take(self, size: int) -> bytes:
        end = self.pos + size
        if end > len(self.data):
            raise ValueError("Truncated copied VDF")
        out = self.data[self.pos:end]
        self.pos = end
        return out

    def text(self, *, wide=False) -> bytes:
        start = self.pos
        if wide:
            for end in range(start, len(self.data) - 1, 2):
                if self.data[end:end+2] == b"\0\0":
                    self.pos = end + 2
                    return self.data[start:end]
        else:
            end = self.data.find(b"\0", start)
            if end >= 0:
                self.pos = end + 1
                return self.data[start:end]
        raise ValueError("Unterminated copied VDF string")

    def object(self, depth=0) -> Container:
        if depth > 32:
            raise ValueError("Copied VDF nesting is too deep")
        fields = {}
        while True:
            kind = self.take(1)[0]
            if kind == 8:
                return Container(fields, self.pos - 1)
            name = self.text().lower()
            self.fields += 1
            if not name or len(name) > 4096 or self.fields > 200_000:
                raise ValueError("Copied VDF exceeds the supported field limits")
            if name in fields:
                raise ValueError("Duplicate field in copied VDF")
            if kind == 0:
                value = self.object(depth + 1)
            elif kind in (1, 5):
                value = self.text(wide=kind == 5)
            elif kind in FIXED_TYPES:
                value = self.take(FIXED_TYPES[kind])
            else:
                raise ValueError(f"Unsupported binary VDF value type {kind}; nothing was written")
            fields[name] = Field(kind, value)


def _required(obj: Container, key: bytes, kind: int):
    field = obj.fields.get(key)
    if field is None or field.kind != kind:
        raise ValueError("Invalid shortcut record in copied VDF")
    return field.value


def _identity(name: bytes, exe: bytes, options: bytes) -> tuple[bytes, bytes, bytes]:
    bare = exe[1:-1] if exe.startswith(b'"') and exe.endswith(b'"') else exe
    return name, bare, options


def inspect_vdf(data: bytes):
    """Validate every shortcut record without rewriting its existing bytes."""
    reader = Reader(data)
    root = reader.object()
    if reader.pos != len(data):
        raise ValueError("Trailing bytes in copied VDF")
    shortcuts = _required(root, b"shortcuts", 0)
    seen_ids, seen_identity = set(), set()
    max_index = -1
    for key, field in shortcuts.fields.items():
        if (field.kind != 0 or not re.fullmatch(rb"0|[1-9][0-9]{0,9}", key)
                or int(key) >= 2**31 - 1):
            raise ValueError("Invalid shortcut key in copied VDF")
        entry = field.value
        max_index = max(max_index, int(key))
        appid = struct.unpack("<I", _required(entry, b"appid", 2))[0]
        name, exe = (_required(entry, field, 1) for field in (b"appname", b"exe"))
        options = _required(entry, b"launchoptions", 1) if b"launchoptions" in entry.fields else b""
        identity = _identity(name, exe, options)
        if not name or not exe or appid in seen_ids or identity in seen_identity:
            raise ValueError("Copied VDF contains duplicate or incomplete shortcut records")
        seen_ids.add(appid)
        seen_identity.add(identity)
    return shortcuts, max_index + 1, seen_ids, seen_identity


def _safe_text(value, limit: int) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= limit
            and not any(unicodedata.category(char).startswith("C") or char in "\u2028\u2029"
                        for char in value))


def _path(value, *, core=False) -> str:
    # Steam runs LaunchOptions through a shell. Reject expansion and field
    # codes instead of trying to escape every Steam and shell parser layer.
    if not _safe_text(value, 4096) or any(c in value for c in '"\\$%' + chr(96)):
        raise ValueError("Export path contains unsupported shell or Steam field-code characters")
    p = PurePosixPath(value)
    if p.anchor != "/" or p == PurePosixPath("/") or ".." in p.parts or p.as_posix() != value:
        raise ValueError("Export path must be a normalized absolute Deck filesystem path")
    if core and not re.fullmatch(r"[A-Za-z0-9_-]+_libretro\.so", p.name):
        raise ValueError("Export does not name an installed Libretro .so")
    return value


def _str(name: str, value: str) -> bytes:
    return b"\x01" + name.encode() + b"\0" + value.encode() + b"\0"


def _int(name: str, value: int) -> bytes:
    return b"\x02" + name.encode() + b"\0" + struct.pack("<I", value)


def new_entry(index: int, appid: int, name: str, exe: str, options: str) -> bytes:
    """Emit only the expected Steam fields, never arbitrary manifest commands."""
    return (b"\0" + str(index).encode() + b"\0" + _int("appid", appid)
            + _str("AppName", name) + _str("Exe", f'"{exe}"')
            + _str("StartDir", '"/usr/bin"') + _str("icon", "")
            + _str("ShortcutPath", "") + _str("LaunchOptions", options)
            + _int("IsHidden", 0) + _int("AllowDesktopConfig", 1)
            + _int("AllowOverlay", 1) + _int("OpenVR", 0) + _int("Devkit", 0)
            + _str("DevkitGameID", "") + _int("LastPlayTime", 0) + _str("FlatpakAppID", "")
            + b"\0tags\0" + _str("0", "ROMarr") + b"\x08\x08")


def _dedup_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("Duplicate field in ROMarr Deck export")
        out[key] = value
    return out


def read_manifest(archive: Path) -> dict:
    """Read only the enclosed manifest; never extract or run archive contents."""
    if archive.stat().st_size > MAX_INPUT:
        raise ValueError("ROMarr Deck ZIP is too large")
    with zipfile.ZipFile(archive) as bundle:
        files = bundle.infolist()
        if len(files) > MAX_ADDITIONS + 2 or len({f.filename for f in files}) != len(files):
            raise ValueError("ROMarr Deck ZIP has duplicate members or too many files")
        info = bundle.getinfo(MANIFEST)
        if not 1 <= info.file_size <= MAX_INPUT:
            raise ValueError("ROMarr Deck manifest has unsupported size")
        return json.loads(bundle.read(info), object_pairs_hook=_dedup_object)


def merge(data: bytes, manifest: dict) -> tuple[bytes, dict]:
    """Insert only new entries and independently revalidate the result."""
    if (not isinstance(manifest, dict) or set(manifest) != {"version", "profile", "core", "entries"}
            or type(manifest["version"]) is not int or manifest["version"] != 1
            or not isinstance(manifest["profile"], str) or manifest["profile"] not in BASE
            or not isinstance(manifest["entries"], list) or len(manifest["entries"]) > MAX_ADDITIONS):
        raise ValueError("Unsupported ROMarr Deck manifest")
    core = _path(manifest["core"], core=True)
    profile = manifest["profile"]
    exe = BASE[profile]
    shortcuts, index, ids, identities = inspect_vdf(data)
    if index + len(manifest["entries"]) >= 2**31 - 1:
        raise ValueError("Copied VDF shortcut indexes leave no room to append")
    added, skipped, seen_roms, chunks = [], [], set(), []
    for row in manifest["entries"]:
        if not isinstance(row, dict) or set(row) != {"name", "rom"} or not _safe_text(row["name"], 240):
            raise ValueError("Malformed ROMarr Deck entry")
        name, rom = row["name"], _path(row["rom"])
        prefix = "run org.libretro.RetroArch " if profile == "flatpak" else ""
        options = f'{prefix}-L "{core}" "{rom}"'
        identity = _identity(name.encode(), exe.encode(), options.encode())
        if rom in seen_roms:
            raise ValueError("Duplicate shortcut in ROMarr Deck export")
        seen_roms.add(rom)
        if identity in identities:
            skipped.append(name)
            continue
        summary = b"\0".join(identity)
        # Offline candidate: Steam does not guarantee its own IDs are derived
        # from Exe/AppName. Never rewrite original IDs or claim these are official.
        appid = int.from_bytes(hashlib.sha256(summary).digest()[:4], "little") | 0x80000000
        if appid in ids:
            raise ValueError("Offline shortcut ID collides with an existing ID; no result was written")
        ids.add(appid)
        chunks.append(new_entry(index, appid, name, exe, options))
        added.append(name)
        index += 1
    merged = data[:shortcuts.end] + b"".join(chunks) + data[shortcuts.end:]
    inspect_vdf(merged)
    return merged, {"added": added, "already_present": skipped,
                    "input_sha256": hashlib.sha256(data).hexdigest(),
                    "result_sha256": hashlib.sha256(merged).hexdigest()}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("copied_vdf", type=Path, help="a backup COPY of Steam's shortcuts.vdf")
    parser.add_argument("romarr_deck_zip", type=Path)
    parser.add_argument("--output", type=Path, help="new file ending in .merged.vdf; omit to preview")
    args = parser.parse_args(argv)
    try:
        if args.output and not args.output.name.lower().endswith(".merged.vdf"):
            raise ValueError("The output filename must end in .merged.vdf")
        with args.copied_vdf.open("rb") as source:
            original = source.read(MAX_INPUT + 1)
        output, summary = merge(original, read_manifest(args.romarr_deck_zip))
        if args.output:
            with args.output.open("xb") as destination:
                destination.write(output)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    except (KeyError, OSError, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
        print(f"Cannot build a Steam shortcut preview: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
