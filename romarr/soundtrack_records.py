"""What ROMarr remembers about soundtracks: searches, uploads, merges and torrent watches.

The journal and the merges are the undo records for files in RomM. Undo deletes
what a journal row names, so a row is written once, and only after the file it
names was verified. A merge is recorded before the first copy is deleted.

The records are in a private SQLite file for each library. With
`ROMARR_DATABASE_URL` set they are in the `romarr_soundtrack*` tables, where
`scope` is the name of that file. `moved_sqlite.py` moves them.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import time
from pathlib import Path

from .moved_sqlite import FileTable, Rows, SqliteTables, sqlite_bytes
from .state_db import StateDatabase
from .tables import Column, Table

log = logging.getLogger(__name__)

DDL = """
CREATE TABLE IF NOT EXISTS sound(key TEXT PRIMARY KEY, status TEXT, cands TEXT, chosen TEXT, files INT DEFAULT 0,
    dest TEXT, provider TEXT, note TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY, key TEXT, path TEXT, size INT, ts REAL, undone INT DEFAULT 0, sha256 TEXT);
CREATE TABLE IF NOT EXISTS merges(id INTEGER PRIMARY KEY, drop_id TEXT, keep_id TEXT, drop_title TEXT, keep_title TEXT,
    files TEXT, ts REAL, state TEXT);
CREATE TABLE IF NOT EXISTS pending(key TEXT, name TEXT, sha256 TEXT, size INT, ts REAL,
                                   PRIMARY KEY(key, name));
CREATE TABLE IF NOT EXISTS dup_scan(id INTEGER PRIMARY KEY CHECK (id = 1), ts REAL, groups TEXT);
CREATE TABLE IF NOT EXISTS watch(id INTEGER PRIMARY KEY, key TEXT, tag TEXT, release TEXT, state TEXT, message TEXT,
    pct REAL DEFAULT 0, added REAL, updated REAL, seen REAL, client_id TEXT DEFAULT '');
"""
#: Columns that came later, and what older rows have in them.
ADDED_COLUMNS = (("journal", "sha256", "TEXT"), ("watch", "client_id", "TEXT DEFAULT ''"),
                 ("sound", "title", "TEXT"))

_SCOPE = Column("scope", "key", computed=True, required=True)
_NUMBER = Column("id", "int", required=True)


def _table(name: str, *columns: Column, key: Column = _NUMBER, **options) -> Table:
    """A table that holds the rows of several files."""
    return Table(f"romarr_soundtrack{name}", _SCOPE, *columns, key=key, key_is_field=False,
                 primary=("scope", key.name), **options)


SOUND = FileTable("sound", ("key",), _table(
    "s", Column("status", "key"), Column("title"), Column("files", "int"), Column("provider", "key"),
    Column("note"), Column("chosen"), Column("cands"), Column("dest"), Column("ts", "real"),
    key=Column("key", "key", required=True),
    indexes=(("scope", "status"),)))        # the games that hold a soundtrack
JOURNAL = FileTable("journal", ("id",), _table(
    "_journal", Column("key", "key"), Column("path"), Column("size", "int"), Column("sha256", "key"),
    Column("ts", "real"), Column("undone", "int"),
    indexes=(("scope", "key", "id"),)))     # one game's tracks, in order
MERGES = FileTable("merges", ("id",), _table(
    "_merges", Column("drop_id", "key"), Column("keep_id", "key"), Column("drop_title"),
    Column("keep_title"), Column("state", "key"), Column("files"), Column("ts", "real")))
PENDING = FileTable("pending", ("key", "name"), _table(
    "_pending", Column("key", "key"), Column("name"), Column("sha256", "key"), Column("size", "int"),
    Column("ts", "real"), key=Column("row_key", "key", required=True)))
DUP_SCAN = FileTable("dup_scan", ("id",), _table("_scans", Column("ts", "real"), Column("groups")))
WATCH = FileTable("watch", ("id",), _table(
    "_watches", Column("key", "key"), Column("tag"), Column("release"), Column("state", "key"),
    Column("message"), Column("pct", "real"), Column("client_id", "key"), Column("added", "real"),
    Column("updated", "real"), Column("seen", "real"),
    indexes=(("scope", "key"),)))           # one game's watches

FILE_TABLES = (SOUND, JOURNAL, MERGES, PENDING, DUP_SCAN, WATCH)
#: What the schema step creates (state_tables.py).
TABLES = tuple(of.table for of in FILE_TABLES)

#: The states of a watch that is over.
WATCH_DONE = ("added", "failed", "lost", "cancelled")
_LIVE = f'"state" NOT IN ({", ".join(repr(state) for state in WATCH_DONE)})'
_UNDOABLE = "\"state\" IN ('merged', 'partial')"
STOPPED_WATCHING = "Stopped watching; the torrent is still in your download client"


def db_path_for(data_file: str) -> Path:
    """The sqlite file that sits beside ROMarr's own data file (ROMARR_DATA)."""
    return Path(data_file).parent / "romarr-soundtracks.db"


def prepare(con: sqlite3.Connection) -> None:
    """Give a SQLite file this version's layout, whatever version made it."""
    con.executescript(DDL)
    for table, column, declaration in ADDED_COLUMNS:
        if column not in {row[1] for row in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
    con.commit()


def _names_in(tx) -> list[str]:
    """The name of every library's file that has rows in the database."""
    return sorted({row[0] for table in TABLES
                   for row in tx.rows(f'SELECT DISTINCT "scope" FROM "{table.name}"')})


def files_in(database: StateDatabase) -> list[tuple[str, bytes]]:
    """Every library's file, by name, from the database's tables."""
    return database.query(lambda tx: [(name, sqlite_bytes(tx, FILE_TABLES, prepare, name))
                                      for name in _names_in(tx)])


class LibraryFiles:
    """The files of every library, for an orderly stop.

    Also of those nothing asked for since the start: a ROMarr that was killed
    before may have left their files behind the tables.
    """

    def __init__(self, database: StateDatabase, folder: Path):
        self.database = database
        self.path = Path(folder) / "romarr-soundtracks"

    def leave(self) -> None:
        """Write each, whatever happens to the others."""
        failed = []
        for name in self.database.query(_names_in):
            try:
                records = SoundtrackRecords(self.path.with_name(name), self.database)
                records.open()
                records.leave()
            except Exception as err:  # noqa: BLE001 - drivers share no base class
                log.error("Could not write %s: %s", name, type(err).__name__)
                failed.append(name)
        if failed:
            raise OSError(f"{len(failed)} soundtrack files were not written")


class SoundtrackRecords:
    """The records of one library's soundtracks. Each method is one transaction."""

    def __init__(self, db_path: str | os.PathLike, database: StateDatabase | None = None):
        self.path = self.db_path = Path(db_path)
        self._records = SqliteTables(
            self.db_path, FILE_TABLES, connect=self._db, prepare=prepare, database=database,
            scope=self.db_path.name, opened=self._stop_merges)
        if database is None:
            self._init_db()

    def _db(self) -> sqlite3.Connection:
        """Open the file."""
        c = sqlite3.connect(self.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if self.db_path.is_symlink() or not self.db_path.is_file():
                raise ValueError("Soundtrack database must be a regular private file")
        else:
            os.close(descriptor)
        os.chmod(self.db_path, 0o600)
        with contextlib.closing(self._db()) as c:
            c.execute("PRAGMA journal_mode=WAL")
            prepare(c)
        self._records.run(self._stop_merges)

    @staticmethod
    def _stop_merges(rows: Rows) -> bool:
        """No job survives a restart: a merge still 'merging' stopped part-way through
        deleting, so offer it for restoration like any partial merge."""
        stopped = rows.find(MERGES, "\"state\" = 'merging'")
        for merge in stopped:
            rows.put(MERGES, {**merge, "state": "partial"})
        return bool(stopped)

    def used(self) -> bool:
        """Whether this library has any records. Creates nothing."""
        return self._records.exists()

    def open(self) -> None:
        """With a database: move the file in now, not at the first use."""
        self._records.open()

    def leave(self) -> None:
        """Write the file from the database, on an orderly stop."""
        self._records.leave()

    # -- a game's soundtrack ---------------------------------------------------

    def _sound(self, key: str) -> dict | None:
        """What is known about a game's soundtrack."""
        return self._records.query(lambda rows: rows.get(SOUND, key))

    def _set_sound(self, key: str, **kw) -> None:
        for name in kw:
            if name not in ("status", "cands", "chosen", "files", "dest", "provider", "note", "title"):
                raise ValueError(name)
        self._records.run(lambda rows: self._put_sound(rows, key, **kw))

    @staticmethod
    def _put_sound(rows: Rows, key: str, **kw) -> None:
        """Change a game's row, adding it first when there is none."""
        known = rows.get(SOUND, key) or {"key": key, "status": "unsearched", "files": 0}
        rows.put(SOUND, {**known, **kw, "ts": time.time()})

    def held_elsewhere(self, key: str, provider: str, cid: str) -> list[str]:
        """Titles of the other games that already hold this exact source item (downloaded here, or merged away)."""
        held = self._records.query(lambda rows: rows.find(
            SOUND, "\"status\" IN ('downloaded', 'merged') AND \"key\" != ? AND \"chosen\" IS NOT NULL",
            (key,), columns=("key", "title", "chosen")))
        out = []
        for r in held:
            try:
                ch = json.loads(r["chosen"])
            except ValueError:
                continue
            if isinstance(ch, dict) and ch.get("provider") == provider and str(ch.get("id")) == cid:
                out.append(r["title"] or f"game {r['key']}")
        return out

    # -- the journal: what Undo may delete ---------------------------------------

    def _journal(self, key: str) -> list[dict]:
        """The tracks that can be undone for a game."""
        return self._records.query(lambda rows: rows.find(
            JOURNAL, '"key" = ? AND "undone" = 0', (key,), 'ORDER BY "id"'))

    def _journal_count(self, key: str) -> int:
        return self._records.query(lambda rows: rows.count(
            JOURNAL, '"key" = ? AND "undone" = 0', (key,)))

    def _own_track(self, key: str, path: str, name: str, digest_size: tuple[str, int]) -> None:
        """Journal a verified upload. Doing it again changes nothing."""
        digest, size = digest_size

        def own(rows):
            if not rows.count(JOURNAL, '"key" = ? AND "path" = ? AND "undone" = 0', (key, path)):
                rows.add(JOURNAL, {"id": rows.next_id(JOURNAL), "key": key, "path": path, "size": size,
                                   "ts": time.time(), "undone": 0, "sha256": digest})
            rows.drop(PENDING, key, name)
        self._records.run(own)

    def _mark_undone(self, row_id: int) -> None:
        """The track of this journal row is gone from RomM."""
        def mark(rows):
            if row := rows.get(JOURNAL, row_id):
                rows.put(JOURNAL, {**row, "undone": 1})
        self._records.run(mark)

    # -- uploads that could not be verified yet --------------------------------------

    def _add_pending(self, receipts: list[tuple[str, str, str, int]]) -> None:
        """Keep the receipts (key, name, sha256, size) of unverified uploads."""
        def add(rows):
            for key, name, digest, size in receipts:
                rows.put(PENDING, {"key": key, "name": name, "sha256": digest, "size": size,
                                   "ts": time.time()})
        self._records.run(add)

    def _pending(self, key: str) -> list[dict]:
        return self._records.query(lambda rows: rows.find(PENDING, '"key" = ?', (key,)))

    def _pending_count(self, key: str) -> int:
        return self._records.query(lambda rows: rows.count(PENDING, '"key" = ?', (key,)))

    # -- duplicates and merges ---------------------------------------------------------

    def _dup_scan(self) -> dict | None:
        """The last duplicate scan: when, and what it found."""
        return self._records.query(lambda rows: rows.get(DUP_SCAN, 1))

    def _save_dup_scan(self, groups: list[dict]) -> None:
        self._records.run(lambda rows: rows.put(
            DUP_SCAN, {"id": 1, "ts": time.time(), "groups": json.dumps(groups)}))

    def _prune_dup_groups(self, merged: set[str]) -> None:
        """A game that lost its copy is no longer a duplicate; a set left with one game is not a set."""
        def prune(rows):
            row = rows.get(DUP_SCAN, 1)
            if not row:
                return
            groups = []
            for g in json.loads(row["groups"]):
                g["games"] = [x for x in g["games"] if x["id"] not in merged]
                if len(g["games"]) > 1:
                    groups.append(g)
            rows.put(DUP_SCAN, {**row, "groups": json.dumps(groups)})
        self._records.run(prune)

    def _merges(self) -> list[dict]:
        """The merges that can be undone, newest first."""
        return self._records.query(lambda rows: rows.find(
            MERGES, _UNDOABLE, tail='ORDER BY "ts" DESC, "id" DESC',
            columns=("id", "drop_id", "keep_id", "drop_title", "keep_title", "ts", "state")))

    def _merged_ids(self) -> set[str]:
        return {merge["drop_id"] for merge in self._merges()}

    def _merge_of(self, drop_id: str) -> dict | None:
        """The latest merge that took this game's copy."""
        return next(iter(self._records.query(lambda rows: rows.find(
            MERGES, f'"drop_id" = ? AND {_UNDOABLE}', (drop_id,),
            'ORDER BY "ts" DESC, "id" DESC LIMIT 1'))), None)

    def _add_merge(self, did: str, kid: str, dtitle: str, ktitle: str, files: dict) -> int:
        """Record a merge before anything is deleted; its id."""
        def add(rows):
            row_id = rows.next_id(MERGES)
            rows.add(MERGES, {"id": row_id, "drop_id": did, "keep_id": kid, "drop_title": dtitle,
                              "keep_title": ktitle, "files": json.dumps(files), "ts": time.time(),
                              "state": "merging"})
            return row_id
        return self._records.run(add)

    def _finish_merge(self, row: int, did: str, deleted: list[str], state: str, note: str | None) -> None:
        """Record the outcome. Files that are gone from RomM are no longer something Undo (phase 1) could remove."""
        def finish(rows):
            if merge := rows.get(MERGES, row):
                rows.put(MERGES, {**merge, "state": state})
            for r in rows.find(JOURNAL, '"key" = ? AND "undone" = 0', (did,)):
                parts = r["path"][len("romm://"):].split("/", 2) if r["path"].startswith("romm://") else []
                if len(parts) == 3 and parts[1] in deleted:
                    rows.put(JOURNAL, {**r, "undone": 1})
            if state == "merged":
                self._put_sound(rows, did, status="merged", files=0, note=note)
            else:
                self._put_sound(rows, did, note="merge incomplete; Undo restores what is missing")
        self._records.run(finish)

    def _unmerged(self, row_id: int) -> None:
        """This merge has been taken back."""
        def mark(rows):
            if row := rows.get(MERGES, row_id):
                rows.put(MERGES, {**row, "state": "unmerged"})
        self._records.run(mark)

    # -- torrent watches ------------------------------------------------------------------

    def add_watch(self, key: str, tag: str, release: str, client_id: str = "") -> int:
        """Watch a client-scoped qBittorrent tag or prefixed Transmission hash for this game."""
        now = time.time()

        def add(rows):
            for row in rows.find(WATCH, f'"key" = ? AND {_LIVE}', (key,)):
                rows.put(WATCH, {**row, "state": "cancelled", "updated": now})
            row_id = rows.next_id(WATCH)
            rows.add(WATCH, {"id": row_id, "key": key, "tag": tag, "release": release[:300],
                             "state": "downloading", "message": "Waiting for the torrent to start",
                             "pct": 0.0, "added": now, "updated": now, "seen": now,
                             "client_id": client_id})
            return row_id
        return self._records.run(add)

    def _set_watch(self, wid: int, **kw) -> bool:
        """Update a live watch; returns False when it was cancelled meanwhile."""
        for name in kw:
            if name not in ("state", "message", "pct", "seen"):
                raise ValueError(name)

        def change(rows):
            row = rows.get(WATCH, wid)
            if not row or row["state"] in (None, "cancelled"):
                return False
            rows.put(WATCH, {**row, **kw, "updated": time.time()})
            return True
        return self._records.run(change)

    def active_watches(self) -> list[dict]:
        return self._records.query(lambda rows: rows.find(WATCH, _LIVE, tail='ORDER BY "id"'))

    def watch_for(self, key: str) -> dict | None:
        """The active torrent watch for a game, else the most recent one (so a failure stays visible)."""
        return next(iter(self._records.query(lambda rows: rows.find(
            WATCH, '"key" = ?', (key,), f'ORDER BY ({_LIVE}) DESC, "id" DESC LIMIT 1'))), None)

    def cancel_watch(self, key: str) -> None:
        def cancel(rows):
            for row in rows.find(WATCH, f'"key" = ? AND {_LIVE}', (key,)):
                rows.put(WATCH, {**row, "state": "cancelled", "message": STOPPED_WATCHING,
                                 "updated": time.time()})
        self._records.run(cancel)
