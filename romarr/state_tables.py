"""ROMarr's state in tables, for installs that set `ROMARR_DATABASE_URL`.

Laid out as Radarr and Sonarr lay out theirs: history, blocklist, indexers,
download clients and so on each have a table, and the settings are one table of
names and values. `Store` still works on all of it in memory. This module reads
it at start-up and then writes only the rows a change touched.

**History** is the exception to "all of it": memory holds the newest
`Store.MAX_EVENTS`, the table keeps every event, and `older_history` reads
the rest from it.

**Moving in.** The first start on a database copies the state document (the
row an earlier ROMarr kept there, or `romarr.json`) into the tables in one
transaction, reads it back, and compares. If anything differs, nothing is
changed and ROMarr does not start. The document is left where it was.

**Moving back.** On every orderly stop the document is brought up to date, so
an older ROMarr started on the same database carries on from there. When this
one is started again after that, it sees that the document is the newer of the
two and copies it in again. `python -m romarr export` writes the files instead.

Encrypted state (`ROMARR_ENCRYPT_STATE`) stays one sealed document.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterable
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import account_roles, backlog_tables, soundtrack_records
from .file_tables import FILE_TABLES, exported
from .state_db import (
    ENV_VAR,
    ROW_ID,
    DatabaseUnavailable,
    StateDatabase,
    describe,
    from_env,
)
from .store import (
    Event,
    QueueItem,
    StateUnreadable,
    Store,
    SwitchCompressionJob,
    WantedItem,
    _rows,
    title_key,
)
from .tables import Changes, Column, MirrorGroup, Table, WrittenSince, key_for

log = logging.getLogger(__name__)

#: The row of `romarr_state` that says the tables are in use.
MARKER = "tables"
#: Left for an older ROMarr in place of a document the server has no room for.
#: It stops on this, where an old document would quietly take it back in time.
NO_DOCUMENT = '["romarr-state-tables"]'

_POSITION = Column("position", "int", computed=True, required=True)
_GAME_KEY = Column("game_key", "key", computed=True)


def _rows_table(name: str, *columns: Column, **options: Any) -> Table:
    """A table of rows that keep their order."""
    return Table(f"romarr_{name}", _POSITION, *columns, **options)


HISTORY = Table(
    "romarr_history",
    Column("kind", "key"), Column("at", "time"), Column("game"), Column("platform", "key"),
    _GAME_KEY, Column("release"), Column("detail"), Column("indexer", "key"),
    Column("library"), Column("seeders", "int"), Column("size", "int"),
    Column("patch_base", "key", computed=True),
    key=Column("id", "int", required=True), key_is_field=False, of=Event,
    # One game's timeline, one kind of event, and a game's patches; each newest first.
    indexes=(("platform", "game_key", "id"), ("kind", "id"), ("patch_base", "id")))

QUEUE = _rows_table(
    "queue", Column("state", "key"), Column("game"), Column("platform", "key"), Column("release"),
    Column("detail"), Column("at", "time"), Column("imported_at", "time"), Column("indexer", "key"),
    Column("seeders", "int"), Column("size", "int"), Column("release_id"), Column("download_id"),
    Column("download_client", "key"), Column("external_request_id"), Column("manual", "bool"),
    Column("release_fault", "bool"), Column("blocklisted", "bool"), of=QueueItem)

WANTED = _rows_table(
    "wanted", Column("game"), Column("platform", "key"), Column("monitored", "bool"),
    Column("added", "time"), Column("attempts", "int"), Column("searched_at", "time"),
    Column("last_error"), Column("preferred_group"), key_is_field=False, of=WantedItem)

SWITCH_JOBS = _rows_table(
    "switch_jobs", Column("source"), Column("platform", "key"), Column("game"), Column("job_id"),
    Column("endpoint"), key_is_field=False, of=SwitchCompressionJob)

INDEXER_STATUS = _rows_table(
    "indexer_status", Column("name"), Column("level", "int"), Column("until", "real"),
    Column("by", "key"), key_is_field=False)

SETTINGS = Table("romarr_settings", Column("value", "json", required=True),
                 key=Column("name", "key", required=True), key_is_field=False)


def _provider(name: str) -> Table:
    """A configured indexer, client or list: the common part, then its own settings."""
    return _rows_table(name, Column("name"), Column("type", "key"), Column("enable", "bool"))


#: Settings that are lists of rows, and the table each one gets.
LISTS: dict[str, Table] = {
    "indexers": _provider("indexers"),
    "download_clients": _provider("download_clients"),
    "connections": _provider("connections"),
    "import_lists": _provider("import_lists"),
    "metadata_providers": _provider("metadata_providers"),
    "libraries": _provider("libraries"),
    "blocklist": _rows_table(
        "blocklist", Column("title"), Column("reason"), Column("blocked_at", "int"),
        Column("game"), Column("platform", "key"), Column("indexer", "key"), Column("size", "int"),
        Column("download_client", "key"), Column("download_id"), Column("manual", "bool")),
    "integration_requests": _rows_table(
        "requests", Column("status", "key"), Column("game"), Column("name"),
        Column("platform", "key"), Column("error"), Column("created_at", "time"),
        Column("updated_at", "time")),
    "batches": _rows_table("batches", Column("name"), Column("platform", "key")),
    "collection_sources": _rows_table(
        "collection_sources", Column("status", "key"), Column("client_id", "key"),
        Column("torrent_hash", "key")),
    "retained_collection_owners": _rows_table(
        "collection_owners", Column("client", "key"), Column("download_id"), key_is_field=False),
}
#: Settings that are rows by name.
MAPS: dict[str, Table] = {
    "game_meta": _rows_table(
        "games", Column("game"), Column("platform", "key"), Column("status", "key"),
        Column("rating", "int"), Column("notes"), key_is_field=False),
    "cover_lookups": _rows_table(
        "cover_lookups", Column("checked", "real"), Column("term"), Column("revision", "int"),
        key_is_field=False),
}
#: In a by-name row: the name, when it cannot be the key as it is. And the row
#: itself, when it has a field called that.
_NAME, _ROW = "~name", "~row"

STATE_TABLES = (SETTINGS, *LISTS.values(), *MAPS.values(), HISTORY, QUEUE, WANTED, SWITCH_JOBS,
                INDEXER_STATUS)


def _create(*tables: Table) -> Callable:
    """A schema step that creates tables."""
    def step(tx) -> None:
        for table in tables:
            table.create(tx)
    return step


#: Every schema step by number. Steps are only ever added: a database that has
#: run one never runs it again, so changing it here would change nothing there.
#: MariaDB cannot undo DDL, so a step must be safe to run again after a crash.
SCHEMA: dict[int, Callable] = {
    1: _create(*STATE_TABLES),
    # What was in files beside the state.
    2: _create(*FILE_TABLES, *backlog_tables.TABLES, *soundtrack_records.TABLES,
               *account_roles.TABLES),
}


class StateTables:
    """Reads and writes the tables behind one `Store`."""

    def __init__(self, database: StateDatabase):
        self.database = database
        self._group = MirrorGroup(MARKER, (t for t in STATE_TABLES if t is not HISTORY))
        self._next_event = 1
        #: Files whose content is in tables too (moved_files.py), each with a `leave`.
        self.files: list[Any] = []

    # -- which copy is the current one ---------------------------------------

    def in_use(self) -> bool:
        """Whether the state is in the tables, and no newer document says otherwise.

        Stops start-up for a schema this version does not know: a newer ROMarr
        may keep things there that this one would drop.
        """
        marker, document = self._ask(lambda tx: (tx.document(MARKER), tx.document(ROW_ID)))
        if marker is None:
            return False
        state = json.loads(marker[0])
        if set(state["schema"]) - set(SCHEMA):
            raise DatabaseUnavailable(
                f"{describe(self.database.url)} was last used by a newer ROMarr. Start that version "
                'again, or see "Going back to an older version" in docs/DATABASE.md.')
        if document and _digest(document[0]) != state["document"] and document[1] > marker[1]:
            log.warning("An older ROMarr has used this database since; copying its state in again.")
            return False
        return True

    def _ask(self, work):
        """Read, turning a driver's error into one that stops start-up."""
        try:
            return self.database.query(work)
        except StateUnreadable:
            raise
        except Exception as err:  # noqa: BLE001 - drivers share no base class
            raise StateUnreadable(
                f"the state database could not be read ({type(err).__name__}); starting from "
                "defaults would overwrite it. Fix the database connection and start ROMarr "
                "again.") from None

    def steps(self) -> set[int]:
        """The numbers of the schema steps this database has had."""
        return set(self._ask(self._group.stored).get("schema", ()))

    def upgrade(self) -> None:
        """Run the schema steps this database has not had. Needs the claim."""
        def run(tx, number):
            SCHEMA[number](tx)
            if marker := self._group.stored(tx):
                marker["schema"] = sorted({*marker["schema"], number})
                marker["revision"] += 1
                tx.put_document(MARKER, json.dumps(marker))

        for number in sorted(set(SCHEMA) - self.steps()):
            try:
                self.database.run(lambda tx, number=number: run(tx, number))
            except Exception as err:  # noqa: BLE001 - drivers share no base class
                raise StateUnreadable(
                    f"the state database's tables could not be created ({type(err).__name__}). "
                    "Check that its user may create tables and start ROMarr again.") from None

    # -- reading -------------------------------------------------------------

    def load(self, newest: int) -> dict:
        """The state as the JSON document has it, with its `newest` events.

        `event_ids` holds those events' ids, in the same order.
        """
        return self._loaded(*self._ask(lambda tx: self._read(tx, newest)))

    def _read(self, tx, newest: int) -> tuple[tuple, list]:
        """The tables' rows and the newest events. Remembers nothing: a later read may fail."""
        # The marker first: a save after this then makes `unchanged` false.
        return self._group.read(tx), [HISTORY.decode(row) for row in reversed(
            HISTORY.select(tx, 'ORDER BY "id" DESC LIMIT ?', (newest,)))]

    def _loaded(self, read: tuple, events: list) -> dict:
        """Take over what `_read` returned, as the JSON document has it."""
        found = self._group.loaded(*read)
        settings = {name: row["value"] for name, row in _by_name(found[SETTINGS.name]).items()}
        settings |= {name: [fields for _, fields in found[table.name]]
                     for name, table in LISTS.items() if found[table.name]}
        settings |= {name: _by_name(found[table.name])
                     for name, table in MAPS.items() if found[table.name]}
        self._next_event = (events[-1][0] if events else 0) + 1
        return {
            "settings": settings,
            "events": [fields for _, fields in events],
            "event_ids": [key for key, _ in events],
            "queue": [fields for _, fields in found[QUEUE.name]],
            "wanted": [fields for _, fields in found[WANTED.name]],
            "switch_compression": [fields for _, fields in found[SWITCH_JOBS.name]],
            "indexer_backoff": _by_name(found[INDEXER_STATUS.name]),
        }

    def unchanged(self) -> bool:
        """Whether nothing was saved since `load`. Only final once the claim is held."""
        return (self._ask(self._group.stored).get("revision")
                == self._group.marker.get("revision"))

    def older_history(self, limit: int, *, kind: str = "", platform: str = "", title: str = "",
                      patch_base: str = "", before: int) -> list[dict]:
        """Events from before the one with id `before`, newest first."""
        asked = {"kind": kind, "platform": platform,
                 "game_key": key_for(title_key(title)) if title else "",
                 "patch_base": key_for(patch_base) if patch_base else ""}
        asked = {column: value for column, value in asked.items() if value}
        where = " AND ".join([*(f'"{column}" = ?' for column in asked), '"id" < ?'])
        rows = self.database.query(lambda tx: HISTORY.select(
            tx, f'WHERE {where} ORDER BY "id" DESC LIMIT ?', (*asked.values(), before, limit)))
        return [HISTORY.decode(row)[1] for row in rows]

    def older_counts(self, before: int) -> list[tuple[str, str, str, int]]:
        """How many events there are before `before`, by kind, platform and indexer."""
        rows = self.database.query(lambda tx: tx.rows(
            f'SELECT "kind", "platform", "indexer", COUNT(*) FROM "{HISTORY.name}" '
            'WHERE "id" < ? GROUP BY "kind", "platform", "indexer"', (before,)))
        return [(kind or "", platform or "", indexer or "", int(count))
                for kind, platform, indexer, count in rows]

    # -- writing -------------------------------------------------------------

    def save(self, store: Store, *, document: str | None = None) -> bool:
        """Write what changed in `store` since the last save, in one transaction.

        With `document`, also leave that for an older ROMarr. False when there
        was nothing to write, so the database was not asked for anything.
        """
        try:
            return self._save(store, document)
        except WrittenSince:
            log.info("The state tables were written since the last save; comparing all of them.")
            held = self._loaded(*self.database.query(lambda tx: self._read(tx, store.MAX_EVENTS)))
            _recognise(store.events, _rows(held["events"], Event), held["event_ids"])
            store.events[:] = _joined(store.events, with_ids(held))[-store.MAX_EVENTS:]
            return self._save(store, document)

    def _save(self, store: Store, document: str | None) -> bool:
        changes = self._changes(store)
        fresh, events = self._new_events(store.events)
        if (self._group.certain and document is None and not events
                and not any(change.put or change.remove for change in changes.values())):
            return False
        more = {} if document is None else {"document": _digest(document)}

        def write(tx):
            marker = self._group.write(tx, changes, **more)
            HISTORY.put(tx, events)
            if document is not None:
                tx.put_document(ROW_ID, document)
            return marker

        self._group.saved(changes, self.database.run(write))
        for event in fresh:
            event.row_saved = True
        return True

    def was_away(self) -> None:
        """Another ROMarr had the database for a while: check it all at the next save."""
        self._group.certain = False

    def _new_events(self, events: list[Event]) -> tuple[list[Event], list[tuple]]:
        """The events not saved yet, each given an id, and their rows."""
        fresh = [event for event in events if not event.row_saved]
        for event in fresh:
            if not event.row_id:
                event.row_id = self._next_event
                self._next_event += 1
        return fresh, [_event_row(event, self.database.url.kind) for event in fresh]

    def _changes(self, store: Store) -> dict[str, Changes]:
        """What each table needs. Raises, before any write, on what JSON cannot hold."""
        settings = dict(store.settings)
        rows: dict[str, Iterable] = {}
        # Empty or malformed ones stay with the plain settings.
        for name, table in LISTS.items():
            value = settings.get(name)
            if isinstance(value, list) and value and all(isinstance(row, dict) for row in value):
                rows[table.name] = _list_rows(table, settings.pop(name))
        for name, table in MAPS.items():
            value = settings.get(name)
            if (isinstance(value, dict) and value
                    and all(isinstance(row, dict) for row in value.values())):
                rows[table.name] = _named_rows(settings.pop(name))
        rows[SETTINGS.name] = _named_rows({name: {"value": settings[name]} for name in settings})
        rows[QUEUE.name] = ((key_for(row.id), vars(row), None) for row in store.queue)
        rows[WANTED.name] = ((key_for(f"{row.platform}:{row.game}".lower()), vars(row), None)
                             for row in store.wanted)
        rows[SWITCH_JOBS.name] = ((key_for(job.source), vars(job), None)
                                  for job in store.pending_switch_compression())
        rows[INDEXER_STATUS.name] = _named_rows(store.indexer_backoff)
        return self._group.changes(rows, self.database.url.kind)

    # -- moving in and out ---------------------------------------------------

    def copy_in(self, store: Store) -> None:
        """Make the tables hold what `store` has just read from the document.

        One transaction, which reads everything back and compares. If the
        tables were in use before (an older ROMarr has run since), what they
        held is written to a file first, and the history they have that the
        document lacks stays.
        """
        def copy(tx):
            newest = max(store.MAX_EVENTS, len(store.events))
            if tx.document(MARKER):
                before = self._loaded(*self._read(tx, newest))
                _keep_replaced(store.path, before)
                _recognise(store.events, _rows(before["events"], Event), before["event_ids"])
            self._group.start_over(tx)
            fresh, events = self._new_events(store.events)
            document = tx.document(ROW_ID)
            self._group.write(tx, self._changes(store), schema=sorted(SCHEMA),
                              document=_digest(document[0]) if document else "")
            HISTORY.put(tx, events)
            after = self._loaded(*self._read(tx, newest))
            if wrong := _differences(store, after, len(fresh)):
                raise StateUnreadable(
                    f"The state database did not give back what was copied into it ({wrong}). "
                    "Nothing was changed. Please report this.")
            return after

        self.upgrade()
        try:
            after = self.database.run(copy)
        except StateUnreadable:
            raise
        except Exception as err:  # noqa: BLE001 - drivers share no base class
            raise StateUnreadable(
                f"the state could not be copied into the database's tables ({type(err).__name__}). "
                "Nothing was changed; fix the database and start ROMarr again.") from None
        store.events = with_ids(after)
        log.info("Copied the state into the tables of %s, and checked it. What it was read from "
                 "is kept.", describe(self.database.url))

    def last_save(self, store: Store) -> None:
        """Save, and bring the document an older ROMarr would read up to date."""
        document = json.dumps(store.document(), separators=(",", ":"))
        limit = self.database.largest_value()
        # What the driver puts a backslash before counts too.
        size = len(document) + sum(map(document.count, "\"'\\")) + 1024
        if limit and size > limit:
            log.error("The state is %d MB, more than %s accepts in one value (max_allowed_packet, "
                      "%d MB). It is saved, but an older ROMarr could not go on from it; raise the "
                      "limit first if you mean to go back.", size >> 20,
                      describe(self.database.url), limit >> 20)
            document = NO_DOCUMENT
        self.save(store, document=document)


def write_files(folder: str | Path, env: dict[str, str] | None = None) -> list[str]:
    """`python -m romarr export FOLDER`: the database's state as the files ROMarr uses without one.

    Only reads, so it can run beside the ROMarr that owns the database. An
    existing file is never replaced.
    """
    database = from_env(env)
    if database is None:
        raise StateUnreadable(f"{ENV_VAR} is not set, so the state is in romarr.json already.")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        written = [_write_file(folder / name, content) for write in EXPORTS
                   for name, content in write(database)]
    finally:
        database.close()
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        # `docker exec` runs as root, and ROMarr as whoever owns its folder.
        owner = folder.absolute().parent.stat()
        inside = {path for name in written for path in (Path(name), *Path(name).parents)
                  if path.is_relative_to(folder)}
        for path in {folder, *inside}:
            os.chown(path, owner.st_uid, owner.st_gid)
    return written


def _state_file(database: StateDatabase) -> Iterable[tuple[str, str]]:
    """The state document, from whichever copy is the current one."""
    tables = StateTables(database)
    if tables.in_use():
        state = tables.load(Store.MAX_EVENTS)
        del state["event_ids"]
        yield "romarr.json", json.dumps(state, indent=1)
    elif (text := database.read()) is not None:
        yield "romarr.json", text


def _sqlite_files(database: StateDatabase) -> Iterable[tuple[str, bytes]]:
    """The backlog, the soundtrack records of each library, and the account requests and keys."""
    if 2 not in StateTables(database).steps():
        return
    if (backlog := backlog_tables.backlog_in(database)) is not None:
        yield backlog_tables.FILE_NAME, backlog
    yield from soundtrack_records.files_in(database)
    if (inbox := account_roles.inbox_in(database)) is not None:
        yield "romarr.json" + account_roles.FILE_SUFFIX, inbox


#: What `write_files` calls, each giving file names and their text or bytes.
EXPORTS: list[Callable[[StateDatabase], Iterable[tuple[str, str | bytes]]]] = [
    _state_file, exported, _sqlite_files]


def _write_file(path: Path, content: str | bytes) -> str:
    """Write a new file only its owner can read: the state holds passwords and keys."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as out:
        out.write(content.encode("utf-8") if isinstance(content, str) else content)
    return str(path)


def _keep_replaced(state_file: Path, state: dict) -> None:
    """Write what the tables held to a file beside `romarr.json`, before it is replaced."""
    name = f"{state_file.name}.database-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}"
    _write_file(state_file.with_name(name),
                json.dumps({key: value for key, value in state.items() if key != "event_ids"}))
    log.warning("What the database's tables held before is in %s.", name)


def with_ids(state: dict) -> list[Event]:
    """The events `StateTables.load` returned, marked as saved."""
    events = _rows(state["events"], Event)
    for event, row_id in zip(events, state["event_ids"], strict=True):
        event.row_id, event.row_saved = row_id, True
    return events


def _recognise(events: list[Event], held: list[Event], ids: list[int]) -> None:
    """Give events that are in the table already their ids, so only new ones are added.

    From the newest back, passing over events only one side has: the table
    those since the last orderly stop, the document those an older ROMarr added.
    """
    places: dict[str, list[int]] = {}
    for at, event in enumerate(held):
        places.setdefault(repr(event), []).append(at)
    end = len(held)
    for event in reversed(events):
        found = places.get(repr(event), [])
        while found and found[-1] >= end:
            found.pop()
        if found:
            end = found.pop()
            event.row_id, event.row_saved = ids[end], True
        elif not event.row_saved:
            event.row_id = 0


def _joined(events: list[Event], held: list[Event]) -> list[Event]:
    """`events`, once recognised, with those that only the table has in their places.

    History reads the table for what is older than memory, so memory may not
    lack one in between.
    """
    known = {event.row_id for event in events}
    saved = [*(event for event in events if event.row_id),
             *(event for event in held if event.row_id not in known)]
    return [*sorted(saved, key=lambda event: event.row_id),
            *(event for event in events if not event.row_id)]


def _differences(store: Store, after: dict, fresh: int) -> str:
    """What of `store` the tables did not give back, or ""."""
    events = _rows(after["events"], Event)
    checks = {
        "settings": _same(after["settings"], store.settings),
        "queue": _plain(_rows(after["queue"], QueueItem)) == _plain(store.queue),
        "wanted": _plain(_rows(after["wanted"], WantedItem)) == _plain(store.wanted),
        "conversions": (_plain(_rows(after["switch_compression"], SwitchCompressionJob))
                        == _plain(store.pending_switch_compression())),
        "indexer status": after["indexer_backoff"] == store.indexer_backoff,
        "history": events[len(events) - fresh:] == store.events[len(store.events) - fresh:],
    }
    return ", ".join(name for name, same in checks.items() if not same)


def _same(one: Any, other: Any) -> bool:
    """Equal, or the same JSON: `NaN`, which a hand-edited file can hold, equals nothing."""
    return one == other or json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


def _plain(rows: Iterable) -> list[dict]:
    """Every field, including those a dataclass leaves out of `==`."""
    return [vars(row) for row in rows]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _event_row(event: Event, kind: str) -> tuple:
    """One event as a row of the history table."""
    fields = {f.name: getattr(event, f.name) for f in dataclass_fields(event)}
    base = event.patch.get("base_id") if isinstance(event.patch, dict) else None
    return HISTORY.encode(event.row_id, fields, kind,
                          game_key=key_for(title_key(event.game)),
                          patch_base=key_for(str(base)) if base else None)


def _list_rows(table: Table, rows: list[dict]) -> Iterable:
    """A settings list as rows, by id."""
    key = table.key.name if table.key_is_field else "download_id"
    for row in rows:
        name = row.get(key)
        yield key_for(name) if isinstance(name, str) else "none", row, None


def _named_rows(rows: dict[str, dict]) -> Iterable:
    """Rows that are looked up by name, with the name as the key."""
    for name, row in rows.items():
        key = key_for(name)
        if _NAME in row or _ROW in row:
            row = {_NAME: name, _ROW: row}
        elif key != name:
            row = {**row, _NAME: name}
        yield key, row, None


def _by_name(rows: list[tuple[str, dict]]) -> dict[str, dict]:
    """What `_named_rows` was given."""
    return {fields.get(_NAME, key): fields.get(_ROW) or {
        field: value for field, value in fields.items() if field != _NAME} for key, fields in rows}
