"""What ROMarr knows about the bytes on disk.

The audit already walks the library and hashes every file to decide whether
it matches a DAT. It then threw the hashes away and kept only the counts,
which meant nothing in ROMarr could answer the one question netplay depends
on: *what is the SHA1 of my copy of this game?*

Without that, a netplay offer carries an empty hash, and the other side can
only ever answer "missing". The handshake looks like it works and settles
nothing.

This index is the missing half. It is deliberately its own file rather than
another table inside ``romarr.json``: a large library is tens of thousands of
entries, and the main data file is rewritten on every recorded event. Keeping
them apart means an audit does not make every subsequent write heavier.
With a database it is a table instead, and a save writes the entries that
changed.

Two lookups, because netplay needs both directions:

  * ``by_sha1``   -- somebody offered me a dump; do I have exactly it?
  * ``for_game``  -- I want to offer this shelf entry; what is its hash?
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .file_tables import HASHES
from .moved_files import MovedFile, TablesUnavailable, reach, same
from .store import StateUnreadable
from .tables import key_for

log = logging.getLogger(__name__)

#: Titles arrive from two unrelated places -- a filename on disk and a
#: library server's metadata -- and they rarely agree on punctuation, region
#: tags or spacing. Matching on a normalised form is what lets an offer built
#: from the shelf find the file the audit hashed.
_TAGS = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_NOISE = re.compile(r"[^a-z0-9]+")


def normalise(title: str) -> str:
    """A title reduced to what two sources are likely to agree on."""
    text = _TAGS.sub(" ", str(title or "").lower())
    return _NOISE.sub(" ", text).strip()


def _relative_library_path(value: str, root: str | Path | None = None) -> str:
    text = str(value or "").replace(chr(92), "/")
    path = Path(text)
    if root is not None:
        base = Path(root).resolve()
        if not path.is_absolute():
            path = base / path
        try:
            return path.resolve(strict=False).relative_to(base).as_posix()
        except ValueError:
            return path.as_posix()
    return path.as_posix()


def _library_path_key(value: str, root: str | Path | None = None) -> str:
    return _relative_library_path(value, root).casefold()


@dataclass
class Entry:
    """One file, as netplay needs to see it."""

    sha1: str
    name: str
    platform: str = ""
    verified: bool = False
    path: str = ""
    physical_sha1: str = ""


class HashIndex:
    """Every hash the audit has computed, and the two ways to ask about it.

    `database` keeps it in a table instead of the file at `path`.
    """

    def __init__(self, path: str | Path, database=None):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._by_sha1: dict[str, Entry] = {}
        self._by_physical: dict[str, Entry] = {}
        #: (platform, normalised title) -> sha1. A game can legitimately have
        #: several dumps; the first verified one wins, because that is the one
        #: worth offering a stranger.
        self._by_game: dict[tuple[str, str], str] = {}
        self._file = None if database is None else MovedFile(
            database, path, copy_in=self._copy_in, copy_out=_copy_out, name=f"file:{HASHES.name}")
        #: What the table does not have yet: each SHA1 that was added, changed
        #: or removed, and whether its row goes to the end. The order counts,
        #: as the first of several equal entries is the one that is offered.
        self._changed: dict[str, bool] = {}
        self._revision = self._last = 0
        #: False while it is not known whether the last save was kept: nothing
        #: having changed is then no reason to skip the next one.
        self._certain = True

    def _note(self, sha1: str, *, last: bool = False) -> None:
        """Remember that the table's row for `sha1` is out of date."""
        if self._file is not None:
            if last:
                self._changed.pop(sha1, None)       # to the end here too
            self._changed[sha1] = last or self._changed.get(sha1, False)

    # -- building ------------------------------------------------------------

    def add(self, sha1: str, name: str, platform: str = "",
            verified: bool = False, path: str = "",
            physical_sha1: str | None = None) -> Entry | None:
        """Preserve a dump's physical alias unless new evidence is supplied."""
        sha1 = str(sha1 or "").lower()
        if not sha1:
            return None
        with self._lock:
            previous = self._by_sha1.get(sha1)
            physical = physical_sha1
            if physical is None:
                physical = previous.physical_sha1 if previous else ""
            entry = Entry(sha1=sha1, name=name, platform=platform,
                          verified=bool(verified), path=path,
                          physical_sha1=str(physical or "").lower())
            if previous and self._by_physical.get(previous.physical_sha1) is previous:
                self._by_physical.pop(previous.physical_sha1, None)
            self._by_sha1[sha1] = entry
            if entry.physical_sha1:
                self._by_physical[entry.physical_sha1] = entry
            key = (str(platform or "").lower(), normalise(name))
            if key[1]:
                existing = self._by_game.get(key)
                # Prefer a verified dump when one turns up later: an offer
                # should carry the copy this install stands behind.
                if existing is None or (
                        verified and not self._by_sha1[existing].verified):
                    self._by_game[key] = sha1
            self._note(sha1, last=previous is None)
        return entry

    def move_paths(self, moves: dict[str, str], *,
                   root: str | Path | None = None,
                   physical_hashes: dict[str, str] | None = None) -> int:
        """Update saved paths and optional physical aliases after a file changes.

        Older entries may contain absolute import paths while audit paths and
        rename journals are library-relative. Store the portable relative form.
        """
        normalized = {_library_path_key(source, root): target
                      for source, target in moves.items()}
        aliases = {_library_path_key(source, root): sha1
                   for source, sha1 in (physical_hashes or {}).items()}
        changed = 0
        with self._lock:
            for entry in self._by_sha1.values():
                key = _library_path_key(entry.path, root)
                target = normalized.get(key)
                if target:
                    entry.path = _relative_library_path(target, root)
                    if key in aliases:
                        if self._by_physical.get(entry.physical_sha1) is entry:
                            self._by_physical.pop(entry.physical_sha1, None)
                        entry.physical_sha1 = aliases[key]
                        if entry.physical_sha1:
                            self._by_physical[entry.physical_sha1] = entry
                    self._note(entry.sha1)
                    changed += 1
        if changed:
            self.save()
        return changed

    def remove_paths(self, paths: set[str], *, root: str | Path) -> None:
        """Forget indexed files that no longer belong to the playable library."""
        if not paths:
            return
        keys = {os.path.normcase(_relative_library_path(path, root)) for path in paths}
        with self._lock:
            removed = {sha: entry for sha, entry in self._by_sha1.items()
                       if os.path.normcase(_relative_library_path(entry.path, root)) in keys}
            if not removed:
                return
            for sha in removed:
                del self._by_sha1[sha]
                self._note(sha)
            aliases = {entry.physical_sha1 for entry in removed.values()} - {""}
            games = {game for game, sha in self._by_game.items() if sha in removed}
            for alias in aliases:
                self._by_physical.pop(alias, None)
            for game in games:
                del self._by_game[game]
            for sha, entry in self._by_sha1.items():
                if entry.physical_sha1 in aliases:
                    self._by_physical[entry.physical_sha1] = entry
                game = (entry.platform.lower(), normalise(entry.name))
                if game in games:
                    prior = self._by_game.get(game)
                    if prior is None or (entry.verified and not self._by_sha1[prior].verified):
                        self._by_game[game] = sha
            self.save()

    def clear_platform(self, platform: str) -> int:
        """Forget one platform, so re-auditing it replaces rather than adds."""
        slug = str(platform or "").lower()
        with self._lock:
            gone = [s for s, e in self._by_sha1.items()
                    if e.platform.lower() == slug]
            for sha1 in gone:
                del self._by_sha1[sha1]
                self._note(sha1)
            self._by_physical = {sha: entry for sha, entry in self._by_physical.items()
                                 if entry.platform.lower() != slug}
            self._by_game = {k: v for k, v in self._by_game.items()
                             if k[0] != slug}
            return len(gone)

    def replace_platform(self, platform: str, entries: Iterable[Entry]) -> None:
        """Persist a complete audit, or keep the previous in-memory index intact."""
        slug = str(platform or "").lower()
        with self._lock:
            previous = self._by_sha1, self._by_physical, self._by_game, self._changed
            self._changed = self._changed.copy()
            self._by_sha1 = self._by_sha1.copy()
            self._by_physical = self._by_physical.copy()
            self._by_game = self._by_game.copy()
            try:
                self.clear_platform(slug)
                for entry in entries:
                    if entry.platform.lower() != slug:
                        raise ValueError("audit entry belongs to another platform")
                    self.add(**asdict(entry))
                self.save(strict=True)
            except BaseException:
                self._by_sha1, self._by_physical, self._by_game, self._changed = previous
                raise

    # -- asking --------------------------------------------------------------

    def by_sha1(self, sha1: str) -> Entry | None:
        """Find canonical or physical SHA1 evidence without duplicating catalogue rows."""
        with self._lock:
            key = str(sha1 or "").lower()
            return self._by_sha1.get(key) or self._by_physical.get(key)

    def for_game(self, name: str, platform: str = "") -> Entry | None:
        """The dump to offer for a shelf entry, matched on a normalised title.

        Platform-qualified first, because the same title exists on six
        machines and offering the Mega Drive dump to somebody holding the
        SNES one is precisely the mismatch this whole mechanism exists to
        prevent.
        """
        key = normalise(name)
        if not key:
            return None
        with self._lock:
            sha1 = self._by_game.get((str(platform or "").lower(), key))
            if sha1 is None and not platform:
                for (_plat, title), candidate in self._by_game.items():
                    if title == key:
                        sha1 = candidate
                        break
            return self._by_sha1.get(sha1) if sha1 else None

    def entries(self) -> list[Entry]:
        with self._lock:
            return list(self._by_sha1.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_sha1)

    def platforms(self) -> dict[str, int]:
        with self._lock:
            counts: dict[str, int] = {}
            for entry in self._by_sha1.values():
                counts[entry.platform] = counts.get(entry.platform, 0) + 1
            return counts

    # -- persistence ---------------------------------------------------------

    def load(self) -> None:
        """Read the index. One that is damaged starts empty: an audit makes it again.

        A database that does not answer stops ROMarr from starting instead.
        """
        if self._file is not None:
            return self._load_rows()
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            log.warning("hash index at %s is unreadable (%s); starting empty",
                        self.path, err)
            return
        self._fill(raw.get("entries", []))

    def _fill(self, items: Iterable) -> None:
        """Hold these entries, as the file has them, and nothing else."""
        with self._lock:
            self._by_sha1.clear()
            self._by_physical.clear()
            self._by_game.clear()
        for item in items:
            if isinstance(item, dict):
                self.add(item.get("sha1", ""), item.get("name", ""),
                         item.get("platform", ""), item.get("verified", False),
                         item.get("path", ""), item.get("physical_sha1", ""))

    def save(self, *, strict: bool = False) -> None:
        """Write the index. With `strict` a failure is raised, not just logged."""
        with self._lock:
            if self._file is not None:
                return self._save_rows(strict)
            payload = {"entries": [asdict(e) for e in self._by_sha1.values()]}
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(payload), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError as err:
                if strict:
                    raise
                log.warning("could not write the hash index to %s: %s",
                            self.path, err)

    # -- in the database -----------------------------------------------------

    def _load_rows(self) -> None:
        """Read the table, first moving the file into it when that is the current one."""
        def read(tx):
            # The revision first: a save after this then shows in the next one.
            return self._file.revision(tx), HASHES.select(tx, 'ORDER BY "position"')

        try:
            try:
                reach(self._file.move_in)
            except TablesUnavailable:
                raise
            except (OSError, ValueError) as err:
                log.warning("%s could not be copied into the database (%s); it is left as it is",
                            self.path.name, err)
            revision, rows = reach(lambda: self._file.database.query(read))
        except OSError as err:
            raise StateUnreadable(
                f"The hash index could not be read: {err}. Fix the database and start ROMarr "
                "again.") from None
        with self._lock:
            self._fill(HASHES.decode(row)[1] for row in rows)
            self._changed.clear()
            self._certain = True
            self._revision, self._last = revision, rows[-1][1] if rows else 0

    def _save_rows(self, strict: bool) -> None:
        if self._certain and not self._changed:
            return
        self._certain = False
        try:
            self._revision, self._last = reach(lambda: self._file.database.run(self._write_rows))
        except OSError as err:
            if strict:
                raise
            log.warning("could not write the hash index: %s", err)
            return
        self._certain = True
        self._changed.clear()
        self._file.changed()

    def _write_rows(self, tx) -> tuple[int, int]:
        """Bring the table up to date; its new revision, and the last position in it."""
        changed, last = self._changed, self._last
        revision = self._file.touch(tx)
        if revision != self._revision + 1:
            # It is not as this index left it: the answer to a save was lost,
            # or another ROMarr owned the database for a while.
            HASHES.clear(tx)
            changed, last = dict.fromkeys(self._by_sha1, True), 0
        HASHES.remove(tx, [key_for(sha1) for sha1 in changed if sha1 not in self._by_sha1])
        added, updated = [], []
        for sha1, at_end in changed.items():
            if entry := self._by_sha1.get(sha1):
                last += at_end
                (added if at_end else updated).append(_row(entry, tx.kind, last))
        HASHES.put(tx, updated, keep=("position",))
        HASHES.put(tx, added)
        return revision, last

    def leave(self) -> None:
        """Save what an outage kept in memory, and write the file, on an orderly stop."""
        self.save()
        self._file.leave()

    @staticmethod
    def _copy_in(tx, path: Path) -> None:
        source = HashIndex(path)
        try:
            source._fill(json.loads(path.read_text(encoding="utf-8")).get("entries", []))
        except (ValueError, TypeError, AttributeError):
            log.warning("The hash index %s is damaged; it is left out. Run an audit to make it "
                        "again.", path.name)
            return
        entries = source.entries()
        HASHES.clear(tx)
        HASHES.put(tx, [_row(entry, tx.kind, at) for at, entry in enumerate(entries, 1)])
        rows = HASHES.select(tx, 'ORDER BY "position"')
        if len(rows) != len(entries) or any(
                not same(HASHES.decode(row)[1], vars(entry))
                for row, entry in zip(rows, entries, strict=True)):
            raise TablesUnavailable(
                f"the database did not give back what was copied from {path.name}")


def _row(entry: Entry, kind: str, position: int) -> tuple:
    return HASHES.encode(key_for(entry.sha1), vars(entry), kind, position=position)


def hashes_text(tx) -> str:
    """`romarr-hashes.json` from the table."""
    found = (HASHES.decode(row)[1] for row in HASHES.select(tx, 'ORDER BY "position"'))
    return json.dumps({"entries": [
        {field.name: entry[field.name] for field in fields(Entry)} for entry in found]})


def _copy_out(tx, path: Path) -> None:
    path.write_text(hashes_text(tx), encoding="utf-8")
