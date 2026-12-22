"""The tables of `backlog.db`: the backlog, and the play journal with its screenshots.

`BacklogStore` and `PlayJournal` share this SQLite file. With
`ROMARR_DATABASE_URL` set its rows are in that database (moved_sqlite.py). The
screenshots themselves are image files in `screenshots/` either way.
"""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from .moved_sqlite import FileTable, Rows, SqliteTables, sqlite_bytes
from .state_db import StateDatabase
from .tables import Column, Table, key_for

FILE_NAME = "backlog.db"
_DDL = (
    """
    CREATE TABLE IF NOT EXISTS backlog (
        game_key TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        platform TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'unplayed',
        rating INTEGER NOT NULL DEFAULT 0,
        notes TEXT NOT NULL DEFAULT '',
        updated_at REAL NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_backlog_status ON backlog(status)",
    "CREATE INDEX IF NOT EXISTS idx_backlog_platform ON backlog(platform)",
    """
    CREATE TABLE IF NOT EXISTS play_journal (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_key TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        platform TEXT NOT NULL DEFAULT '',
        played_on TEXT NOT NULL,
        minutes INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS play_screenshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_key TEXT NOT NULL,
        file TEXT NOT NULL,
        content_type TEXT NOT NULL,
        size INTEGER NOT NULL,
        caption TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_journal_game ON play_journal(game_key)",
    "CREATE INDEX IF NOT EXISTS idx_shots_game ON play_screenshots(game_key)",
)
#: Journal columns that came later.
_ADDED = (("seconds", "INTEGER NOT NULL DEFAULT 0"), ("source", "TEXT NOT NULL DEFAULT 'manual'"))

_ID = Column("id", "int", required=True)
#: The game key as every database compares it: MariaDB ignores spaces at the end.
_GAME = Column("game", "key", computed=True)


def _game_of(row: dict) -> dict:
    return {"game": key_for(str(row["game_key"]))}


def _search_of(row: dict) -> dict:
    title = row["title"]
    return {"title_lower": title.lower().replace("\0", "") if isinstance(title, str) else None}


BACKLOG = FileTable("backlog", ("game_key",), Table(
    "romarr_backlog", Column("title"), Column("platform", "key"), Column("status", "key"),
    Column("rating", "int"), Column("notes"), Column("updated_at", "real"),
    # What the search box looks in: no two databases have the same LOWER().
    Column("title_lower", computed=True),
    key=Column("game_key", "key", required=True), key_is_field=False), _search_of)
JOURNAL = FileTable("play_journal", ("id",), Table(
    "romarr_play_journal", _GAME, Column("game_key", "key"), Column("title"), Column("platform", "key"),
    Column("played_on", "key"), Column("minutes", "int"), Column("seconds", "int"),
    Column("source", "key"), Column("note"), Column("created_at", "real"),
    key=_ID, key_is_field=False,
    indexes=(("game", "played_on", "id"),)), _game_of)      # one game's sessions, newest first
SCREENSHOTS = FileTable("play_screenshots", ("id",), Table(
    "romarr_play_screenshots", _GAME, Column("game_key", "key"), Column("file"),
    Column("content_type", "key"), Column("size", "int"), Column("caption"), Column("created_at", "real"),
    key=_ID, key_is_field=False,
    indexes=(("game",),)), _game_of)                        # one game's, at most 200
#: The highest id each table ever gave out. A browser keeps a screenshot by its
#: id, so the id of a deleted one must not come back.
GIVEN_IDS = FileTable("sqlite_sequence", ("name",), Table(
    "romarr_play_ids", Column("seq", "int"), key=Column("name", "key", required=True), key_is_field=False))

# The ids first: SQLite then goes on from them when the rows are written.
FILE_TABLES = (GIVEN_IDS, BACKLOG, JOURNAL, SCREENSHOTS)
#: What the schema step creates (state_tables.py).
TABLES = tuple(of.table for of in FILE_TABLES)


def _prepare(con: sqlite3.Connection) -> None:
    """Give a SQLite file this version's layout, whatever version made it."""
    con.execute("BEGIN IMMEDIATE")
    for statement in _DDL:
        con.execute(statement)
    there = {row[1] for row in con.execute("PRAGMA table_info(play_journal)")}
    for column, declaration in _ADDED:
        if column not in there:
            con.execute(f"ALTER TABLE play_journal ADD COLUMN {column} {declaration}")
    con.commit()


def backlog_file(path: str | Path, database: StateDatabase | None = None) -> SqliteTables:
    """The rows of `backlog.db` at `path`, or in `database` when there is one."""
    path = Path(path)
    if database is not None:
        # The stop writes a new file; behind a link, that is the one linked to.
        path = path.resolve()

    def connect() -> sqlite3.Connection:
        return sqlite3.connect(path, timeout=10)

    if database is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(connect()) as con:
            _prepare(con)
    return SqliteTables(path, FILE_TABLES, connect=connect, prepare=_prepare, database=database,
                        scope=FILE_NAME)


def backlog_in(database: StateDatabase) -> bytes | None:
    """`backlog.db` from the database's tables, or None when they are empty."""
    return database.query(lambda tx: sqlite_bytes(tx, FILE_TABLES, _prepare))


def game_column(tables: SqliteTables) -> str:
    """The column a game's sessions and screenshots are found by, for SQL."""
    return '"game_key"' if tables.database is None else '"game"'


def played_keys(rows: Rows, game: str) -> set[str]:
    """The keys of the games with any recorded play time; `game` is their `game_column`."""
    keys = {str(key) for key, in rows.select(
        JOURNAL, f"DISTINCT {game}", '"minutes" > 0 OR "seconds" > 0')}
    # A digest stands for a key that no column can hold; its rows have it.
    for digest in [key for key in keys if key.startswith("sha256:")]:
        [row] = rows.find(JOURNAL, f"{game} = ?", (digest,), "LIMIT 1", columns=("game_key",))
        keys = keys - {digest} | {str(row["game_key"])}
    return keys
