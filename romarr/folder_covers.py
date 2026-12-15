"""Box art for folder-library games, read back from what is already on disk.

A RomM, Gaseous or Jellyfin library hands ROMarr a cover URL with every game.
A plain folder has no server to ask, so its Library cards were always blank,
even after ROMarr's own media scrape (#542) had saved the art beside the ROMs.

This module finds that art again, in the two layouts the scraper writes and
the frontends read:

* **EmulationStation / RetroBat / Batocera**: `<system>/images/<rom>-thumb.*`
  beside the ROMs, and whatever `<system>/gamelist.xml` points a game at
  (`<thumbnail>`, `<boxart>` or `<image>`), which covers art from Skraper and
  other scrapers that name files their own way.
* **ES-DE**: `downloaded_media/<system>/covers/<rom>.*`.

It never fetches anything: a game with no art on disk stays blank here, and
the Scrape media run is the bounded, quota-aware way to fill the gaps.

Path safety: a candidate is served only when it resolves to a regular file
inside the library root or its media root, has an image extension, is not
larger than `MAX_IMAGE_BYTES`, and its first bytes are an image. A
`gamelist.xml` entry such as `../../etc/passwd` or an absolute path elsewhere
is dropped, not followed. Callers look games up by an opaque key, never by a
path the client supplies.

Disk reads are cached per directory and revalidated by its modification
time, so a page of 120 cards costs a handful of `stat` calls rather than
hundreds, which matters on a network share.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import xml.etree.ElementTree as ET
from collections import OrderedDict
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import scrape_media
from .file_reports import _PinnedLibrary
from .libraries import FolderLibrary

IMAGE_EXTENSIONS = scrape_media.IMAGE_EXTENSIONS
MAX_IMAGE_BYTES = scrape_media.MAX_IMAGE_BYTES
#: A gamelist larger than this is not read for art (the largest real ones,
#: for full arcade sets, are a few MB).
MAX_GAMELIST_BYTES = 32 * 1024 * 1024
#: Gamelist elements that point at box art, best first.
GAMELIST_TAGS = ("thumbnail", "boxart", "image")
#: How far above the launch file a game's own name is looked for: a game
#: folder's launch file sits one or two levels inside it.
MAX_ANCESTORS = 3
CONTENT_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif",
                 ".webp": "image/webp"}


def cover_key(game_id: str, library_id: str = "") -> str:
    """The opaque key, scoped to the source library as well as the game."""
    identity = json.dumps((library_id, str(game_id)), ensure_ascii=True)
    return hashlib.sha256(identity.encode("ascii")).hexdigest()[:20]


def _location(candidate: Path, roots: tuple[Path, ...]) -> tuple[Path, Path] | None:
    """Return the scoped root and path, checking the lexical boundary first."""
    try:
        path = Path(candidate).absolute()
        if ".." in path.parts or not any(path == root or path.is_relative_to(root)
                                         for root in roots):
            return None
        path = path.resolve(strict=True)
        for root in roots:
            if path == root or path.is_relative_to(root):
                return root, path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _read(location: tuple[Path, Path], cap: int, *, head_only: bool = False):
    """Read a bounded regular file through the established native filesystem pins."""
    root, path = location
    try:
        with _PinnedLibrary(root) as pinned:
            with pinned.open(pinned.parent(path.relative_to(root).as_posix())) as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= cap:
                    return None
                data = handle.read(16 if head_only else cap + 1)
                pinned.validate()
                return (data, info) if len(data) <= cap else None
    except (OSError, RuntimeError, ValueError):
        return None


class _Bounded(OrderedDict):
    """A small least-recently-used map."""

    def __init__(self, size: int):
        super().__init__()
        self.size = size

    def put(self, key, value):
        self[key] = value
        self.move_to_end(key)
        while len(self) > self.size:
            self.popitem(last=False)

    def hit(self, key):
        value = self.get(key)
        if value is not None:
            self.move_to_end(key)
        return value


class CoverIndex:
    """Finds the cover image on disk for a folder-library game.

    Thread-safe; one instance serves every folder library.
    """

    def __init__(self, max_dirs: int = 2048, max_gamelists: int = 256):
        self._lock = threading.Lock()
        self._dirs = _Bounded(max_dirs)          # dir -> (mtime_ns, {casefold name: name})
        self._lists = _Bounded(max_gamelists)    # gamelist -> (mtime_ns, size, {key: [rel]})

    # -- cached disk reads --------------------------------------------------

    def _names(self, directory: Path, roots: tuple[Path, ...]) -> dict[str, str]:
        """A directory's entries by case-folded name; empty when it is absent."""
        located = _location(directory, roots)
        if located is None:
            return {}
        directory = located[1]
        key = str(directory)
        try:
            mtime = directory.stat().st_mtime_ns
        except OSError:
            with self._lock:
                self._dirs.pop(key, None)
            return {}
        with self._lock:
            cached = self._dirs.hit(key)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        names: dict[str, str] = {}
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    names.setdefault(entry.name.casefold(), entry.name)
        except OSError:
            return {}
        with self._lock:
            self._dirs.put(key, (mtime, names))
        return names

    def _gamelist(self, directory: Path, roots: tuple[Path, ...]) -> dict[str, list[str]]:
        """`directory/gamelist.xml` as {case-folded game path: [art paths]}.

        Both sides are relative to `directory`, normalised. A file that is too
        big, declares a DOCTYPE or ENTITY, or does not parse gives nothing.
        """
        names = self._names(directory, roots)
        actual = names.get("gamelist.xml")
        if not actual:
            return {}
        located = _location(directory / actual, roots)
        if located is None:
            return {}
        path = located[1]
        try:
            st = path.stat()
        except OSError:
            return {}
        with self._lock:
            cached = self._lists.hit(str(path))
        if cached is not None and cached[:2] == (st.st_mtime_ns, st.st_size):
            return cached[2]
        art: dict[str, list[str]] = {}
        raw = _read(located, MAX_GAMELIST_BYTES) if st.st_size <= MAX_GAMELIST_BYTES else None
        if raw is not None:
            try:
                root = scrape_media.parse_gamelist(raw[0].decode("utf-8", errors="replace"))
            except (OSError, ValueError, ET.ParseError):
                root = None
            for game in (root.iter("game") if root is not None else ()):
                rom = _relative(game.findtext("path"))
                if not rom:
                    continue
                found = [rel for tag in GAMELIST_TAGS
                         if (rel := _relative(game.findtext(tag)))]
                if found:
                    art.setdefault(os.path.normpath(rom).casefold(), found)
        with self._lock:
            self._lists.put(str(path), (st.st_mtime_ns, st.st_size, art))
        return art

    # -- lookup -------------------------------------------------------------

    def _named(self, folder: Path, base: str, roots: tuple[Path, ...]):
        """`folder/<base>.<image ext>`, matched without regard to case."""
        names = self._names(folder, roots)
        for ext in IMAGE_EXTENSIONS:
            actual = names.get(f"{base}{ext}".casefold())
            if actual:
                yield folder / actual

    def candidates(self, launch: Path, library_root: Path, media_root: Path | None,
                   roots: tuple[Path, ...]):
        """Every place art for this game could be, best first."""
        parts = launch.relative_to(library_root).parts
        platform_parts = FolderLibrary._under_platforms(parts[:-1])
        if not platform_parts:
            return
        platform = platform_parts[0]
        platform_depth = 2 if parts[0] == "roms" and len(parts) > 2 else 1
        system_dir = library_root.joinpath(*parts[:platform_depth])
        game_depth = platform_depth + 1
        if parts[platform_depth:game_depth] == ("roms",):
            game_depth += 1
        entries = [launch]
        for parent in list(launch.parents)[:MAX_ANCESTORS]:
            if parent == system_dir or not parent.is_relative_to(system_dir):
                break
            if len(parent.parts) >= len(library_root.parts) + game_depth:
                entries.append(parent)
        if len(parts) > game_depth:
            game = library_root.joinpath(*parts[:game_depth])
            if game not in entries:
                entries.append(game)
        folders = tuple(dict.fromkeys([entry.parent for entry in entries] + [system_dir]))
        tested = set()
        for entry in entries:
            for listing in folders:
                if entry == listing or not entry.is_relative_to(listing):
                    continue
                rel = os.path.normpath(str(entry.relative_to(listing))).casefold()
                for art in self._gamelist(listing, roots).get(rel, ()):
                    yield listing / art
        for entry in entries:
            stem = entry.stem if entry == launch else entry.name
            for folder in dict.fromkeys((entry.parent, system_dir)):
                key = (folder, stem)
                if key not in tested:
                    tested.add(key)
                    yield from self._named(folder / "images", f"{stem}-thumb", roots)
        if media_root is not None:
            for stem in dict.fromkeys(entry.stem if entry == launch else entry.name
                                      for entry in entries):
                yield from self._named(media_root / platform / "covers", stem, roots)

    def find(self, launch: Path, library_root: Path,
             media_root: Path | None = None) -> Path | None:
        """The first candidate that is a safe image file, or None."""
        try:
            original_root = Path(library_root).absolute()
            launch = Path(launch).absolute()
            relative = launch.relative_to(original_root)
            if not relative.parts or ".." in relative.parts:
                return None
            library_root = original_root.resolve(strict=True)
            launch = library_root / relative
        except (OSError, RuntimeError, ValueError):
            return None
        roots = [library_root]
        if media_root is not None:
            try:
                media_root = Path(media_root).resolve(strict=True)
                roots.append(media_root)
            except (OSError, RuntimeError, ValueError):
                media_root = None
        scope = tuple(roots)
        for candidate in self.candidates(launch, library_root, media_root, scope):
            located = _image_location(candidate, scope)
            if located is None:
                continue
            checked = _read(located, MAX_IMAGE_BYTES, head_only=True)
            if checked is not None and scrape_media.sniff_image(checked[0]):
                return located[1]
        return None


def _relative(value: str | None) -> str:
    """A normalised gamelist path scoped to the directory holding the list."""
    text = str(value or "").strip().replace(chr(92), "/")
    path = PurePosixPath(text)
    if (not path.parts or path.is_absolute() or PureWindowsPath(text).drive
            or ".." in path.parts or any(":" in part or chr(0) in part for part in path.parts)):
        return ""
    return str(Path(*path.parts))


def _image_location(candidate: Path, roots: tuple[Path, ...]) -> tuple[Path, Path] | None:
    located = _location(candidate, roots)
    if located is not None and located[1].suffix.lower() in IMAGE_EXTENSIONS:
        return located
    return None


def read_image(path: Path, roots: tuple[Path, ...]) -> tuple[bytes, str] | None:
    """Read a verified cover from its pinned configured root."""
    located = _image_location(path, roots)
    checked = _read(located, MAX_IMAGE_BYTES) if located is not None else None
    if checked is None:
        return None
    data, _ = checked
    ext = scrape_media.sniff_image(data[:16])
    return (data, CONTENT_TYPES[ext]) if ext else None
