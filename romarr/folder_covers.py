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

When nothing is on disk, `CoverLookup` asks the configured metadata provider
(IGDB, ScreenScraper, ...) for a cover in the background, one game at a time,
and the app keeps the answer in its state file, so a restart does not ask
again. Nothing is written into the ROM folders; Scrape media is still the
way to save art where frontends read it.

Path safety: a candidate is served only when it resolves to a regular file
inside the library root or its media root, has an image extension, is not
larger than `MAX_IMAGE_BYTES`, and its first bytes are an image. A
`gamelist.xml` entry such as `../../etc/passwd` or an absolute path elsewhere
is dropped, not followed. Callers look games up by an opaque key, never by a
path the client supplies.

Disk reads are cached per directory. A cached folder (its resolved place
inside the roots and its listing), gamelist and root resolution is trusted
for `fresh_for` seconds, then checked again in full and re-read when its
modification time changed. A warm page of 120 cards therefore costs almost
no filesystem calls, which matters on a network share. Only the cache of
what is *where* is trusted: an image is served only after its own path is
resolved, checked against the roots and read through a pinned handle.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import scrape_media
from .file_reports import _PinnedLibrary
from .libraries import FolderLibrary
from .platforms import by_slug

log = logging.getLogger(__name__)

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


class _Folded(dict):
    """Values by case-folded name, with the exact names kept too.

    On a case-sensitive disk `Game.sfc` and `game.sfc` are two games, so an
    exact match always wins and the case-folded one is only the fallback
    (for art saved by a tool on a case-insensitive disk).
    """

    def __init__(self):
        super().__init__()
        self.exact: dict = {}

    def add(self, name: str, value) -> None:
        self.exact.setdefault(name, value)
        self.setdefault(name.casefold(), value)

    def best(self, name: str, default=None):
        if name in self.exact:
            return self.exact[name]
        return self.get(name.casefold(), default)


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

    Thread-safe; one instance serves every folder library. `fresh_for` is
    how long a cached folder, gamelist or root is trusted before it is
    checked again (art saved by a scrape shows within that long).
    """

    def __init__(self, max_dirs: int = 2048, max_gamelists: int = 256,
                 fresh_for: float = 10.0, clock=time.monotonic):
        self._lock = threading.Lock()
        self._fresh_for = fresh_for
        self._clock = clock
        # dir -> (checked at, mtime_ns, {casefold name: name})
        self._dirs = _Bounded(max_dirs)
        # gamelist dir -> (checked at, mtime_ns, size, {key: [rel]})
        self._lists = _Bounded(max_gamelists)
        # root -> (checked at, resolved root or None)
        self._roots = _Bounded(64)

    def _fresh(self, checked_at: float) -> bool:
        return self._clock() - checked_at < self._fresh_for

    def _resolved_root(self, root: Path) -> Path | None:
        """`root` resolved (it must exist), trusted for `fresh_for` seconds."""
        key = str(root)
        with self._lock:
            cached = self._roots.hit(key)
        if cached is not None and self._fresh(cached[0]):
            return cached[1]
        try:
            resolved = Path(root).resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            resolved = None
        with self._lock:
            self._roots.put(key, (self._clock(), resolved))
        return resolved

    # -- cached disk reads --------------------------------------------------

    def _names(self, directory: Path, roots: tuple[Path, ...]) -> _Folded:
        """A directory's entries, by exact and case-folded name; empty when absent."""
        key = (str(directory), roots)
        with self._lock:
            cached = self._dirs.hit(key)
        if cached is not None and self._fresh(cached[0]):
            return cached[2]
        located = _location(directory, roots)
        if located is None:
            with self._lock:
                self._dirs.put(key, (self._clock(), None, _Folded()))
            return _Folded()
        directory = located[1]
        try:
            mtime = directory.stat().st_mtime_ns
        except OSError:
            with self._lock:
                self._dirs.put(key, (self._clock(), None, _Folded()))
            return _Folded()
        if cached is not None and cached[1] == mtime:
            with self._lock:
                self._dirs.put(key, (self._clock(), mtime, cached[2]))
            return cached[2]
        names = _Folded()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    names.add(entry.name, entry.name)
        except OSError:
            return _Folded()
        with self._lock:
            self._dirs.put(key, (self._clock(), mtime, names))
        return names

    def _gamelist(self, directory: Path, roots: tuple[Path, ...]) -> _Folded:
        """`directory/gamelist.xml` as {game path: [art paths]}, exact and case-folded.

        Both sides are relative to `directory`, normalised. A file that is too
        big, declares a DOCTYPE or ENTITY, or does not parse gives nothing.
        """
        names = self._names(directory, roots)
        actual = names.best("gamelist.xml")
        if not actual:
            return _Folded()
        key = (str(directory), roots)
        with self._lock:
            cached = self._lists.hit(key)
        if cached is not None and self._fresh(cached[0]):
            return cached[3]
        located = _location(directory / actual, roots)
        if located is None:
            return _Folded()
        path = located[1]
        try:
            st = path.stat()
        except OSError:
            return _Folded()
        if cached is not None and cached[1:3] == (st.st_mtime_ns, st.st_size):
            with self._lock:
                self._lists.put(key, (self._clock(), *cached[1:]))
            return cached[3]
        art = _Folded()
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
                    art.add(os.path.normpath(rom), found)
        with self._lock:
            self._lists.put(key, (self._clock(), st.st_mtime_ns, st.st_size, art))
        return art

    # -- lookup -------------------------------------------------------------

    def _named(self, folder: Path, base: str, roots: tuple[Path, ...]):
        """`folder/<base>.<image ext>`, exact name first, then without regard to case."""
        names = self._names(folder, roots)
        for ext in IMAGE_EXTENSIONS:
            actual = names.best(f"{base}{ext}")
            if actual:
                yield folder / actual

    def candidates(self, launch: Path, library_root: Path, media_root: Path | None,
                   roots: tuple[Path, ...], title: str | None = None):
        """Every place art for this game could be, best first.

        `title` is the game's name as the library lists it. A game folder is
        named after its folder, so the ancestor carrying that name is the
        game, and only it and the folders below it stand for the game. A
        loose ROM, including one in a folder that collects separate games
        (`snes/USA/A.sfc`), has no such ancestor and is matched by its own
        name only. Without a title the game folder is guessed by depth.
        """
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
        if title is not None:
            # The folders from the launch file up to the one named `title`,
            # or none when no folder below the platform folder carries it.
            above = []
            for parent in launch.parents:
                if parent == system_dir or not parent.is_relative_to(system_dir):
                    above = []
                    break
                above.append(parent)
                if title in (parent.name, os.path.splitext(parent.name)[0]):
                    break
            if above:
                entries += above[:MAX_ANCESTORS]
                if above[-1] not in entries:
                    entries.append(above[-1])
        else:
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
                rel = os.path.normpath(str(entry.relative_to(listing)))
                for art in self._gamelist(listing, roots).best(rel, ()):
                    yield listing / art
        for entry in entries:
            stem = entry.stem if entry == launch else entry.name
            for folder in dict.fromkeys((entry.parent, system_dir)):
                key = (folder, stem)
                if key not in tested:
                    tested.add(key)
                    yield from self._named(folder / "images", f"{stem}-thumb", roots)
        if media_root is not None:
            stems = dict.fromkeys(entry.stem if entry == launch else entry.name
                                  for entry in entries)
            for stem in stems:
                yield from self._named(media_root / platform / "covers", stem, roots)
            # Where Scrape media itself saves ES-DE art: named after the ROM's
            # own folder (`snes/USA/Game.sfc` -> `USA/covers/Game.png`).
            systems = dict.fromkeys(scrape_media.system_of(entry.parent) for entry in entries)
            for system in systems:
                if system != platform:
                    for stem in stems:
                        yield from self._named(media_root / system / "covers", stem, roots)

    def find(self, launch: Path, library_root: Path,
             media_root: Path | None = None, title: str | None = None) -> Path | None:
        """The first candidate that is a safe image file, or None.

        Pass the game's listed name as `title` (see `candidates`).
        """
        try:
            original_root = Path(library_root).absolute()
            launch = Path(launch).absolute()
            relative = launch.relative_to(original_root)
            if not relative.parts or ".." in relative.parts:
                return None
        except (OSError, RuntimeError, ValueError):
            return None
        library_root = self._resolved_root(original_root)
        if library_root is None:
            return None
        launch = library_root / relative
        roots = [library_root]
        if media_root is not None:
            media_root = self._resolved_root(Path(media_root))
            if media_root is not None:
                roots.append(media_root)
        scope = tuple(roots)
        for candidate in self.candidates(launch, library_root, media_root, scope, title):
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
    # A colon is an ordinary character in a POSIX name (`Zelda: Link.gba`);
    # on Windows it names a drive or an alternate data stream.
    colon_unsafe = sys.platform == "win32"
    if (not path.parts or path.is_absolute() or PureWindowsPath(text).drive
            or ".." in path.parts
            or any((colon_unsafe and ":" in part) or chr(0) in part for part in path.parts)):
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


# -- provider lookups ---------------------------------------------------------

def _platform_names(platform: str) -> list[str]:
    """The names a release may append for this platform, longest first."""
    plat = by_slug(platform) if platform else None
    names = {str(platform or "")}
    if plat is not None:
        names.update({plat.name, plat.slug, *plat.aliases})
    return sorted((n for n in names if len(n) >= 3), key=len, reverse=True)


def lookup_filename(name: str, file_name: str, local_path: str, platform: str) -> str:
    """The name to search a provider with, as `metadata.identify` expects it.

    A loose ROM is searched by its file name. A game folder is searched by its
    title, with a placeholder extension so `clean_title` does not mistake a
    dot in the title for one. Either way a trailing platform name in the
    title (`Forza Horizon 2 - Xbox 360 (2014)`) is dropped: it is part of no
    game's name and makes the search miss.
    """
    loose = bool(local_path) and Path(local_path).stem == name and file_name
    text, ext = (os.path.splitext(file_name) if loose else (str(name or ""), ".dir"))
    for alias in _platform_names(platform):
        text = re.sub(r"\s*[-\u2013\u2014:]\s*" + re.escape(alias) + r"(?=\s*(?:[\(\[]|$))",
                      "", text, flags=re.IGNORECASE)
    text = text.strip()
    return f"{text}{ext}" if text else ""


#: What a lookup callback reports back to `CoverLookup`.
LOOKED_UP = "looked-up"      # the provider answered (found or not)
FAILED = "failed"            # unreachable or refused: back off a while
QUOTA = "quota"              # the provider's allowance is spent: stop for the day
BUSY = "busy"                # another provider run has the provider: wait a bit


def _next_utc_midnight(now: float) -> float:
    return (int(now // 86400) + 1) * 86400.0


class CoverLookup:
    """Provider cover lookups for folder games, one at a time, off the page.

    `request` only queues: the Library page never waits on a provider. A
    single worker thread runs `lookup(job)` for each queued game, pausing
    between lookups, and exits when the queue is empty. Bounds:

    * the queue is de-duplicated and holds at most `max_pending` games;
      anything dropped is asked for again the next time its card is shown;
    * at most `daily_budget` lookups per UTC day, so browsing a large library
      cannot spend a provider quota that import identification relies on;
    * a failed lookup stops the worker for `backoff` seconds and a spent
      quota until the next UTC day; the queue is cleared, nothing is
      remembered about those games, and their cards ask again later.

    `flush()` is called every `FLUSH_EVERY` lookups and when the worker stops,
    so the answers are written in batches rather than one save per game.
    """

    MAX_PENDING = 500
    PAUSE = 1.0
    DAILY_BUDGET = 2000
    BACKOFF = 600.0
    BUSY_WAIT = 60.0
    FLUSH_EVERY = 25

    def __init__(self, lookup, *, flush=None, pause: float | None = None,
                 max_pending: int | None = None, daily_budget: int | None = None,
                 backoff: float | None = None, clock=time.time, budget_state=None, persist=None):
        self._lookup = lookup
        self._flush = flush
        self._pause = self.PAUSE if pause is None else pause
        self._max = self.MAX_PENDING if max_pending is None else max_pending
        self._budget = self.DAILY_BUDGET if daily_budget is None else daily_budget
        self._backoff = self.BACKOFF if backoff is None else backoff
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: OrderedDict[str, dict] = OrderedDict()
        self._running: str = ""
        self._thread: threading.Thread | None = None
        self._paused_until = 0.0
        self._day = -1
        self._spent = 0
        self._closed = threading.Event()
        self._persist = persist
        if budget_state:
            try:
                self._day = int(budget_state["day"])
                self._spent = max(0, int(budget_state["spent"]))
                self._paused_until = float(budget_state["until"])
            except (KeyError, ValueError, TypeError, OverflowError):
                self._paused_until = _next_utc_midnight(clock())
        self._reserved = self._spent

    def close(self, timeout: float = 5.0) -> None:
        """Cancel queued work and allow the current callback to flush and exit."""
        with self._lock:
            self._closed.set()
            self._pending.clear()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def paused_until(self) -> float:
        """Unix time before which no lookup is queued, or 0."""
        with self._lock:
            return self._paused_until

    def request(self, key: str, job: dict) -> bool:
        """Queue one lookup; False when paused, already queued, or full."""
        with self._lock:
            if self._closed.is_set() or self._clock() < self._paused_until:
                return False
            if key == self._running or key in self._pending or len(self._pending) >= self._max:
                return False
            self._pending[key] = job
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="romarr-cover-lookup",
                                                daemon=True)
                self._thread.start()
        return True

    def pending(self) -> int:
        """Lookups queued or running."""
        with self._lock:
            return len(self._pending) + (1 if self._running else 0)

    def _stop(self, until: float) -> None:
        """Pause until `until` and forget the queue (called with the lock held)."""
        self._paused_until = until
        self._pending.clear()

    def _take(self):
        """The next job, or None when the worker should exit."""
        with self._lock:
            now = self._clock()
            day = int(now // 86400)
            if day != self._day:
                self._day, self._spent, self._reserved = day, 0, 0
            if self._spent >= self._budget:
                self._stop(_next_utc_midnight(now))
            if not self._pending or now < self._paused_until:
                self._running = ""
                return None
            key, job = self._pending.popitem(last=False)
            self._running = key
            self._spent += 1
            return key, job

    def _finish(self, outcome: str) -> None:
        """Record one lookup's outcome: back off on anything but an answer."""
        with self._lock:
            self._running = ""
            now = self._clock()
            if outcome == QUOTA:
                self._stop(_next_utc_midnight(now))
            elif outcome == FAILED:
                self._stop(now + self._backoff)
            elif outcome == BUSY:
                self._spent -= 1
                self._stop(now + self.BUSY_WAIT)

    def _flush_now(self) -> None:
        if self._flush is not None:
            try:
                if self._persist is not None:
                    self._persist(self._day, self._spent, self._paused_until, reserve=False)
                    self._reserved = self._spent
                self._flush()
            except Exception:  # a failed save is retried at the next flush
                log.warning("could not save cover lookups", exc_info=True)

    def _run(self) -> None:
        done = 0
        try:
            while (taken := self._take()) is not None:
                key, job = taken
                try:
                    # Only the worker writes counters. Never block the request
                    # lock on storage. A crash forfeits at most one batch.
                    if self._persist is not None and self._spent > self._reserved:
                        limit = min(self._budget, self._spent + self.FLUSH_EVERY - 1)
                        self._persist(self._day, limit, self._paused_until, reserve=True)
                        self._reserved = limit
                    outcome = BUSY if self._closed.is_set() else self._lookup(job)
                except Exception:  # enhancement only: a failed lookup leaves the card blank
                    log.debug("cover lookup failed for %s", key, exc_info=True)
                    outcome = FAILED
                self._finish(outcome)
                done += 1
                if done % self.FLUSH_EVERY == 0:
                    self._flush_now()
                if self._pause:
                    self._closed.wait(self._pause)
        finally:
            self._flush_now()
            with self._lock:
                self._thread = None
                # A request that arrived while this worker was finishing saw
                # it alive and did not start another; start one for it now.
                if self._pending and self._clock() >= self._paused_until:
                    self._thread = threading.Thread(target=self._run,
                                                    name="romarr-cover-lookup", daemon=True)
                    self._thread.start()

    def wait(self, timeout: float = 5.0) -> bool:
        """Block until the worker has stopped (tests and shutdown); True when it did."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                idle = not self._pending and not self._running and self._thread is None
            if idle:
                return True
            time.sleep(0.01)
        return False
