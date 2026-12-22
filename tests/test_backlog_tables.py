"""The backlog and the play journal in the database: the same answers, ids and rows as `backlog.db`.

That a private SQLite file moves safely, whatever goes wrong, is tested in test_moved_sqlite.py.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import itertools
import random
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from romarr import moved_sqlite, state_tables
from romarr.backlog import VALID_STATUSES, BacklogStore
from romarr.backlog_tables import BACKLOG, JOURNAL, SCREENSHOTS, TABLES, backlog_file
from romarr.play_journal import PlayJournal
from romarr.state_db import StateDatabase, Transaction
from romarr.store import Store
from tests._databases import connect, database_url, has_mode  # noqa: F401 - a fixture

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def without_database(folder: Path) -> SimpleNamespace:
    """The two stores of a ROMarr that has no database, as every version before the tables is."""
    return SimpleNamespace(
        backlog=BacklogStore(folder / "backlog.db"),
        journal=PlayJournal(folder / "backlog.db", folder / "screenshots"))


@pytest.fixture
def start(database_url, tmp_path):  # noqa: F811
    """Start on the database, as a new process would."""
    opened = []

    def _start(folder=tmp_path) -> SimpleNamespace:
        store = Store(folder / "romarr.json", connect(database_url))
        opened.append(store)
        StateDatabase.start_finished()
        tables = backlog_file(folder / "backlog.db", store.database)
        store.tables.files.append(tables)
        with contextlib.suppress(Exception):
            tables.open()
        return SimpleNamespace(
            store=store, tables=tables, database=store.database,
            backlog=BacklogStore(folder / "backlog.db", tables),
            journal=PlayJournal(folder / "backlog.db", folder / "screenshots", tables))
    yield _start
    for store in opened:
        store.database.close()


def content(path: Path) -> dict:
    """Every value of a `backlog.db`, with its SQLite type, and the ids it has given out."""
    con = sqlite3.connect(path)
    con.text_factory = bytes
    try:
        found = {}
        for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            table = name.decode()
            columns = [row[1].decode() for row in con.execute(f'PRAGMA table_info("{table}")')]
            quoted = [moved_sqlite._quoted(c) for c in columns]
            picked = ", ".join(f"typeof({c}), {c}" for c in quoted)
            found[table] = columns, sorted(con.execute(f'SELECT {picked} FROM "{table}"'), key=repr)
        return found
    finally:
        con.close()


def fill(made) -> None:
    """A few rows of each kind."""
    made.backlog.upsert(title="Super Metroid", platform="snes", status="playing", rating=9, notes="Kraid")
    made.backlog.upsert(title="Mega Man X", platform="snes", status="owned")
    made.journal.add_entry(title="Super Metroid", platform="snes", played_on="2026-12-01", minutes=90)
    made.journal.add_entry(title="Super Metroid", platform="snes", played_on="2026-11-30", note="started")
    made.journal.add_screenshot(data=PNG, title="Super Metroid", platform="snes", caption="Kraid")


# -- the same answers --------------------------------------------------------


def test_the_same_calls_get_the_same_answers_as_with_the_file(start, tmp_path, monkeypatch):
    (tmp_path / "file").mkdir()
    (tmp_path / "base").mkdir()
    both = [without_database(tmp_path / "file"), start(tmp_path / "base")]
    clock = itertools.count(1_800_000_000)
    now = [0.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    rng = random.Random(4)
    titles = ["Super Metroid", "super metroid", "Mega Man X", "Pokémon Test Quest", "100% Quest", "A_B",
              "back\\slash", "pipe|line", "it's \"quoted\"", "nul\0inside", "Space  Hunter ", "ß",
              "x" * 239 + " y", "日本語", "🎮 Quest", "sha256:abc", "?", "%s"]
    platforms = ["snes", "SNES", "n64", "", "pc"]
    game = lambda: {"title": rng.choice(titles), "platform": rng.choice(platforms)}

    def step():
        what = rng.randrange(8)
        if what < 3:
            fields = {**game(), "status": rng.choice(VALID_STATUSES)}
            fields |= {"rating": rng.randrange(11)} if rng.random() < .5 else {}
            fields |= {"notes": rng.choice(titles)} if rng.random() < .5 else {}
            fields |= {"game_key": rng.choice(["7", "7 ", "A", "a", "é", "e", "k\0"])} if rng.random() < .3 else {}
            return lambda made: made.backlog.upsert(**fields).to_dict()
        if what < 5:
            fields = {**game(), "played_on": f"2026-1{rng.randrange(3)}-0{rng.randrange(1, 5)}",
                      "minutes": rng.randrange(3), "note": rng.choice(["", *titles])}
            return lambda made: made.journal.add_entry(**fields)
        if what == 5:
            fields = {**game(), "seconds": rng.randrange(1, 200), "source": rng.choice(["native", "browser"])}
            return lambda made: made.journal.add_automatic(played_on="2026-12-01", **fields)
        if what == 6:
            fields = {**game(), "data": PNG + bytes([rng.randrange(3)]), "caption": rng.choice(titles)}
            return lambda made: made.journal.add_screenshot(**fields)
        number, screenshot = rng.randrange(1, 60), rng.random() < .5
        return lambda made: (made.journal.delete_screenshot if screenshot
                             else made.journal.delete_entry)(number)

    def answer(made, call):
        try:
            return call(made)
        except ValueError as err:
            return type(err), str(err)

    def same(call):
        one, other = (answer(made, call) for made in both)
        assert one == other
        return one

    for _ in range(250):
        now[0] = next(clock) + 0.123456
        same(step())
    for title, platform in itertools.product(titles, platforms):
        key = PlayJournal.key(title=title, platform=platform)
        same(lambda made: made.journal.entries(key))    # noqa: B023 - called at once
        same(lambda made: made.journal.entries(key, 2))     # noqa: B023
        same(lambda made: made.journal.summary(key))    # noqa: B023
        same(lambda made: made.journal.screenshots(key))    # noqa: B023
    same(lambda made: made.journal.summary())
    same(lambda made: made.journal.totals())
    assert len(same(lambda made: made.journal.played_keys())) > 10
    assert len(same(lambda made: made.backlog.status_map())) > 10
    for number in range(1, 60):
        same(lambda made: made.journal.screenshot_file(number))     # noqa: B023
    asked = [{}, {"limit": 3}, {"never_played": True}, *({"status": s} for s in VALID_STATUSES),
             *({"platform": p} for p in ("SNES", "n64", "none", "nu\0l")),
             *({"q": q} for q in ("METROID", "%", "_", "\\", "|", "'", '"', "pokémon", "pokemon", "é", "nul", "?")),
             {"status": "owned", "platform": "snes", "q": "m", "never_played": True}]
    sizes = [len(same(lambda made: made.backlog.list_entries(**filters))["items"])     # noqa: B023
             for filters in asked]
    assert len(set(sizes)) > 5, "the filters must leave something to compare"


def test_text_with_half_a_character_is_refused_as_it_is_without_a_database(start, tmp_path):
    (tmp_path / "file").mkdir()
    for made in (without_database(tmp_path / "file"), start()):
        for bad in ("\ud800", "\udc80"):
            for call in (lambda: made.backlog.upsert(title=bad),                        # noqa: B023
                         lambda: made.journal.add_entry(title="Super Metroid", note=bad),       # noqa: B023
                         lambda: made.journal.add_screenshot(data=PNG, title="x", caption=bad)):    # noqa: B023
                with pytest.raises(UnicodeEncodeError):
                    call()


def test_search_finds_what_sqlite_alone_does_not(start):
    """Its lower() knows only A to Z, and its LIKE stops at a NUL."""
    made = start()
    made.backlog.upsert(title="Édition Test Quest", platform="pc")
    made.backlog.upsert(title="nul\0inside", platform="pc")
    for asked in ("édition", "inside"):
        assert len(made.backlog.list_entries(q=asked)["items"]) == 1


# -- moving in and out -------------------------------------------------------


def odd_file(path: Path) -> None:
    """A `backlog.db` with what SQLite lets somebody put there by hand."""
    without_database(path.parent)
    con = sqlite3.connect(path)
    con.execute('ALTER TABLE play_journal ADD COLUMN "my ""own"" mark"')
    entry = 'INSERT INTO play_journal VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)'
    day = "2026-12-01"
    con.executemany(entry, [
        (-5, "k", "t", "p", day, 1, "n", 1.5, 0, "manual", None),
        (3, " k ", "nul\0", "P" * 400, "not a date", "many", "\0", float("inf"), 1.5, "other", b"\x00\xff"),
        (7, "k" * 5000, b"\xff\x00", b"", b"", b"5", "n" * 3_000_000, "never", 2**62, "", "é"),
        (9, "", "", "", "", -1, "", -0.0, 0, "manual", 5),
        (12, b"k", "T", "p", day, 2.5, "🎮", 0.1 + 0.2, 60, "browser", 1e300)])
    con.execute(entry.replace("(?, ?, ?", "(?, CAST(? AS TEXT), CAST(? AS TEXT)"),
                (2**62, b"\xed\xa0\x80key", b"cut \xc3", "p", day, 1, "n", 1, 0, "manual", None))
    con.execute("UPDATE sqlite_sequence SET seq = seq + 0")
    con.executemany("INSERT INTO backlog VALUES (?, ?, ?, ?, ?, ?, ?)", [
        (None, "no key", "p", "unplayed", 0, "", 0), (None, "nor this", "p", "Owned ", 11, "", 0),
        (b"k", "bytes", "p", "owned", 1.5, "", "yesterday"), ("b'k'", "text", "p", "owned", "x", "", 1),
        ("k", "one", "p", "owned", 1, "", 1), ("K", "other", "p", "owned", 1, "", 1),
        ("k ", "space", "p", "owned", 1, "", 1), ("é", "accent", "p", "owned", 1, "", 1),
        ("e", "none", "p", "owned", 1, "", 1), ("sha256:" + "0" * 64, "digest", "p", "s" * 999, 1, "", 1)])
    con.executemany("INSERT INTO play_screenshots VALUES (?, ?, ?, ?, ?, ?, ?)", [
        (4, "k", "a/b.png", "image/png", 40, "c", 1.25), (6, "k", b"a", "x" * 300, "big", "c" * 9999, 2)])
    con.commit()
    con.close()


def test_any_file_moves_in_and_out_unchanged(start, tmp_path):
    path = tmp_path / "backlog.db"
    odd_file(path)
    path.chmod(0o640)
    before, raw = content(path), path.read_bytes()
    made = start()
    made.journal.summary("k")
    assert path.read_bytes() == raw, "the file is left as it was"
    assert made.tables.query(lambda rows: [rows.count(of) for of in (BACKLOG, JOURNAL, SCREENSHOTS)]) == [10, 6, 2]
    path.unlink()
    path.touch(0o640)
    made.store.close()
    assert content(path) == before
    assert has_mode(path, 0o640)
    without_database(tmp_path)
    assert content(path) == before, "and the version without the database changes nothing in it"


def test_rows_that_hold_odd_values_can_still_be_used(start, tmp_path):
    odd_file(tmp_path / "backlog.db")
    made = start()
    assert made.journal.entries("k")[0]["id"] == -5
    assert [row["id"] for row in made.journal.entries("k" * 5000)] == [7]
    assert made.journal.summary()["sessions"] == 6
    assert {"k", "k" * 5000, "b'k'"} < made.journal.played_keys()
    assert made.journal.delete_entry(3)
    assert made.backlog.upsert(game_key="K", status="completed").title == "other"
    assert made.backlog.upsert(game_key="k", status="shelved").title == "one"
    assert made.backlog.list_entries(status="shelved")["items"][0]["title"] == "one"


def test_a_file_from_before_the_later_columns_moves_in(start, tmp_path):
    with sqlite3.connect(tmp_path / "backlog.db") as con:
        con.executescript("""
            CREATE TABLE play_journal (id INTEGER PRIMARY KEY, game_key TEXT NOT NULL, title TEXT NOT NULL,
              platform TEXT NOT NULL, played_on TEXT NOT NULL, minutes INTEGER NOT NULL,
              note TEXT NOT NULL, created_at REAL NOT NULL);
            INSERT INTO play_journal VALUES (19,'snes:old','Old','snes','2024-01-03',18,'memo',1);
        """)
    con.close()
    made = start()
    assert made.journal.entries("snes:old") == [
        {"id": 19, "game_key": "snes:old", "played_on": "2024-01-03", "minutes": 18, "note": "memo"}]
    assert made.journal.summary()["seconds"] == 18 * 60
    assert made.journal.add_entry(title="Old", platform="snes", minutes=1)["id"] == 20
    made.store.close()
    assert without_database(tmp_path).journal.summary()["seconds"] == 19 * 60


def test_ids_stay_and_are_never_given_out_twice(start, tmp_path):
    """A browser keeps a screenshot by its id, also after it was deleted."""
    old = without_database(tmp_path)
    for made in (old, None, None, old, None):
        made = made or start()
        shots = [made.journal.add_screenshot(data=PNG, title="Super Metroid")["id"] for _ in range(2)]
        entry = made.journal.add_entry(title="Super Metroid", minutes=1)["id"]
        assert made.journal.delete_screenshot(shots[1]) and made.journal.delete_entry(entry)
        if made is not old:
            made.store.close()
    key = PlayJournal.key(title="Super Metroid")
    assert [shot["id"] for shot in old.journal.screenshots(key)] == [9, 7, 5, 3, 1]
    assert old.journal.add_entry(title="Super Metroid", minutes=1)["id"] == 6


def test_an_older_version_carries_on_and_its_changes_come_back(start, tmp_path):
    first = start()
    fill(first)
    first.store.close()
    old = without_database(tmp_path)
    assert old.backlog.list_entries() == first.backlog.list_entries()
    old.journal.add_entry(title="Mega Man X", platform="snes", minutes=5)
    old.backlog.upsert(title="Mega Man X", platform="snes", status="completed")
    path = tmp_path / "backlog.db"
    path.touch()
    again = start()
    assert again.backlog.list_entries() == old.backlog.list_entries()
    assert again.journal.summary() == old.journal.summary()
    [kept] = [p for p in tmp_path.iterdir() if ".database-" in p.name]
    assert len(content(kept)["play_journal"][1]) == 2, "what the database held is kept"


def test_writes_from_many_threads_all_arrive(start):
    made = start()
    failed, ids = [], []

    def work(n):
        try:
            for m in range(8):
                made.backlog.upsert(title=f"Game {n} {m}", status="owned")
                ids.append(made.journal.add_entry(title=f"Game {n}", minutes=1)["id"])
                made.journal.summary()
                made.backlog.list_entries(never_played=True)
        except Exception as err:  # noqa: BLE001 - shown by the assert
            failed.append(err)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failed
    assert sorted(ids) == list(range(1, 49))
    assert len(made.backlog.status_map()) == 48


# -- reading it elsewhere ----------------------------------------------------


def test_export_writes_the_file(start, tmp_path, database_url):  # noqa: F811
    made = start()
    env = {"ROMARR_DATABASE_URL": database_url}
    assert [Path(p).name for p in state_tables.write_files(tmp_path / "early", env)] == ["romarr.json"]
    fill(made)
    out = tmp_path / "out"
    assert [Path(p).name for p in state_tables.write_files(out, env)] == ["romarr.json", "backlog.db"]
    assert has_mode(out / "backlog.db", 0o600)
    exported = without_database(out)
    assert exported.backlog.list_entries() == made.backlog.list_entries()
    assert exported.journal.add_entry(title="Mega Man X", minutes=1)["id"] == 3
    fill(made)      # and it does not take the database over


def test_each_index_is_used(start, monkeypatch):
    """An index nothing uses only slows every write down."""
    made = start()
    database = made.database
    kind = database.url.kind
    day = dt.date(2026, 1, 1)
    fields = {"title": "t", "platform": "snes", "minutes": 1, "note": "", "created_at": 1.0, "seconds": 0,
              "source": "manual", "file": "f", "content_type": "image/png", "size": 1, "caption": ""}
    rows = [{**fields, "id": n, "game_key": f"snes:game {n % 200 if n % 4 else 5}",
             "played_on": str(day + dt.timedelta(n % 300))} for n in range(1, 4001)]
    made.tables.run(lambda tables: [
        tables.load(of, [{name: row[name] for name in of.columns} for row in rows]) for of in (JOURNAL, SCREENSHOTS)])
    if kind != "sqlite":        # so that the server knows how many rows there are
        verb = "ANALYZE" if kind == "postgresql" else "ANALYZE TABLE"
        for what in (JOURNAL, SCREENSHOTS):
            database.run(lambda tx, what=what: tx.cursor.execute(f"{verb} {what.table.name}"))

    plans: list[str] = []
    ask = Transaction.rows

    def explained(tx, sql, values=()):
        if "romarr_play" in sql and sql.startswith("SELECT"):
            explain = "EXPLAIN QUERY PLAN " if kind == "sqlite" else "EXPLAIN "
            plans.append(str(ask(tx, explain + sql, values)))
        return ask(tx, sql, values)

    monkeypatch.setattr(Transaction, "rows", explained)
    made.backlog.upsert(title="Game 5", platform="snes")
    made.backlog.upsert(title="Mega Man X", platform="snes")

    def plan(call) -> str:
        plans.clear()
        call()
        return " ".join(plans)

    sessions, pictures = "ix_romarr_play_journal_game_played_on_id", "ix_romarr_play_screenshots_game"
    listed = plan(lambda: made.journal.entries("snes:game 5"))
    assert sessions in listed
    assert "sort" not in listed.lower() and "temp b-tree" not in listed.lower(), listed
    assert sessions in plan(lambda: made.journal.summary("snes:game 7"))
    assert pictures in plan(lambda: made.journal.screenshots("snes:game 7"))
    assert sum(len(table.indexes) for table in TABLES) == 2, "another index needs its own check here"
