"""Typed tables that hold what ROMarr otherwise keeps in JSON files.

ROMarr works on its state in memory, as plain dicts and dataclasses. This is
the part between that and a database: it describes a table once for SQLite,
PostgreSQL and MariaDB, turns rows into columns and back without losing
anything, and works out which rows changed so that only those are written.

Radarr and Sonarr are laid out the same way: a table for each kind of thing,
real columns for what is searched or worth reading in `psql`, and JSON text for
the rest of a row (their `Settings` column, `extra` here).

Nothing here knows what the tables are for; see `state_tables.py`.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from collections.abc import Callable, Iterable
from dataclasses import MISSING, dataclass
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime, timedelta
from typing import Any

#: The longest text an index can hold on every database: MariaDB allows 3072
#: bytes for a whole index, and a character takes up to four.
KEY_LENGTH = 255

_TYPES = {
    #          SQLite      PostgreSQL                   MySQL and MariaDB
    # Compared byte by byte everywhere. On PostgreSQL that also keeps indexes
    # right when an update of the server's image changes its sorting rules.
    "key":   ("TEXT", 'TEXT COLLATE "C"', f"VARCHAR({KEY_LENGTH})"),
    "text":  ("TEXT", "TEXT", "LONGTEXT"),
    "json":  ("TEXT", "TEXT", "LONGTEXT"),
    "int":   ("INTEGER", "BIGINT", "BIGINT"),
    "bool":  ("INTEGER", "BOOLEAN", "BOOLEAN"),
    "real":  ("REAL", "DOUBLE PRECISION", "DOUBLE"),
    "time":  ("TEXT", "TIMESTAMP WITH TIME ZONE", "DATETIME(6)"),
}
_KINDS = ("sqlite", "postgresql", "mysql")


def _storable(text: str) -> bool:
    """PostgreSQL refuses NUL, and no database takes half a surrogate pair."""
    if "\0" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


#: What a key that is a digest starts with.
_DIGEST = "sha256:"


def key_for(text: str) -> str:
    """`text` as a primary key that means the same to every database.

    Almost always `text` itself. What a database would cut short, refuse, or
    take for another key (MariaDB ignores trailing spaces) becomes a digest.
    So does what looks like one, so two texts never have the same key.
    """
    if (0 < len(text) <= KEY_LENGTH and text == text.strip() and _storable(text)
            and not text.startswith(_DIGEST)):
        return text
    return _DIGEST + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


#: In a row that goes by a name: the row itself, when it has a field called like
#: this or like the one that holds its name.
_ROW = "~row"


def named(name: str, fields: dict, *, mark: str = "~name", say: bool = False) -> tuple[str, dict]:
    """The key and fields that `fields` is stored under.

    The field `mark` holds the name where that cannot be the key as it is, and
    with `say` always.
    """
    key = key_for(name)
    if mark in fields or _ROW in fields:
        return key, {mark: name, _ROW: fields}
    return key, {**fields, mark: name} if say or key != name else fields


def unnamed(key: str, fields: dict, *, mark: str = "~name") -> tuple[str, dict]:
    """The name and fields `named` was given."""
    if mark not in fields:
        return key, fields
    if _ROW in fields:
        return fields[mark], fields[_ROW]
    return fields[mark], {field: value for field, value in fields.items() if field != mark}


def _parse_time(value: Any) -> datetime | None:
    """A UTC time written the way ROMarr writes them, or None."""
    try:
        when = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    # Only one that comes back as the same text.
    same = when.utcoffset() == timedelta(0) and when.isoformat() == value and when.year >= 1970
    return when if same else None


@dataclass(frozen=True)
class Column:
    """One column. `computed` ones are written for searching and never read back."""

    name: str
    type: str = "text"
    computed: bool = False
    required: bool = False

    def takes(self, value: Any) -> bool:
        """Whether this column gives back exactly `value`."""
        if self.type == "json":
            return True
        if self.type in ("key", "text"):
            return (isinstance(value, str) and _storable(value)
                    and (self.type == "text" or len(value) <= KEY_LENGTH))
        if self.type == "bool":
            return isinstance(value, bool)
        if self.type == "int":
            return type(value) is int and -2**63 <= value < 2**63
        if self.type == "real":
            return (type(value) is float and math.isfinite(value)
                    or type(value) is int and abs(value) <= 2**53)
        return _parse_time(value) is not None

    def to_db(self, value: Any, kind: str) -> Any:
        """`value`, which this column `takes`, as the driver wants it."""
        if self.type == "json":
            return json.dumps(value)
        if self.type == "real":
            return float(value)
        if self.type == "time" and kind != "sqlite":
            when = _parse_time(value)
            return when.replace(tzinfo=None) if kind == "mysql" else when
        return value

    def from_db(self, value: Any) -> Any:
        """What `to_db` was given."""
        if value is None:
            return None
        if self.type == "json":
            return json.loads(value)
        if self.type == "bool":
            return bool(value)
        if self.type == "time" and isinstance(value, datetime):
            return (value.replace(tzinfo=UTC) if value.tzinfo is None
                    else value.astimezone(UTC)).isoformat()
        return value


#: In `extra`: True when the row has no field of its own named like the primary
#: key, and the whole row when it has a field with this name.
_NO_KEY = "~no-key"


class Table:
    """A table, and how a row of it maps to a dict.

    A field with a column goes there. One without, or one whose value the
    column cannot give back exactly (a hand-edited file can hold anything),
    goes into the JSON column `extra`, so nothing is ever lost or refused.

    `defaults` are a dataclass's: a field still at its default is left out.

    `primary` names the primary key's columns where `key` alone is not unique,
    and `unique` further sets of columns no two rows may share.
    """

    def __init__(self, name: str, *columns: Column, key: Column | None = None,
                 indexes: Iterable[tuple[str, ...]] = (), key_is_field: bool = True,
                 extra: bool = True, of: type | None = None,
                 primary: tuple[str, ...] = (), unique: Iterable[tuple[str, ...]] = ()):
        self.name = name
        key = self.key = key or Column("id", "key", required=True)
        self.key_is_field = key_is_field
        self.columns = (key, *columns, *((Column("extra", "json"),) if extra else ()))
        self.indexes = tuple(indexes)
        self.primary = primary or (key.name,)
        self.unique = tuple(unique)
        self.extra = extra
        self.defaults = _defaults(of) if of else {}
        self._fields = tuple(c for c in columns if not c.computed)
        self._names = ", ".join(f'"{c.name}"' for c in self.columns)

    # -- the schema ----------------------------------------------------------

    def create(self, tx) -> None:
        """Create the table and its indexes where they do not exist yet."""
        at = _KINDS.index(tx.kind)
        lines = [f'"{c.name}" {_TYPES[c.type][at]}{" NOT NULL" if c.required else ""}'
                 for c in self.columns]
        lines.append(f"PRIMARY KEY ({_listed(self.primary)})")
        named = [(kind, f"{short}_{self.name}_{'_'.join(cols)}", _listed(cols))
                 for kind, short, all_cols in (("INDEX", "ix", self.indexes),
                                               ("UNIQUE INDEX", "uq", self.unique))
                 for cols in all_cols]
        options = ""
        if tx.kind == "mysql":
            # Its DDL cannot be rolled back, so the indexes come with the table.
            lines += [f'{kind} "{index}" ({cols})' for kind, index, cols in named]
            options = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin"
        body = ", ".join(lines)
        tx.execute(f'CREATE TABLE IF NOT EXISTS "{self.name}" ({body}){options}')
        if tx.kind != "mysql":
            for kind, index, cols in named:
                tx.execute(f'CREATE {kind} IF NOT EXISTS "{index}" ON "{self.name}" ({cols})')

    # -- rows ----------------------------------------------------------------

    def encode(self, key: Any, fields: dict, kind: str, **computed: Any) -> tuple:
        """One row's column values, in order."""
        values, kept = {}, set()
        for column in self._fields:
            if column.name in fields and column.takes(fields[column.name]):
                values[column.name] = column.to_db(fields[column.name], kind)
                kept.add(column.name)
        for name, value in computed.items():
            column = next(c for c in self.columns if c.name == name)
            values[name] = column.to_db(value, kind) if column.takes(value) else None
        if self.extra:
            extra = {}
            if self.key_is_field:
                if self.key.name not in fields:
                    extra[_NO_KEY] = True
                elif fields[self.key.name] == key:
                    kept.add(self.key.name)
            for name, value in fields.items():
                if name not in kept and not (name != self.key.name and self._is_default(name, value)):
                    extra[name] = value
            if _NO_KEY in fields:
                extra = {_NO_KEY: fields}
            values["extra"] = json.dumps(extra) if extra else None
        values[self.key.name] = key
        return tuple(values.get(c.name) for c in self.columns)

    def _is_default(self, name: str, value: Any) -> bool:
        default = self.defaults.get(name, MISSING)
        return type(default) is type(value) and default == value

    def decode(self, row: tuple) -> tuple[Any, dict]:
        """A row as `SELECT` returned it: its key, and the fields it was made from."""
        fields = {}
        key = row[0]
        if self.key_is_field:
            fields[self.key.name] = key
        for column, value in zip(self.columns[1:], row[1:], strict=True):
            if value is not None and not column.computed and column.name != "extra":
                fields[column.name] = column.from_db(value)
        if self.extra and row[-1] is not None:
            extra = json.loads(row[-1])
            mark = extra.pop(_NO_KEY, False)
            if isinstance(mark, dict):
                return key, mark
            if mark:
                fields.pop(self.key.name, None)
            fields.update(extra)
        return key, fields

    def select(self, tx, tail: str = "", values=()) -> list[tuple]:
        """Every row, or those `tail` (WHERE, ORDER BY, LIMIT) leaves."""
        return tx.rows(f'SELECT {self._names} FROM "{self.name}" {tail}'.rstrip(), values)

    def add(self, tx, rows: Iterable[tuple]) -> None:
        """Insert encoded rows. The database refuses one whose key is taken."""
        marks = ", ".join("?" * len(self.columns))
        tx.many(f'INSERT INTO "{self.name}" ({self._names}) VALUES ({marks})', rows)

    def put(self, tx, rows: Iterable[tuple], *, keep: tuple[str, ...] = ()) -> None:
        """Insert encoded rows, replacing those with the same key.

        A row that is there already keeps its value in the columns `keep`. Not
        for a table with `unique` columns: MariaDB would also replace a row
        that only shares those.
        """
        marks = ", ".join("?" * len(self.columns))
        rest = [c.name for c in self.columns if c.name not in (*self.primary, *keep)]
        if tx.kind == "mysql":
            update = "ON DUPLICATE KEY UPDATE " + ", ".join(f'"{c}" = VALUES("{c}")' for c in rest)
        else:
            update = (f"ON CONFLICT ({_listed(self.primary)}) DO UPDATE SET "
                      + ", ".join(f'"{c}" = excluded."{c}"' for c in rest))
        tx.many(f'INSERT INTO "{self.name}" ({self._names}) VALUES ({marks}) {update}', rows)

    def remove(self, tx, keys: Iterable[Any]) -> None:
        """Delete the rows with these keys."""
        keys = list(keys)
        for at in range(0, len(keys), 500):
            some = keys[at:at + 500]
            tx.execute(f'DELETE FROM "{self.name}" WHERE "{self.key.name}" IN '
                       f'({", ".join("?" * len(some))})', some)

    def clear(self, tx, scope: str = "") -> None:
        """Delete every row, or those of one `scope`."""
        tx.execute(f'DELETE FROM "{self.name}"' + (' WHERE "scope" = ?' if scope else ""),
                   (scope,) if scope else ())


def _listed(names: Iterable[str]) -> str:
    """Column names as SQL lists them."""
    return ", ".join(f'"{name}"' for name in names)


def _defaults(of: type) -> dict[str, Any]:
    """A dataclass's fixed and empty defaults; never one that is made anew, like a time."""
    out = {}
    for field in dataclass_fields(of):
        if field.default is not MISSING:
            out[field.name] = field.default
        elif field.default_factory in (list, dict, tuple):
            out[field.name] = field.default_factory()
    return out


#: One row for a mirror: its key, its fields, and a function giving the
#: computed columns, called only for a row that is written.
Row = tuple[str, dict, "Callable[[], dict] | None"]


@dataclass
class Changes:
    """What one save has to write to one table."""

    put: list[tuple]
    remove: list[str]
    kept: dict[str, _Held]
    top: int


class Mirror:
    """A table that follows a list held in memory.

    It remembers what the table holds, so `changes` can compare every row and
    return only those that differ, however they were changed. That costs about
    a microsecond a row, against rewriting them all.

    Rows keep their order through a `position` column when the table has one.
    A table with a `scope` column holds several lists, each with its own mirror.
    """

    def __init__(self, table: Table, scope: str = ""):
        self.table = table
        self.scope = scope
        self.ordered = any(c.name == "position" for c in table.columns)
        self._held: dict[str, _Held] = {}
        self._top = 0

    def loaded(self, rows: Iterable[tuple[str, dict, int]]) -> None:
        """Take over what was just read from the table."""
        self._held = {key: _Held.of(fields, position) for key, fields, position in rows}
        self._top = max((held.position for held in self._held.values()), default=0)

    def changes(self, rows: Iterable[Row], kind: str) -> Changes:
        """Compare `rows` with what the table holds. Changes nothing itself."""
        put, new, taken = [], {}, set()
        last, top, known = 0, self._top, 0
        for key, fields, computed in rows:
            if key in taken:
                # Two rows with one id: keep both, as the JSON file does.
                key = next(k for n in range(2, len(taken) + 3)
                           if (k := key_for(f"{key}~{n}")) not in taken)
            taken.add(key)
            held = self._held.get(key)
            position = held.position if held else 0
            if self.ordered and position <= last:
                position = top + 1
            last, top = position, max(top, position)
            if held:
                known += 1
                if held.position == position and held.same(fields):
                    continue
            new[key] = _Held.of(fields, position)
            more = computed() if computed else {}
            if self.ordered:
                more["position"] = position
            if self.scope:
                more["scope"] = self.scope
            put.append(self.table.encode(key, fields, kind, **more))
        remove = ([key for key in self._held if key not in taken]
                  if known < len(self._held) else [])
        return Changes(put, remove, new, top)

    def select(self, tx) -> list[tuple]:
        """The rows of this list, in order."""
        tail = 'WHERE "scope" = ? ' if self.scope else ""
        return self.table.select(tx, tail + ('ORDER BY "position"' if self.ordered else ""),
                                 (self.scope,) if self.scope else ())

    def saved(self, changes: Changes) -> None:
        """The transaction that wrote `changes` was committed."""
        for key in changes.remove:
            self._held.pop(key, None)
        self._held.update(changes.kept)
        self._top = changes.top


class WrittenSince(Exception):
    """The tables no longer hold what this ROMarr last knew them to hold."""


class MirrorGroup:
    """Mirrors that are read and saved together, with a revision that says when to read again.

    Writing only the differences is right only while memory knows what the
    tables hold. Two things break that: a newer ROMarr that took the database
    over, saved, and then failed to start and gave it back; and a connection
    lost while committing, which leaves the outcome unknown. Each save raises
    the revision and checks it first, so both show, as `WrittenSince`.

    The revision is kept in the row `marker` of `romarr_state`, as JSON, with
    whatever else the caller puts there.
    """

    def __init__(self, marker: str, tables: Iterable[Table], *, scope: str = ""):
        self.name = marker
        self.mirrors = {table.name: Mirror(table, scope) for table in tables}
        self.marker: dict[str, Any] = {}
        #: Whether the last save is known to have been kept, or undone. While
        #: it is not, "nothing changed" is no reason to skip a save.
        self.certain = True

    def load(self, tx) -> dict[str, list[tuple[Any, dict]]]:
        """Every table's rows, in order, as keys and fields."""
        return self.loaded(*self.read(tx))

    def read(self, tx) -> tuple[dict[str, Any], dict[str, list[tuple[Any, dict, int]]]]:
        """The marker, and every table's rows with their positions. Remembers nothing."""
        marker, found = self.stored(tx), {}
        for name, mirror in self.mirrors.items():
            rows = mirror.select(tx)
            found[name] = [(*mirror.table.decode(row), row[1] if mirror.ordered else 0)
                           for row in rows]
        return marker, found

    def loaded(self, marker: dict[str, Any],
               found: dict[str, list[tuple[Any, dict, int]]]) -> dict[str, list[tuple[Any, dict]]]:
        """Take over what `read` returned, once all that belongs with it was read too."""
        self.marker = marker
        for name, rows in found.items():
            self.mirrors[name].loaded(rows)
        self.certain = True
        return {name: [(key, fields) for key, fields, _ in rows] for name, rows in found.items()}

    def stored(self, tx) -> dict[str, Any]:
        """The marker as the database has it; empty when it has none."""
        row = tx.document(self.name)
        return json.loads(row[0]) if row else {}

    def changes(self, rows: dict[str, Iterable[Row]], kind: str) -> dict[str, Changes]:
        """What each table needs. A table that `rows` leaves out becomes empty."""
        return {name: mirror.changes(rows.get(name, ()), kind)
                for name, mirror in self.mirrors.items()}

    def write(self, tx, changes: dict[str, Changes], **marker: Any) -> dict[str, Any]:
        """Send `changes`, inside the caller's transaction; the new marker, for `saved`."""
        self.certain = False
        if self.stored(tx).get("revision") != self.marker.get("revision"):
            raise WrittenSince(self.name)
        for name, change in changes.items():
            table = self.mirrors[name].table
            table.remove(tx, change.remove)
            table.put(tx, change.put)
        after = {**self.marker, **marker, "revision": self.marker.get("revision", 0) + 1}
        tx.put_document(self.name, json.dumps(after))
        return after

    def saved(self, changes: dict[str, Changes], marker: dict[str, Any]) -> None:
        """The transaction `write` was part of has been committed."""
        self.marker = marker
        self.certain = True
        for name, change in changes.items():
            self.mirrors[name].saved(change)

    def start_over(self, tx) -> None:
        """Empty the tables, inside the caller's transaction, and forget what they held."""
        self.marker = self.stored(tx)
        for name, mirror in self.mirrors.items():
            mirror.table.clear(tx, mirror.scope)
            self.mirrors[name] = Mirror(mirror.table, mirror.scope)


@dataclass(slots=True)
class _Held:
    """A row as the table has it. `types` and `nested` are what `==` does not see."""

    fields: dict
    position: int
    types: tuple
    nested: tuple

    @classmethod
    def of(cls, fields: dict, position: int) -> _Held:
        return cls(_frozen(fields), position, tuple(map(type, fields.values())), _nested(fields))

    def same(self, fields: dict) -> bool:
        """Equal, and of the same types: to Python, True equals 1 and 1.0."""
        return (self.fields == fields and self.types == tuple(map(type, fields.values()))
                and (not self.nested or self.nested == _nested(fields)))


def _nested(fields: dict) -> tuple:
    """The text of every value that holds others."""
    return tuple([repr(value) for value in fields.values()
                  if value and value.__class__ in (dict, list, tuple)])


def _frozen(fields: dict) -> dict:
    """A copy that later changes to the row do not reach."""
    return {name: copy.deepcopy(value) if isinstance(value, (dict, list, set)) else value
            for name, value in fields.items()}
