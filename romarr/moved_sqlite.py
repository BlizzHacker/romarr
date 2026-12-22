"""Private SQLite files whose rows are in the database when there is one.

Some parts of ROMarr keep a SQLite file of their own. With
`ROMARR_DATABASE_URL` set its rows move into tables of that database, by the
rules of `moved_files.py`. Without it nothing changes: the same file, laid out
the same way.

`SqliteTables` is either one. It hands the code that uses it `Rows`, which
takes the same conditions for both, so no statement is written twice. Rows are
dicts with a value, or None, for each of the file's columns. SQLite keeps any
type of value in any column; one that a typed column refuses is in the table's
`extra`, and `Rows` puts it back where it was. A column somebody added to the
file is kept there too, and is part of a row that is read whole.

In both, `run` lets only one transaction at a time change a file's rows. What
it has read therefore still holds when it writes, on every database: a limit
can be counted and then filled, and the highest id is still the highest.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .moved_files import MovedFile, reach
from .state_db import StateDatabase, Transaction
from .tables import Table, key_for

log = logging.getLogger(__name__)

#: How `extra` holds bytes, which JSON cannot.
_BYTES = "~bytes"


class FileTable:
    """One table of a SQLite file, and the table its rows go to in the database.

    `key` is its primary key in the file. In the database that is the column
    `table.key`, which holds a digest where the text itself cannot be a key.
    `computed(row)` gives columns that only the database has.
    """

    def __init__(self, name: str, key: tuple[str, ...], table: Table,
                 computed: Callable[[dict], dict] | None = None):
        self.name = name
        self.key = key
        self.table = table
        self._computed = computed or (lambda row: {})
        self._types = {column.name: column for column in table.columns
                       if not column.computed and column.name != "extra"
                       and (column is not table.key or column.name in key)}
        self.columns = tuple(self._types)
        self.scoped = any(column.name == "scope" for column in table.columns)

    def key_of(self, row: dict) -> Any:
        """The value of the database's key column for this row."""
        values = [row.get(name) for name in self.key]
        if self.table.key.type == "int":
            return values[0]
        if len(values) == 1 and isinstance(values[0], str):
            return key_for(values[0])
        return key_for(json.dumps([_packed(value) for value in values]))

    def encode(self, row: dict, scope: str, kind: str, key: Any = None) -> tuple:
        """A row of the file as a row of the database."""
        key = self.key_of(row) if key is None else key
        name = self.table.key.name
        fields = {column: _packed(value) for column, value in row.items()
                  if value is not None or column == name}
        if fields.get(name) == key:
            del fields[name]
        computed = {**self._computed(row), **({"scope": scope} if self.scoped else {})}
        return self.table.encode(key, fields, kind, **computed)

    def decode(self, names: tuple[str, ...], row: tuple) -> dict:
        """A row of the file from these columns of the database, and `extra`."""
        *values, extra = row
        found = {name: self._types[name].from_db(value)
                 for name, value in zip(names, values, strict=True)}
        if extra is not None:
            parsed = json.loads(extra)
            if isinstance(parsed.get("~no-key"), dict):
                parsed = parsed["~no-key"]
            found.update((name, _unpacked(value)) for name, value in parsed.items()
                         if name in found or names is self.columns)
        return found


class Rows:
    """The rows of one file during a transaction, in the file or in the database.

    `where` is SQL for all databases, with `?` for `values`; `tail` is what
    comes after it: ORDER BY, LIMIT.
    """

    def __init__(self, tx: Transaction, scope: str, *, in_file: bool):
        self._tx = tx
        self._scope = scope
        self._in_file = in_file

    def _from(self, of: FileTable, where: str, values: Iterable) -> tuple[str, tuple]:
        """The table and condition that pick this file's rows, and the values for it."""
        name = of.name if self._in_file else of.table.name
        values = tuple(values)
        if of.scoped and not self._in_file:
            where = '"scope" = ?' + (f" AND ({where})" if where else "")
            values = (self._scope, *values)
        return f'FROM "{name}"' + (f" WHERE {where}" if where else ""), values

    def select(self, of: FileTable, what: str, where: str = "", values: Iterable = (),
               tail: str = "") -> list[tuple]:
        """SQL such as a sum or a count, over the rows that meet a condition."""
        source, values = self._from(of, where, values)
        return self._tx.rows(f"SELECT {what} {source} {tail}".rstrip(), values)

    def find(self, of: FileTable, where: str = "", values: Iterable = (), tail: str = "",
             *, columns: tuple[str, ...] = ()) -> list[dict]:
        """The rows that meet a condition, whole or only some `columns` of them."""
        names = columns or of.columns
        listed = ", ".join(f'"{name}"' for name in (names if self._in_file else (*names, "extra")))
        rows = self.select(of, listed, where, values, tail)
        if self._in_file:
            return [dict(zip(names, row, strict=True)) for row in rows]
        return [of.decode(names, row) for row in rows]

    def get(self, of: FileTable, *key: Any) -> dict | None:
        """The row with this primary key, or None."""
        return next(iter(self.find(of, *self._is(of, key))), None)

    def _is(self, of: FileTable, key: tuple) -> tuple[str, tuple]:
        """The condition for one primary key."""
        if self._in_file:
            return " AND ".join(f'"{name}" = ?' for name in of.key), key
        return f'"{of.table.key.name}" = ?', (of.key_of(dict(zip(of.key, key, strict=True))),)

    def count(self, of: FileTable, where: str = "", values: Iterable = ()) -> int:
        """How many rows meet a condition."""
        return int(self.select(of, "COUNT(*)", where, values)[0][0])

    def next_id(self, of: FileTable, given: FileTable | None = None) -> int:
        """The id after the highest one, as SQLite gives it to a new row.

        For an AUTOINCREMENT table, `given` is the file's `sqlite_sequence`:
        the highest id each table ever gave out, so none is used twice.
        """
        last = int(self.select(of, 'MAX("id")')[0][0] or 0)
        if given:
            last = max(last, (self.get(given, of.name) or {"seq": 0})["seq"])
            if not self._in_file:       # where SQLite notes it itself
                self.put(given, {"name": of.name, "seq": last + 1})
        return last + 1

    def add(self, of: FileTable, row: dict) -> None:
        """Insert a new row. The database refuses one whose key is taken."""
        if self._in_file:
            self._insert(of, row, "")
        else:
            of.table.add(self._tx, [self._encode(of, row)])

    def put(self, of: FileTable, row: dict) -> None:
        """Insert a row, or replace the one with its primary key."""
        if self._in_file:
            keys = ", ".join(f'"{name}"' for name in of.key)
            rest = ", ".join(f'"{name}" = excluded."{name}"' for name in of.columns
                             if name not in of.key)
            self._insert(of, row, f" ON CONFLICT ({keys}) DO UPDATE SET {rest}")
        else:
            of.table.put(self._tx, [self._encode(of, row)])

    def _insert(self, of: FileTable, row: dict, otherwise: str) -> None:
        names = ", ".join(f'"{name}"' for name in of.columns)
        marks = ", ".join("?" * len(of.columns))
        self._tx.execute(f'INSERT INTO "{of.name}" ({names}) VALUES ({marks}){otherwise}',
                         [row.get(name) for name in of.columns])

    def _encode(self, of: FileTable, row: dict) -> tuple:
        for value in row.values():
            if isinstance(value, str):
                # Refused by the file, so it could not be moved back there.
                value.encode("utf-8")
        return of.encode(row, self._scope, self._tx.kind)

    def remove(self, of: FileTable, where: str, values: Iterable = ()) -> int:
        """Delete the rows that meet a condition; how many there were."""
        source, values = self._from(of, where, values)
        return self._tx.execute(f"DELETE {source}", values)

    def drop(self, of: FileTable, *key: Any) -> int:
        """Delete the row with this primary key; 0 when there is none."""
        return self.remove(of, *self._is(of, key))

    def load(self, of: FileTable, rows: list[dict]) -> None:
        """Make the database hold exactly `rows`, which were read from the file, and check it."""
        source, values = self._from(of, "", ())
        self._tx.execute(f"DELETE {source}", values)
        encoded, taken = [], set()
        for row in rows:
            key = first = of.key_of(row)
            while key in taken:     # SQLite takes several rows without a key.
                key = key_for(f"{first}~{len(taken)}")
            taken.add(key)
            encoded.append(of.encode(row, self._scope, self._tx.kind, key))
        of.table.add(self._tx, encoded)
        if _comparable(self.find(of)) != _comparable(rows):
            raise ValueError(f"the database did not give back the rows of {of.name}")


class SqliteTables:
    """The tables of one private SQLite file, wherever they are.

    `connect()` opens the file, ready for use. `prepare(connection)` gives any
    SQLite connection the file's layout, also one with an older version of it.
    With a `database`, `scope` tells the rows of several files apart, and
    `opened(rows)`, called once before anything else uses them, returns
    whether it changed any.

    With a database, a file that cannot be moved in fails every use until it
    can be; it is never taken for an empty one or written over.
    """

    def __init__(self, path: str | Path, tables: Iterable[FileTable], *,
                 connect: Callable[[], sqlite3.Connection],
                 prepare: Callable[[sqlite3.Connection], None],
                 database: StateDatabase | None = None, scope: str = "",
                 opened: Callable[[Rows], bool] | None = None):
        self.path = Path(path)
        self.database = database
        self._tables = tuple(tables)
        self._connect = connect
        self._prepare = prepare
        self._scope = scope
        self._opened = opened
        self._ready = False
        self._opening = threading.Lock()
        self._failure = ""
        if database is not None:
            name = "file:" + hashlib.sha256(scope.encode("utf-8", "surrogatepass")).hexdigest()[:24]
            self._file = MovedFile(database, path, name=name,
                                   copy_in=self._copy_in, copy_out=self._copy_out)

    # -- use -------------------------------------------------------------------

    def query(self, work: Callable[[Rows], Any], *, snapshot: bool = False) -> Any:
        """Run `work(rows)`, which only reads, and return what it returns.

        With `snapshot`, everything it reads is from one moment.
        """
        if self.database is None:
            with contextlib.closing(self._connect()) as con:
                tx = Transaction(con.cursor(), "sqlite")
                if snapshot:
                    tx.cursor.execute("BEGIN")
                return work(Rows(tx, "", in_file=True))
        reach(self.open)

        def read(tx):
            # The others do that by themselves.
            if snapshot and tx.kind == "postgresql":
                tx.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            return work(self._rows(tx))
        return reach(lambda: self.database.query(read))

    def run(self, work: Callable[[Rows], Any]) -> Any:
        """Run `work(rows)` in one transaction, alone, and return what it returns.

        `work` may be called again, so it must not change anything else.
        """
        if self.database is None:
            with contextlib.closing(self._connect()) as con:
                tx = Transaction(con.cursor(), "sqlite")
                tx.cursor.execute("BEGIN IMMEDIATE")
                result = work(Rows(tx, "", in_file=True))
                con.commit()
                return result
        reach(self.open)

        def alone(tx):
            self._file.touch(tx)
            return work(self._rows(tx))
        result = reach(lambda: self.database.run(alone))
        self._file.changed()
        return result

    def exists(self) -> bool:
        """Whether anything was ever kept here. Creates nothing."""
        if self._ready or self.path.exists():
            return True
        return self.database is not None and reach(
            lambda: self.database.query(lambda tx: tx.document(self._file.name))) is not None

    def _rows(self, tx: Transaction) -> Rows:
        return Rows(tx, self._scope, in_file=False)

    # -- moving in and out -----------------------------------------------------

    def open(self) -> None:
        """With a database: move the file in, unless that was done. Raises when it cannot be."""
        if self.database is None or self._ready and not self._file.turned_up():
            return
        with self._opening:
            if self._ready and not self._file.turned_up():
                return
            try:
                self._settle()
                moved = self._file.move_in()
                # Not for a late file that is not used: what is under way goes on.
                if self._opened and (moved or not self._ready):
                    self.database.run(self._begin)
            except Exception as err:
                # Every use tries again; say it once. A driver's message can hold the
                # database's address and user.
                ours = isinstance(err, (OSError, ValueError, sqlite3.Error))
                reason = f"{type(err).__name__}: {err}" if ours else type(err).__name__
                if self._failure != reason:
                    self._failure = reason
                    log.error("%s could not be moved into the database (%s). Nothing was changed, "
                              "and what needs it fails until this is fixed.",
                              self.path.name, self._failure)
                if isinstance(err, (OSError, ValueError)):
                    raise
                raise OSError(f"{self.path.name} could not be moved into the database "
                              f"({type(err).__name__})") from None
            self._ready = True

    def _begin(self, tx: Transaction) -> None:
        if self._opened(self._rows(tx)):
            self._file.touch(tx)

    def leave(self) -> None:
        """Write the file from the tables, on an orderly stop."""
        if self._ready:
            self._settle()
            self._file.leave()

    def _settle(self) -> None:
        """Bring into the file what a killed ROMarr left in a journal beside it.

        The last changes can be in there alone, and SQLite would apply it to
        whatever file is put in this one's place.
        """
        if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
            raise ValueError(f"{self.path.name} must be a regular file")
        journals = [path for path in (Path(f"{self.path}-wal"), Path(f"{self.path}-journal"))
                    if path.exists()]
        if not journals:
            return
        if not self.path.exists():
            for journal in journals:
                journal.unlink()
            return
        changed = max(path.stat().st_mtime_ns for path in (self.path, *journals))
        with contextlib.closing(sqlite3.connect(self.path, timeout=5)) as con:
            con.execute('SELECT COUNT(*) FROM "sqlite_master"').fetchone()
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if any(journal.exists() for journal in journals):
            raise OSError(f"{self.path.name} is in use by another program")
        # When its content changed, which decides between it and the tables.
        os.utime(self.path, ns=(changed, changed))

    def _copy_in(self, tx: Transaction, path: Path) -> None:
        with contextlib.closing(sqlite3.connect(":memory:")) as copy:
            # A copy, so that an older layout is brought up to date there.
            with contextlib.closing(sqlite3.connect(path, timeout=5)) as source:
                # backup() would wait for a lock without end; this gives up.
                source.execute("BEGIN")
                source.execute('SELECT COUNT(*) FROM "sqlite_master"').fetchone()
                source.backup(copy)
            copy.text_factory = lambda text: text.decode("utf-8", "surrogateescape")
            self._prepare(copy)
            for of in self._tables:
                found = copy.execute(f'SELECT * FROM "{of.name}"')
                names = [column[0] for column in found.description]
                rows = [{**dict.fromkeys(of.columns), **dict(zip(names, row, strict=True))} for row in found]
                self._rows(tx).load(of, [
                    {name: value for name, value in row.items() if value is not None or name in of.columns}
                    for row in rows])

    def _copy_out(self, tx: Transaction, path: Path) -> None:
        write_sqlite(path, self._tables, self._prepare, self._rows(tx))


def write_sqlite(path: Path, tables: Iterable[FileTable],
                 prepare: Callable[[sqlite3.Connection], None], rows: Rows) -> None:
    """Fill the empty file `path` with a SQLite database of these rows."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        prepare(con)
        for of in tables:
            found = rows.find(of)
            for name in dict.fromkeys(name for row in found for name in row if name not in of.columns):
                con.execute(f'ALTER TABLE "{of.name}" ADD COLUMN {_quoted(name)}')
            for row in found:
                names, values = ", ".join(map(_quoted, row)), list(row.values())
                try:
                    marks = ", ".join("?" * len(values))
                    con.execute(f'INSERT INTO "{of.name}" ({names}) VALUES ({marks})', values)
                except UnicodeEncodeError:
                    # Text that was not valid in the file it came from.
                    marks = ", ".join("CAST(? AS TEXT)" if isinstance(value, str) else "?"
                                      for value in values)
                    con.execute(f'INSERT INTO "{of.name}" ({names}) VALUES ({marks})',
                                [value.encode("utf-8", "surrogateescape")
                                 if isinstance(value, str) else value for value in values])
        con.commit()


def sqlite_bytes(tx: Transaction, tables: Iterable[FileTable],
                 prepare: Callable[[sqlite3.Connection], None], scope: str = "") -> bytes | None:
    """The SQLite file that holds the database's rows of one `scope`; None without any."""
    rows = Rows(tx, scope, in_file=False)
    if not any(map(rows.count, tables)):
        return None
    with tempfile.TemporaryDirectory(prefix="romarr-") as folder:
        path = Path(folder) / "export.db"
        write_sqlite(path, tables, prepare, rows)
        return path.read_bytes()


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _packed(value: Any) -> Any:
    return {_BYTES: value.hex()} if isinstance(value, bytes) else value


def _unpacked(value: Any) -> Any:
    return bytes.fromhex(value[_BYTES]) if isinstance(value, dict) and _BYTES in value else value


def _comparable(rows: list[dict]) -> list[str]:
    """Rows in an order of their own, as text."""
    return sorted(json.dumps([_packed(value) for value in row.values()]) for row in rows)
