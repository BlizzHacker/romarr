"""Files whose content is in the database while `ROMARR_DATABASE_URL` is set.

`romarr.json` is not the only file ROMarr keeps. The others move into tables
under the same rules as the state itself (state_tables.py):

- The first start copies the file in, in one transaction, and leaves it.
- An orderly stop writes the file again, so an older ROMarr, or this one
  without a database, carries on from there.
- A file that was changed after the tables were is taken to be the current
  one: something without the database has been used since. It is copied in
  again, and what the tables held is written beside it first.

`MovedFile` is that rule for any file. `Shelf` is a file of JSON rows, which
is what most of them are. `FolderShelf` is a folder of JSON files that come and
go, such as one for each user.

A file that could not be moved in is not written at the stop either: what is
in it was never read, so it must not be lost.
"""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .state_db import DatabaseTakenOver, StateDatabase
from .tables import Column, MirrorGroup, Table, WrittenSince, key_for, named, unnamed

log = logging.getLogger(__name__)

#: The field that holds a row's name where its key cannot.
_NAME = "~key"
#: What SQLite adds to a file's name for the changes that are not in it yet.
_SQLITE_ENDS = ("-journal", "-wal", "-shm")


def scope_of(path: str | Path) -> str:
    """The short name a file's rows and its row in `romarr_state` go by."""
    text = str(Path(path).absolute())
    return "file:" + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:24]


class TablesUnavailable(OSError):
    """The database did not answer, refused, or has another owner. Nothing was changed."""


def reach(work: Callable[[], Any]) -> Any:
    """Run `work`, turning every way a database can fail into an OSError, as a file would raise.

    A driver's message can hold the address and the statement's values, so only
    its kind is named.
    """
    try:
        return work()
    except (OSError, ValueError):
        raise
    except DatabaseTakenOver:
        raise TablesUnavailable("another ROMarr has taken over the state database") from None
    except Exception as err:  # noqa: BLE001 - drivers share no base class
        raise TablesUnavailable(
            f"the state database could not be used ({type(err).__name__})") from None


def _leave_again(moved: MovedFile | FolderShelf) -> None:
    try:
        moved.leave()
    except Exception as err:  # noqa: BLE001 - drivers share no base class
        log.error("Could not write %s for use without the database: %s", moved.path.name,
                  type(err).__name__)


class MovedFile:
    """One file, and when its content is copied into the tables and back.

    `copy_in(tx, path)` makes the tables hold what the file holds, checks it,
    and raises if they do not. `copy_out(tx, path)` writes a new file at `path`
    from the tables. Both get a transaction of the database's owner.

    `name` is for a table that holds this file only: its row in `romarr_state`
    then stays the same when the data folder gets another path.
    """

    def __init__(self, database: StateDatabase, path: str | Path, *,
                 copy_in: Callable[[Any, Path], None], copy_out: Callable[[Any, Path], None],
                 name: str = ""):
        self.database = database
        self.path = Path(path)
        self.name = name or scope_of(path)
        self._copy_in = copy_in
        self._copy_out = copy_out
        # Whether the tables are known to hold what the file held, and whether
        # there was nothing to hold it against: no file, or none yet.
        self._moved = False
        self._absent = False

    def move_in(self) -> bool:
        """Copy the file in if it is the current one; whether it was.

        Raises what the database or `copy_in` raised, with nothing changed: a
        file that cannot be read must not be taken for an empty one. Once it
        has worked, calling it again does nothing. While there is no file it
        looks again: one on a share that is not mounted yet may still come.
        """
        if self._moved:
            return False

        def move(tx):
            marker = tx.document(self.name)
            state = json.loads(marker[0]) if marker else None
            digest = _digest(self.path)
            absent = not digest and state is None
            if not digest or state and digest == state.get("digest", ""):
                return False, absent
            if state and self.path.stat().st_mtime <= marker[1]:
                log.warning("%s is not what the database was filled from, but older than what the "
                            "database holds now, so it is not used.", self.path.name)
                return False, absent
            if state is None:
                self._copy_in(tx, self.path)
            else:
                kept = self._beside("database")
                self._replace(tx, kept)
                try:
                    self._copy_in(tx, self.path)
                except BaseException:
                    # The tables still hold it. This may be tried many times.
                    kept.unlink(missing_ok=True)
                    raise
                log.warning("%s was used without the database since, and is copied in again. What "
                            "the database held is in %s.", self.path.name, kept.name)
            self._mark(tx, digest, (state or {}).get("revision", 0) + 1)
            return True, absent

        # Only now that it is committed: `turned_up` is asked by other threads.
        moved, self._absent = self.database.run(move)
        self._moved = not self._absent
        return moved

    def leave(self) -> None:
        """Write the file from the tables, on an orderly stop.

        Not when `move_in` never worked or the tables were never used, nor when
        nothing has changed since the last time, which keeps stopping quick. A
        file that is neither what was copied in nor what was left is kept.
        """
        def write(tx):
            # Locked: a thread still at work may write the file again meanwhile.
            marker = tx.document(self.name, lock=True)
            if marker is None:
                return
            state = json.loads(marker[0])
            digest, revision = _digest(self.path), state["revision"]
            if state.get("left") == revision and state.get("digest", "") == digest:
                return
            if digest not in ("", state.get("digest", "")):
                kept = self._beside("replaced")
                for end in ("", *_SQLITE_ENDS):
                    if (part := self.path.with_name(self.path.name + end)).exists():
                        shutil.copy2(part, kept.with_name(kept.name + end))
                log.warning("%s is not the file the database was filled from. It is kept as %s.",
                            self.path.name, kept.name)
            self._replace(tx, self.path)
            self._mark(tx, _digest(self.path), revision, left=revision)

        if self._moved or self._absent:
            self.database.run(write)

    def turned_up(self) -> bool:
        """Whether there was no file when `move_in` looked, and there is one now."""
        return self._absent and self.path.exists()

    def changed(self) -> None:
        """Call after a change to the tables. `leave` may have run already: a thread
        that is still at work while ROMarr stops must not be missing from the file."""
        if self.database.stopping:
            _leave_again(self)

    def _beside(self, why: str) -> Path:
        """A name next to the file for a copy that is kept."""
        return self.path.with_name(f"{self.path.name}.{why}-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}")

    def _mark(self, tx, digest: str, revision: int, **more: Any) -> None:
        tx.put_document(self.name, json.dumps(
            {"file": str(self.path), "digest": digest, "revision": revision, **more}))

    def revision(self, tx) -> int:
        """A number that every change to the tables raises."""
        marker = tx.document(self.name)
        return json.loads(marker[0])["revision"] if marker else 0

    def touch(self, tx) -> int:
        """Note, in a transaction that changes the tables, that they are the current copy.

        Do it before anything else in the transaction. Those that change one
        file's rows then wait for each other here, so what one of them reads
        stays true until it is done. Returns the new revision. `Shelf` does
        this itself.
        """
        marker = tx.document(self.name, lock=True)
        state = json.loads(marker[0]) if marker else {}
        revision = state.get("revision", 0) + 1
        self._mark(tx, state.get("digest", ""), revision)
        return revision

    def _replace(self, tx, path: Path) -> None:
        """Write `path` through a temporary file, as private as the one it replaces."""
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = self.path.stat().st_mode & 0o777 if self.path.exists() else 0o600
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        os.close(fd)
        try:
            self._copy_out(tx, Path(name))
            os.chmod(name, mode)
            # SQLite would apply a journal left by a crash to the new file.
            for end in _SQLITE_ENDS:
                path.with_name(path.name + end).unlink(missing_ok=True)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


class Shelf:
    """The rows of one JSON file, in a table.

    `parse(text)` gives the file's rows as pairs of key and dict, and `render`
    the file's text from them. A table that holds the rows of several files
    has the columns `SCOPED`.
    """

    #: Which file a row is from, and its key there: the primary key is both.
    SCOPED = (Column("scope", "key", computed=True, required=True), Column("row_key", "key"))

    def __init__(self, database: StateDatabase, table: Table, path: str | Path, *,
                 parse: Callable[[str], Iterable[tuple[str, dict]]],
                 render: Callable[[list[tuple[str, dict]]], str]):
        self.database = database
        self._table = table
        self._parse = parse
        self._render = render
        self._scoped = any(column.name == "scope" for column in table.columns)
        self.file = MovedFile(database, path, copy_in=self._copy_in, copy_out=self._copy_out,
                              name="" if self._scoped else f"file:{table.name}")
        self._group = MirrorGroup(self.file.name, [table], scope=self.file.name if self._scoped else "")

    @property
    def path(self) -> Path:
        """The file this stands for."""
        return self.file.path

    def move_in(self) -> bool:
        """See `MovedFile.move_in`. Call it before `load`."""
        return self.file.move_in()

    def leave(self) -> None:
        """See `MovedFile.leave`. It writes what the table holds, so `save` first."""
        self.file.leave()

    def load(self) -> list[tuple[str, dict]]:
        """Every row. Raises when the database cannot be read; never takes that for empty."""
        return self.database.query(self._load)

    def save(self, rows: Iterable[tuple[str, dict]]) -> None:
        """Make the table hold `rows`, writing only what differs from the last `load` or `save`."""
        rows = list(rows)
        try:
            self._save(rows)
        except WrittenSince:
            self.database.query(self._group.load)
            self._save(rows)
        self.file.changed()

    def _load(self, tx) -> list[tuple[str, dict]]:
        found = self._group.load(tx)[self._table.name]
        if self._scoped:
            return [(fields.pop("row_key", key), fields) for key, fields in found]
        return [unnamed(key, fields, mark=_NAME) for key, fields in found]

    def _save(self, rows: list[tuple[str, dict]]) -> None:
        changes = self._changes(rows)
        if not self._group.certain or any(change.put or change.remove for change in changes.values()):
            marker = self.database.run(lambda tx: self._group.write(tx, changes))
            self._group.saved(changes, marker)

    def _changes(self, rows: list[tuple[str, dict]]):
        def encoded():
            seen = set()
            for name, fields in rows:
                if self._scoped:
                    yield key_for(f"{self.file.name}:{name}"), {**fields, "row_key": name}, None
                else:
                    # The second row with a name gets another key from the mirror.
                    yield *named(name, fields, mark=_NAME, say=name in seen), None
                    seen.add(name)
        return self._group.changes({self._table.name: encoded()}, self.database.url.kind)

    def _copy_in(self, tx, path: Path) -> None:
        rows = list(self._parse(path.read_text(encoding="utf-8")))
        self._group.start_over(tx)
        self._group.write(tx, self._changes(rows))
        back = self._load(tx)
        if not self._group.mirrors[self._table.name].ordered:
            back, rows = (sorted(json.dumps(row, sort_keys=True) for row in some)
                          for some in (back, rows))
        if not same(back, rows):
            raise TablesUnavailable(
                f"the database did not give back what was copied from {path.name}")

    def _copy_out(self, tx, path: Path) -> None:
        path.write_text(self._render(self._load(tx)), encoding="utf-8", newline="\n")

    def text(self) -> str:
        """The file's text, for an export. Only reads."""
        return self._render(self.load())


class FolderShelf:
    """The JSON files of one folder, each one a row of a table.

    A row's name is the file's, from the folder and without `.json`. Files come
    and go here, so each has its own digest: one that something without the
    database added, changed or deleted is taken over by itself, and the others
    stay as they are. What the table has of a deleted one is written beside it,
    unless `forget`: a deleted conversation is to be gone.

    Nothing is held in memory. A file that is not a readable JSON object is
    left alone, and asking for it raises until it is put or removed.

    What the database does wrong comes out as an OSError (see `reach`).
    """

    def __init__(self, database: StateDatabase, table: Table, folder: str | Path, *,
                 pattern: str = "*.json", render: Callable[[dict], str] = json.dumps,
                 forget: bool = False):
        self.database = database
        self.folder = Path(folder)
        self.name = f"file:{table.name}"
        self._table = table
        self._pattern = pattern
        self._render = render
        self._forget = forget
        self._damaged: set[str] = set()
        self._moved = False
        self._moving = threading.Lock()

    @property
    def path(self) -> Path:
        """The folder this stands for."""
        return self.folder

    # -- rows ----------------------------------------------------------------

    def get(self, name: str) -> dict | None:
        """One file's content, or None when there is none."""
        self.move_in()
        if name in self._damaged:
            raise OSError(f"{self._path(name).name} cannot be read. It was left as it is.")
        return reach(lambda: self.database.query(lambda tx: self._select(tx, name))).get(name)

    def all(self) -> dict[str, dict]:
        """The content of every file that can be read, by name."""
        self.move_in()
        return reach(lambda: self.database.query(self._select))

    def put(self, name: str, fields: dict) -> None:
        """Write one file's content."""
        def write(tx):
            state = self._state(tx, lock=True)
            self._put(tx, {name: fields})
            self._mark(tx, state["digests"], {*state["ahead"], name}, {*state["damaged"]} - {name})

        self._path(name)
        self.move_in()
        reach(lambda: self.database.run(write))
        self._changed(name)

    def remove(self, name: str) -> None:
        """Forget one file, and delete it and every copy that was kept of it."""
        def write(tx):
            state = self._state(tx, lock=True)
            self._table.remove(tx, [key_for(name)])
            # The digest stays: a file that could not be deleted is not new.
            self._mark(tx, state["digests"], {*state["ahead"]} - {name}, {*state["damaged"]} - {name})

        path = self._path(name)
        self.move_in()
        reach(lambda: self.database.run(write))
        for kept in (path, *path.parent.glob(f"{glob.escape(path.name)}.database-*"),
                     *path.parent.glob(f"{glob.escape(path.name)}.replaced-*")):
            kept.unlink(missing_ok=True)
        self._changed(name)

    def _changed(self, name: str) -> None:
        self._damaged.discard(name)
        if self.database.stopping:
            _leave_again(self)

    def _path(self, name: str) -> Path:
        path = self.folder / f"{name}.json"
        if ".." in path.parts or not path.is_relative_to(self.folder):
            raise ValueError("not a name inside the folder")
        return path

    def _put(self, tx, files: dict[str, dict]) -> None:
        self._table.put(tx, [
            self._table.encode(*named(name, fields, mark=_NAME), tx.kind) for name, fields in files.items()])

    def _select(self, tx, name: str | None = None) -> dict[str, dict]:
        rows = (self._table.select(tx) if name is None else
                self._table.select(tx, f'WHERE "{self._table.key.name}" = ?', (key_for(name),)))
        return dict(unnamed(*self._table.decode(row), mark=_NAME) for row in rows)

    # -- moving in and out -----------------------------------------------------

    def _state(self, tx, *, lock: bool = False) -> dict[str, Any]:
        """What the marker says: `digests` of the files as they were last copied in or
        written, which rows are `ahead` of their file, and which files were `damaged`,
        all for one `folder`."""
        marker = tx.document(self.name, lock=lock)
        return {"folder": "", "digests": {}, "ahead": [], "damaged": [],
                **(json.loads(marker[0]) if marker else {})}

    def _mark(self, tx, digests: dict[str, str], ahead: Iterable[str],
              damaged: Iterable[str]) -> None:
        tx.put_document(self.name, json.dumps({
            "folder": str(self.folder), "digests": digests, "ahead": sorted(ahead),
            "damaged": sorted(damaged)}))

    def move_in(self) -> None:
        """Take over the files that are the current ones. Does nothing once it has worked.

        Raises, with nothing changed, when the database fails.
        """
        if self._moved:
            return
        with self._moving:
            if self._moved:
                return
            limit = reach(self.database.largest_value)
            self._damaged = reach(lambda: self.database.run(lambda tx: self._copy_in(tx, limit)))
            self._moved = True
        for name in sorted(self._damaged):
            log.warning("%s cannot be read, or is too large, so it was not copied into the "
                        "database. It is left as it is.", self._path(name))

    def _copy_in(self, tx, limit: int | None) -> set[str]:
        """Copy what changed on disk; the names of the files that cannot be used.

        One the database has no room for must not keep the others out. Its
        content may take twice its size on the way there.
        """
        marker, state = tx.document(self.name, lock=True), self._state(tx)
        held, digests, ahead = self._select(tx), state["digests"], {*state["ahead"]}
        files = {path.relative_to(self.folder).as_posix().removesuffix(".json"): path
                 for path in sorted(self.folder.glob(self._pattern))}
        found, damaged = {}, set()
        for name, path in files.items():
            try:
                body = path.read_bytes()
                digest = hashlib.sha256(body).hexdigest()
                if digest == digests.get(name):
                    continue
                # What was damaged was never read, however old it is by now.
                if (name in held and name not in state["damaged"]
                        and path.stat().st_mtime <= marker[1]):
                    log.warning("%s is not what the database was filled from, but older than what the "
                                "database holds now, so it is not used.", path.name)
                    continue
                if limit and 2 * len(body) > limit - 1024:
                    raise ValueError("too large for the database")
                fields = json.loads(body)
            except (OSError, ValueError):
                fields = None
            if not isinstance(fields, dict):
                damaged.add(name)
                continue
            if name in held and (name in ahead or name not in digests) and not same(held[name], fields):
                log.warning("%s was used without the database since. Copying it in again; what the "
                            "database held is in %s.", path.name, self._keep(name, held[name]).name)
            found[name], digests[name] = fields, digest
        # A row goes with its file only where that file was: in another folder,
        # or one that is not mounted, it says nothing that it is not there.
        gone = ([name for name in digests if name not in files and name in held and name not in ahead]
                if state["folder"] == str(self.folder) and self.folder.is_dir() else [])
        for name in gone:
            kept = "" if self._forget else (
                f" What the database held is in {self._keep(name, held[name]).name}.")
            log.warning("%s was deleted without the database, and is deleted there too.%s",
                        self._path(name).name, kept)
        self._table.remove(tx, map(key_for, gone))
        self._put(tx, found)
        back = self._select(tx) if found else {}
        for name, fields in found.items():
            if not same(back[name], fields):
                raise TablesUnavailable(
                    f"the database did not give back what was copied from {name}.json")
        self._mark(tx, {name: digest for name, digest in digests.items() if name not in gone},
                   ahead - {*found, *gone}, damaged)
        return damaged

    def _keep(self, name: str, fields: dict) -> Path:
        """Write what the table holds of a file beside it."""
        path = self._path(name)
        kept = path.with_name(f"{path.name}.database-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}")
        self._write(kept, self._render(fields))
        return kept

    def texts(self) -> list[tuple[str, str]]:
        """Every file's path and text, for an export. Only reads."""
        return [(self._path(name).as_posix(), self._render(fields))
                for name, fields in self.database.query(self._select).items()]

    def leave(self) -> None:
        """Make the folder hold what the table holds, on an orderly stop."""
        def write(tx):
            before, after = self._state(tx, lock=True)["digests"], {}
            rows = self._select(tx)
            for name, fields in rows.items():
                if name in self._damaged:
                    continue
                text = self._render(fields)
                after[name] = hashlib.sha256(text.encode("utf-8")).hexdigest()
                path = self._path(name)
                on_disk = _digest(path)
                if on_disk == after[name]:
                    continue
                if on_disk not in ("", before.get(name)):
                    kept = path.with_name(f"{path.name}.replaced-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}")
                    shutil.copy2(path, kept)
                    log.warning("%s was changed by something else and not read. It is now what the "
                                "database holds; what it was is in %s.", path.name, kept.name)
                self._write(path, text)
            for name, digest in before.items():
                # Only a file as this left it: any other was never copied in.
                if name not in rows and _digest(self._path(name)) == digest:
                    self._path(name).unlink(missing_ok=True)
            self._mark(tx, after, (), self._damaged)

        if self._moved:
            self.database.run(write)

    def _write(self, path: Path, text: str) -> None:
        """Write a file only its owner can read, whole or not at all."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".romarr-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(text.encode("utf-8"))
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


def same(one: Any, other: Any) -> bool:
    """Equal, or the same JSON, where NaN equals itself."""
    return one == other or json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


def _digest(path: Path) -> str:
    """What a file holds, or "" when there is none."""
    try:
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()
    except FileNotFoundError:
        return ""
