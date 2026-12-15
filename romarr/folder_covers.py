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
import os
import threading
import xml.etree.ElementTree as ET
from collections import OrderedDict
from pathlib import Path

from . import scrape_media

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


def cover_key(game_id: str) -> str:
    """The opaque key a cover URL carries instead of the game's file path."""
    return hashlib.sha1(str(game_id).encode("utf-8", "surrogatepass")).hexdigest()[:20]


def _within(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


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

    def _names(self, directory: Path) -> dict[str, str]:
        """A directory's entries by case-folded name; empty when it is absent."""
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

    def _gamelist(self, directory: Path) -> dict[str, list[str]]:
        """`directory/gamelist.xml` as {case-folded game path: [art paths]}.

        Both sides are relative to `directory`, normalised. A file that is too
        big, declares a DOCTYPE or ENTITY, or does not parse gives nothing.
        """
        names = self._names(directory)
        actual = names.get("gamelist.xml")
        if not actual:
            return {}
        path = directory / actual
        try:
            st = path.stat()
        except OSError:
            return {}
        with self._lock:
            cached = self._lists.hit(str(path))
        if cached is not None and cached[:2] == (st.st_mtime_ns, st.st_size):
            return cached[2]
        art: dict[str, list[str]] = {}
        if st.st_size <= MAX_GAMELIST_BYTES:
            try:
                root = scrape_media._read_gamelist(path)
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

    def _named(self, folder: Path, base: str) -> Path | None:
        """`folder/<base>.<image ext>`, matched without regard to case."""
        names = self._names(folder)
        for ext in IMAGE_EXTENSIONS:
            actual = names.get(f"{base}{ext}".casefold())
            if actual:
                return folder / actual
        return None

    def candidates(self, launch: Path, library_root: Path, media_root: Path | None):
        """Every place art for this game could be, best first (unchecked)."""
        launch = Path(launch)
        root = Path(library_root)
        # The launch file, then each folder above it that could be the game
        # (`psx/Game/disc.cue` is the game `psx/Game`), stopping above the
        # platform folder and never leaving the library root.
        entries = [launch]
        for parent in launch.parents:
            if (len(entries) > MAX_ANCESTORS or parent == root
                    or root not in parent.parents or parent.parent == root):
                break
            entries.append(parent)
        folders = [entry.parent for entry in entries]
        for entry in entries:
            directory = entry.parent
            # A gamelist in this folder or any above it, up to the platform,
            # may list the entry by its path relative to that gamelist.
            for listing in folders[folders.index(directory):]:
                rel = os.path.normpath(os.path.relpath(entry, listing)).casefold()
                for art in self._gamelist(listing).get(rel, ()):
                    yield listing / art
            stem = entry.stem if entry == launch else entry.name
            if hit := self._named(directory / "images", f"{stem}-thumb"):
                yield hit
            if media_root is not None:
                system = scrape_media.system_of(directory)
                if hit := self._named(Path(media_root) / system / "covers", stem):
                    yield hit

    def find(self, launch: Path, library_root: Path,
             media_root: Path | None = None) -> Path | None:
        """The first candidate that is a safe image file, or None."""
        roots = []
        for root in (library_root, media_root):
            if root is None:
                continue
            try:
                roots.append(Path(root).resolve())
            except (OSError, RuntimeError):
                continue
        roots_t = tuple(roots)
        for candidate in self.candidates(launch, library_root, media_root):
            path = safe_image(candidate, roots_t)
            if path is not None:
                return path
        return None


def _relative(value: str | None) -> str:
    """A gamelist path as a normalised relative path, or "" when it is unusable."""
    text = str(value or "").strip().replace("\\", "/")
    if not text or "\x00" in text:
        return ""
    text = text.removeprefix("./")
    return os.path.normpath(text) if text else ""


def safe_image(candidate: Path, roots: tuple[Path, ...]) -> Path | None:
    """`candidate`, resolved, when it may be served as a cover; else None.

    It must be a regular file inside one of `roots` (after following any
    symlink), carry an image extension and be no larger than the cap.
    """
    try:
        path = Path(candidate).resolve()
        if not roots or not _within(path, roots):
            return None
        if path.suffix.lower() not in IMAGE_EXTENSIONS:
            return None
        if not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return path


def read_image(path: Path, roots: tuple[Path, ...]) -> tuple[bytes, str] | None:
    """The bytes and content type of a cover, re-checked at read time.

    Returns None when the file is no longer safe or its bytes are not an
    image, whatever its name says.
    """
    safe = safe_image(path, roots)
    if safe is None:
        return None
    try:
        with open(safe, "rb") as handle:
            data = handle.read(MAX_IMAGE_BYTES + 1)
    except OSError:
        return None
    ext = scrape_media.sniff_image(data[:16])
    if not ext or len(data) > MAX_IMAGE_BYTES:
        return None
    return data, CONTENT_TYPES[ext]
