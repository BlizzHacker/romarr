"""The reconcile's file hashes in the database: what saves reading a library again.

A reconcile compares every file of a platform's folder with the DATs. Reading
them all over a NAS takes hours, so the hashes are kept with each file's size
and times, and only a file that changed is read again. Without a database that
is `reconcile-hashes.json`, held in memory and limited to 50,000 files.

A table needs neither the memory nor the limit. A walk asks for the rows of a
batch of files at a time, by primary key, and writes what it had to read after
each batch. When it is through, rows of files that have gone are deleted.

An outage stops the walk. Taking it for "nothing known" would read the whole
library again.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Iterator
from itertools import islice
from pathlib import Path

from .file_tables import RECONCILE
from .moved_files import MovedFile, TablesUnavailable, reach
from .state_db import StateDatabase
from .tables import key_for

log = logging.getLogger(__name__)

#: Files asked for at once.
BATCH = 500
#: The most that is written to the file: an older ROMarr reads no more.
FILE_LIMIT = 50_000

#: An archive with more members than this is read each time. Their hashes are
#: one value, and MariaDB refuses a very long one.
MOST_MEMBERS = 20_000

#: A file's path, whether the archive itself is the game, its size and times.
Key = tuple[str, bool, int, int, int]
Hashes = tuple[dict, ...]

_ARCHIVE = "archive:"


def _name(path: str, archive: bool) -> str:
    return _ARCHIVE + path if archive else path


def _encode(tx, key: Key, hashes: Iterable[dict], folder: str | None = None) -> tuple:
    path, archive, size, mtime_ns, ctime_ns = key
    name = _name(path, archive)
    return RECONCILE.encode(key_for(name), {
        "file": name, "size": size, "mtime_ns": mtime_ns, "ctime_ns": ctime_ns,
        "hashes": list(hashes)}, tx.kind, folder=folder)


def _decode(row: tuple) -> tuple[Key, Hashes]:
    _, found = RECONCILE.decode(row)
    name = found["file"]
    archive = name.startswith(_ARCHIVE)
    return ((name.removeprefix(_ARCHIVE), archive, found["size"], found["mtime_ns"],
             found["ctime_ns"]), tuple(found["hashes"]))


def _select(tx, names: list[str]) -> list[tuple]:
    marks = ", ".join("?" * len(names))
    return RECONCILE.select(tx, f'WHERE "file" IN ({marks})', [key_for(name) for name in names])


class ReconcileHashes:
    """The table, and the file it replaces."""

    def __init__(self, database: StateDatabase, path: str | Path):
        self.database = database
        self.file = MovedFile(database, path, copy_in=_copy_in, copy_out=_copy_out,
                              name=f"file:{RECONCILE.name}")

    @property
    def path(self) -> Path:
        """The file this stands for."""
        return self.file.path

    def move_in(self) -> None:
        """See `MovedFile.move_in`."""
        self.file.move_in()

    def leave(self) -> None:
        """See `MovedFile.leave`."""
        self.file.leave()

    def walk(self, folder: Path, *, archive: bool) -> Walk:
        """Begin a walk through one platform's folder."""
        reach(self.move_in)
        return Walk(self, folder, archive)


class Walk:
    """One walk through a folder. Only the thread that makes it uses it."""

    def __init__(self, table: ReconcileHashes, folder: Path, archive: bool):
        self._table = table
        self._folder = key_for(str(folder))
        self._archive = archive
        self._known: dict[Key, Hashes] = {}
        self._new: dict[Key, Hashes] = {}

    def get(self, key: Key) -> Hashes | None:
        """The hashes of the file `files` gave last, if it has not changed."""
        return self._known.get(key)

    def put(self, key: Key, hashes: Hashes) -> None:
        """Keep what was read of it."""
        if len(hashes) <= MOST_MEMBERS:
            self._new[key] = hashes

    def files(self, paths: Iterable[Path]) -> Iterator[Path]:
        """`paths`, with what is known of each at hand while it is the current one."""
        paths, seen = iter(paths), set()
        while batch := list(islice(paths, BATCH)):
            names = [_name(str(path), self._archive) for path in batch]
            self._fetch(names)
            # A name's hash is enough to tell what has gone, and is small.
            seen.update(map(hash, map(key_for, names)))
            yield from batch
            self._store()
        # An empty folder is more likely a share that is not mounted.
        if seen:
            self._forget(seen)

    def _fetch(self, names: list[str]) -> None:
        rows = reach(lambda: self._table.database.query(lambda tx: _select(tx, names)))
        self._known = dict(map(_decode, rows))
        # Rows copied from the file do not say which folder they belong to.
        self._new = dict(_decode(row) for row in rows if row[1] != self._folder)

    def _store(self) -> None:
        def write(tx):
            RECONCILE.put(tx, [_encode(tx, key, hashes, self._folder)
                               for key, hashes in self._new.items()])
            self._table.file.touch(tx)

        if self._new:
            reach(lambda: self._table.database.run(write))

    def _forget(self, seen: set[int]) -> None:
        """Delete rows of files that are not in the folder any more.

        Not before there are more rows than files, so a walk that finds
        everything as it was reads no list of them.
        """
        def count(tx):
            return tx.one(f'SELECT COUNT(*) FROM "{RECONCILE.name}" WHERE "folder" = ?',
                          (self._folder,))[0]

        def delete(tx):
            names = tx.rows(f'SELECT "file" FROM "{RECONCILE.name}" WHERE "folder" = ?',
                            (self._folder,))
            RECONCILE.remove(tx, [name for (name,) in names if hash(name) not in seen])
            self._table.file.touch(tx)

        if reach(lambda: self._table.database.query(count)) > len(seen):
            reach(lambda: self._table.database.run(delete))


def _parse(text: str) -> dict[Key, Hashes]:
    """The file's rows, without those that are damaged."""
    found: dict[Key, Hashes] = {}
    rows = json.loads(text)
    for row in rows if isinstance(rows, list) else ():
        try:
            (path, archive, size, mtime_ns, ctime_ns), hashes = row
            found[str(path), bool(archive), int(size), int(mtime_ns), int(ctime_ns)] = tuple(
                dict(one) for one in hashes)
        except (TypeError, ValueError, OverflowError):
            continue
    return found


def _copy_in(tx, path: Path) -> None:
    """Add the file's rows to those the table has: each says itself whether it still holds."""
    try:
        found = _parse(path.read_text(encoding="utf-8"))
    except ValueError:
        log.warning("%s is damaged. The files it was about are read again when needed.", path.name)
        return
    # One row for each file: the last one is the newest.
    rows = {_name(key[0], key[1]): (key, hashes) for key, hashes in found.items()
            if len(hashes) <= MOST_MEMBERS}
    RECONCILE.put(tx, [_encode(tx, key, hashes) for key, hashes in rows.values()])
    names = list(rows)
    for at in range(0, len(names), BATCH):
        some = names[at:at + BATCH]
        if dict(map(_decode, _select(tx, some))) != dict(rows[name] for name in some):
            raise TablesUnavailable(
                f"the database did not give back what was copied from {path.name}")


def reconcile_text(tx) -> str:
    """`reconcile-hashes.json` from the table."""
    rows = RECONCILE.select(tx, 'ORDER BY "file" LIMIT ?', (FILE_LIMIT,))
    return json.dumps([[list(key), list(hashes)] for key, hashes in map(_decode, rows)])


def _copy_out(tx, path: Path) -> None:
    path.write_text(reconcile_text(tx), encoding="utf-8")
