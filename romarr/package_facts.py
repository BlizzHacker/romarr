"""What a game package says about itself: its title ID and its version.

A file name is a claim, and scene names often leave the title ID out. Two
kinds of package carry it in the clear:

* NSP and NSZ (Switch): the file table names the ticket, which starts with the
  title ID, and in many dumps there is a ``.cnmt.xml`` with the title ID and
  version. The game's own data is encrypted and is not opened.
* PKG (PS4): the header has the content ID, and ``param.sfo`` the
  application version.

Downloads are not trusted: only a loose file is opened, only its table and
those small records are read, and a table no real package has is refused. A
package that is damaged, or holds more than one title, states nothing.
"""
from __future__ import annotations

import os
import re
import stat
import struct
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Callable

from . import game_packages
from .switch_nsz import NszError, read_pfs0
from .titled import base_tid_of, classify_tid
from .update_versions import Holdings, Version, app_version, stated_version, title_version

#: Limits on a file table and its records, far above what packages have: a
#: Switch one holds some twenty files with names of 41 characters.
_MAX_FILES, _MAX_NAMES, _MAX_RECORD = 1024, 64 * 1024, 1024 * 1024
_TICKET = re.compile(r"([0-9a-f]{16})[0-9a-f]{16}\.tik", re.I)
_META_ID = re.compile(rb"<Id>\s*0x([0-9a-fA-F]{16})\s*</Id>")
_META_VERSION = re.compile(rb"<Version>\s*(\d{1,10})\s*</Version>")
_PARAM_SFO = 0x1000


@dataclass(frozen=True)
class PackageFacts:
    """A package's title ID family, role, version and full Switch title ID.

    Each is empty when the package does not say.
    """

    family: str = ""
    role: str = ""
    version: Version | None = None
    title_id: str = ""


NOTHING = PackageFacts()


def _record(handle, offset: int, size: int, total: int) -> bytes:
    """One small record, or b"" when it is too large or not all there."""
    if not 0 < size <= _MAX_RECORD or offset + size > total:
        return b""
    handle.seek(offset)
    return handle.read(size)


def _switch(handle, total: int) -> PackageFacts:
    """The one title an NSP or NSZ holds."""
    head = handle.read(16)
    if len(head) < 16 or head[:4] != b"PFS0":
        return NOTHING
    files, names = struct.unpack_from("<II", head, 4)
    if files > _MAX_FILES or names > _MAX_NAMES:
        return NOTHING
    try:
        entries = read_pfs0(handle, total).entries
    except (NszError, ValueError):
        return NOTHING
    # One `.cnmt.nca` per title: a merged base and update may carry the
    # ticket of only one of them.
    if sum(entry.name.lower().endswith((".cnmt.nca", ".cnmt.ncz")) for entry in entries) > 1:
        return NOTHING
    ids = {found.group(1).lower() for entry in entries
           if (found := _TICKET.fullmatch(entry.name))}
    version = None
    records = [entry for entry in entries if entry.name.lower().endswith(".cnmt.xml")]
    if len(records) == 1:
        text = _record(handle, records[0].offset, records[0].size, total)
        if found := _META_ID.search(text):
            ids.add(found.group(1).decode("ascii").lower())
            if number := _META_VERSION.search(text):
                version = title_version(int(number.group(1)))
    title_id = ids.pop() if len(ids) == 1 else ""
    role = classify_tid(title_id)
    if role not in game_packages.PARTS:
        return NOTHING
    return PackageFacts(base_tid_of(title_id), role, version, title_id)


def _sfo_text(data: bytes, wanted: bytes) -> str:
    """One text value from a ``param.sfo``, or ""."""
    if data[:4] != b"\0PSF" or len(data) < 20:
        return ""
    keys, values, count = struct.unpack_from("<III", data, 8)
    for start in range(20, min(len(data) - 15, 20 + 16 * count), 16):
        key_at, _kind, length, _room, value_at = struct.unpack_from("<HHIII", data, start)
        if data[keys + key_at:keys + key_at + len(wanted) + 1] == wanted + b"\0":
            value = data[values + value_at:values + value_at + min(length, 64)]
            return value.split(b"\0", 1)[0].decode("ascii", "replace")
    return ""


def _ps4(handle, total: int) -> PackageFacts:
    """The title and application version of a PS4 package."""
    head = handle.read(game_packages.HEADER_SIZE)
    header = game_packages.parse_header(head)
    if header is None:
        return NOTHING
    version = None
    count, table = struct.unpack_from(">I4xI", head, 0x10)
    if header.role != game_packages.DLC and count <= _MAX_FILES:
        rows = _record(handle, table, 32 * count, total)
        for start in range(0, len(rows), 32):
            kind, offset, size = struct.unpack_from(">I12xII", rows, start)
            if kind == _PARAM_SFO:
                stated = re.fullmatch(r"(\d{2})\.(\d{2})", _sfo_text(
                    _record(handle, offset, size, total), b"APP_VER"))
                version = app_version(*stated.groups()) if stated else None
                break
    return PackageFacts(game_packages.title_id(header.content_id), header.role, version)


def of_file(path: Path, platform_slug: str) -> PackageFacts:
    """What the package at `path` says; a link or special file is not opened."""
    name = game_packages.real_name(Path(path).name).lower()
    if platform_slug in ("switch", "switch-2") and name.endswith((".nsp", ".nsz")):
        read = _switch
    elif platform_slug == "ps4" and name.endswith(".pkg"):
        read = _ps4
    else:
        return NOTHING
    try:
        found = os.lstat(path)
        if not stat.S_ISREG(found.st_mode):
            return NOTHING
        with open(path, "rb") as handle:
            return read(handle, found.st_size)
    except OSError:
        return NOTHING


def of_member(source, name: str, platform_slug: str) -> PackageFacts:
    """What a download's member says, when it is a file of its own on disk.

    One inside an archive states nothing: reading it means unpacking it. Read
    once for each `source`, which lasts for one preview or import.
    """
    known = source.__dict__.setdefault("_package_facts", {})
    if name not in known:
        loose = getattr(source, "loose_path", None)
        path = loose(name) if loose is not None else None
        known[name] = NOTHING if path is None else of_file(path, platform_slug)
    return known[name]


def with_name(facts: PackageFacts, name: str, platform_slug: str, wanted: str = "") -> PackageFacts:
    """`facts`, with what the package did not say taken from its file name."""
    name = game_packages.real_name(str(name).replace("\\", "/").rsplit("/", 1)[-1])
    family, role = game_packages.identify(name, platform_slug)
    if facts.family and family and family != facts.family:
        return facts                # the name is about another title
    return PackageFacts(facts.family or family, facts.role or role,
                        facts.version or stated_version(Path(name).stem, wanted, platform_slug),
                        facts.title_id)


# -- packages in the library -------------------------------------------------

def filed_facts(path: Path, platform_slug: str, wanted: str = "") -> PackageFacts:
    """Facts for a package in the library, opened only when its name is not enough."""
    named = with_name(NOTHING, path.name, platform_slug, wanted)
    if named.family and named.role and named.version is not None:
        return named
    return with_name(of_file(path, platform_slug), path.name, platform_slug, wanted)


def filed_role(path: Path, game: str, platform_slug: str) -> str:
    """BASE, UPDATE or DLC for a filed package: its own word before its name's."""
    return (of_file(path, platform_slug).role
            or game_packages.imported_role(path, game, platform_slug))


def _bare(name: str) -> str:
    """A folder or file name without its bracketed IDs, versions and regions."""
    return re.sub(r"[\[(][^\])]*[\])]", " ", name)


def _files(folder: Path) -> list[Path]:
    """The regular files directly in `folder`, links and hidden names left out."""
    try:
        with os.scandir(folder) as entries:
            return sorted(Path(entry.path) for entry in entries
                          if not entry.name.startswith(".") and entry.is_file(follow_symlinks=False))
    except OSError:
        return []


def library_holdings(platform_dir: Path, platform, same_game: Callable[[str], bool],
                     game: str = "", family: str = "") -> Holdings:
    """What the library has of one game: its base title IDs and update versions.

    `same_game` says whether a name is the game's. The folder whose base has
    the title ID `family` counts too, whatever it is called. Reads one listing
    of the platform folder, the game's own folders, and the start of a package
    whose name does not say enough.
    """
    slug, have = platform.slug, Holdings()
    suffixes = tuple(e.lower() for e in platform.extensions)
    folders, loose = [], []
    try:
        with os.scandir(platform_dir) as entries:
            for entry in islice(entries, game_packages.MAX_SCAN_FOLDERS):
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if same_game(_bare(entry.name)):
                        folders.append(Path(entry.path))
                elif entry.name.lower().endswith(suffixes):
                    stem = _bare(Path(entry.name).stem)
                    if same_game(stem) or same_game(game_packages.title_before_parts(stem)):
                        loose.append(Path(entry.path))
    except OSError:
        return have

    def add(group: list[Path], one_game: bool) -> None:
        """Count one folder's packages, or the loose ones."""
        bases, versions = set(), []
        for path in group:
            if not path.name.lower().endswith(suffixes):
                continue
            facts = filed_facts(path, slug, game)
            role = facts.role or game_packages.imported_role(path, game, slug)
            if role == game_packages.BASE:
                bases.add(facts.family)
            elif role == game_packages.UPDATE and facts.version is not None:
                versions.append((facts.family, facts.version))
        # An update that names no ID belongs to the one base it is filed with.
        shared = next(iter(bases)) if one_game and len(bases) == 1 else ""
        have.bases |= bases
        for owner, version in versions:
            have.updates.setdefault(owner or shared, []).append(version)

    updates = game_packages.PART_FOLDERS[game_packages.UPDATE]
    add(loose, False)
    for folder in folders:
        add(_files(folder) + _files(folder / updates), True)
    if family and family not in have.bases:
        own = game_packages.existing_game_folder(platform_dir, family, slug, platform.extensions)
        if own:
            folder = Path(platform_dir) / own
            add(_files(folder) + _files(folder / updates), True)
    return have
