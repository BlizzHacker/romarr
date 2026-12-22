"""Rows go into typed columns and come back exactly as they were."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

import pytest

from romarr.state_db import StateDatabase
from romarr.tables import (
    KEY_LENGTH,
    Column,
    Mirror,
    MirrorGroup,
    Table,
    WrittenSince,
    key_for,
)
from tests._databases import connect, database_url  # noqa: F401 - a fixture


@dataclass
class Thing:
    """A row with one field for each type of column, and one with no column."""

    id: str = ""
    name: str = ""
    kind: str = ""
    count: int = 0
    big: float = 0.0
    on: bool = False
    at: str = ""
    parts: list = field(default_factory=list)
    other: object = None


THINGS = Table(
    "romarr_things", Column("position", "int", computed=True, required=True), Column("name"),
    Column("kind", "key"), Column("count", "int"), Column("big", "real"), Column("on", "bool"),
    Column("at", "time"), Column("parts", "json"), of=Thing, indexes=(("kind", "count"),))


@pytest.fixture
def database(database_url) -> StateDatabase:  # noqa: F811
    """A claimed database with the table in it."""
    db = connect(database_url)
    db.claim()
    db.run(THINGS.create)
    yield db
    db.close()


def rows(things) -> dict:
    """`things` as `MirrorGroup.changes` takes them."""
    return {THINGS.name: ((key_for(thing.id), vars(thing), None) for thing in things)}


def save(db, group, things) -> int:
    """Save `things`; how many rows were written or deleted."""
    changes = group.changes(rows(things), db.url.kind)
    group.saved(changes, db.run(lambda tx: group.write(tx, changes)))
    return sum(len(change.put) + len(change.remove) for change in changes.values())


def stored(db) -> list[dict]:
    """What a new process would read, with a dataclass's defaults filled in."""
    found = db.query(MirrorGroup("things", [THINGS]).load)[THINGS.name]
    return [vars(Thing(**fields)) for _, fields in found]


HOSTILE = {
    "plain": Thing("a", "Super Metroid", "snes", 3, 1.5, True, "2026-12-21T10:00:00+00:00", ["base"]),
    "defaults": Thing("a"),
    "quotes, percent and question marks": Thing("a", """100% "it's" ? %s `x` \\ ;--"""),
    "other scripts and emoji": Thing("a", "ゼルダの伝説 Pokémon 🎮", "ガ"),
    "NUL": Thing("a", "before\0after", "k\0"),
    "half a surrogate pair": Thing("a", "bad \udcff name"),
    "longer than an index allows": Thing("a", "x" * 100_000, "k" * (KEY_LENGTH + 1)),
    "wrong types": Thing("a", 5, None, "7", "NaN", 1, 1700000000, "text", {"deep": [1, None]}),
    "a bool in a number": Thing("a", count=True, big=False),
    "numbers out of range": Thing("a", count=2**70, big=float("inf")),
    "a whole number as a real": Thing("a", big=3),
    "microseconds": Thing("a", at="2026-12-21T10:00:00.123456+00:00"),
    "another zone": Thing("a", at="2026-12-21T10:00:00+05:30"),
    "no zone": Thing("a", at="2026-12-21T10:00:00"),
    "the Z spelling": Thing("a", at="2026-12-21T10:00:00Z"),
    "not a time": Thing("a", at="yesterday"),
    "before 1970": Thing("a", at="0001-01-01T00:00:00+00:00"),
    "an id with spaces around it": Thing(" a "),
    "no id": Thing(""),
    "a long id": Thing("i" * 5000),
    "an id that is a number": Thing("7", other=float("-inf")),
}


@pytest.mark.parametrize("fields", [
    {"id": "a", "~no-key": True}, {"~no-key": True}, {"~no-key": {"id": "b"}, "name": "x"},
    {"id": "a", "extra": {"~no-key": 1}, "name": "x"}, {"name": "no id"},
], ids=repr)
def test_a_field_named_like_a_marker_is_only_a_field(database, fields):
    table = Table("romarr_things", *THINGS.columns[1:-1])          # without defaults
    database.run(lambda tx: table.put(tx, [table.encode("a", fields, tx.kind, position=1)]))
    assert database.query(lambda tx: [table.decode(row) for row in table.select(tx)]) == [("a", fields)]


def test_a_read_cut_short_changes_nothing_that_is_remembered(database):
    """Else the next save would write its differences over rows it has not seen."""
    mine, theirs = MirrorGroup("things", [THINGS]), MirrorGroup("things", [THINGS])
    save(database, mine, [Thing("a", "Super Metroid")])
    database.query(theirs.load)
    save(database, theirs, [Thing("a", "Mega Man X")])

    class Lost:
        """The connection drops after the marker was read."""

        def __init__(self, tx):
            self.document = tx.document

        def rows(self, *_args):
            raise ConnectionError("lost")

    with pytest.raises(ConnectionError):
        database.query(lambda tx: mine.load(Lost(tx)))
    with pytest.raises(WrittenSince):
        save(database, mine, [Thing("a", "Super Metroid")])


@pytest.mark.parametrize("name", HOSTILE)
def test_a_row_comes_back_exactly(database, name):
    thing = HOSTILE[name]
    group = MirrorGroup("things", [THINGS])
    save(database, group, [thing])
    back = stored(database)
    assert back == [vars(thing)]
    assert [type(v) for v in back[0].values()] == [
        float if key == "big" and type(value) is int else type(value)
        for key, value in vars(thing).items()]


def test_only_changed_rows_are_written(database):
    things = [Thing(str(n), f"Game {n}") for n in range(50)]
    group = MirrorGroup("things", [THINGS])
    assert save(database, group, things) == 50
    assert save(database, group, things) == 0
    things[7].name = "Mega Man X"
    things[9].parts.append("update")          # changed in place, not replaced
    assert save(database, group, things) == 2
    del things[3]
    assert save(database, group, things) == 1
    assert stored(database) == [vars(thing) for thing in things]


def test_rows_keep_their_order(database):
    group = MirrorGroup("things", [THINGS])
    things = [Thing(name) for name in "abcdef"]
    save(database, group, things)
    for order in ("bacdef", "abcdef", "fxedcba", "xf", ""):
        things = [Thing(name) for name in order]
        save(database, group, things)
        assert [row["id"] for row in stored(database)] == list(order)


def test_an_added_row_is_all_that_is_written(database):
    group = MirrorGroup("things", [THINGS])
    things = [Thing(str(n)) for n in range(20)]
    save(database, group, things)
    assert save(database, group, [*things, Thing("new")]) == 1


def test_two_rows_with_one_id_are_both_kept(database):
    group = MirrorGroup("things", [THINGS])
    things = [Thing("same", "Super Metroid"), Thing("same", "Mega Man X"), Thing("same", "Space Hunter")]
    save(database, group, things)
    assert [row["name"] for row in stored(database)] == ["Super Metroid", "Mega Man X", "Space Hunter"]
    assert {row["id"] for row in stored(database)} == {"same"}
    assert save(database, group, things) == 0


def test_ids_that_differ_only_in_case_accents_or_spaces_are_different_rows(database):
    """MariaDB would take some of these for the same key."""
    ids = ["game", "Game", "gamé", "game ", " game", "GAME"]
    save(database, MirrorGroup("things", [THINGS]), [Thing(name) for name in ids])
    assert [row["id"] for row in stored(database)] == ids


def test_a_failed_save_is_made_up_for_by_the_next(database):
    group = MirrorGroup("things", [THINGS])
    things = [Thing("a", "Super Metroid"), Thing("b")]
    save(database, group, things)
    things[0].name = "Mega Man X"
    changes = group.changes(rows(things), database.url.kind)

    def cut_off(tx):
        group.write(tx, changes)
        raise ConnectionError("lost")

    with pytest.raises(ConnectionError):
        database.run(cut_off)
    assert stored(database)[0]["name"] == "Super Metroid", "none of it was kept"
    assert save(database, group, things) == 1
    assert stored(database)[0]["name"] == "Mega Man X"


def test_a_save_on_top_of_someone_elses_is_refused(database):
    """Only differences are written, so they must be differences from what is there."""
    mine, theirs = MirrorGroup("things", [THINGS]), MirrorGroup("things", [THINGS])
    save(database, mine, [Thing("a", "Super Metroid")])
    database.query(theirs.load)
    save(database, theirs, [Thing("a", "Mega Man X")])
    with pytest.raises(WrittenSince):
        save(database, mine, [Thing("a", "Super Metroid")])
    database.query(mine.load)
    save(database, mine, [Thing("a", "Super Metroid")])
    assert [row["name"] for row in stored(database)] == ["Super Metroid"]


def test_creating_a_table_again_changes_nothing(database):
    """MariaDB cannot undo DDL, so a step cut short is run again."""
    save(database, MirrorGroup("things", [THINGS]), [Thing("a")])
    database.run(THINGS.create)
    assert len(stored(database)) == 1


def test_a_change_after_a_save_does_not_reach_what_is_remembered():
    mirror = Mirror(THINGS)
    thing = Thing("a", other={"deep": [1]})
    changes = mirror.changes([("a", vars(thing), None)], "sqlite")
    mirror.saved(changes)
    before = copy.deepcopy(vars(thing))
    thing.other["deep"].append(2)
    assert len(mirror.changes([("a", vars(thing), None)], "sqlite").put) == 1
    assert not mirror.changes([("a", before, None)], "sqlite").put


def test_a_connection_that_sat_idle_is_not_used_again(database, monkeypatch):
    """A firewall may have forgotten it without telling either end."""
    opened = []
    connect_ = database._connect
    monkeypatch.setattr(database, "_connect", lambda: opened.append(1) or connect_())
    database.close()
    for _ in range(3):
        database.query(lambda tx: tx.one("SELECT 1"))
    assert len(opened) == 1
    monkeypatch.setattr(database, "IDLE_SECONDS", -1)
    database.query(lambda tx: tx.one("SELECT 1"))
    assert len(opened) == 2


def test_a_connection_the_server_dropped_is_replaced(database):
    if database.url.kind == "sqlite":
        pytest.skip("no server")
    other = StateDatabase(database.url)
    assert database.query(lambda tx: tx.one("SELECT 1"))[0] == 1
    if database.url.kind == "postgresql":
        other.query(lambda tx: tx.rows("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                                       "WHERE pid <> pg_backend_pid() AND datname = current_database()"))
    else:
        ids = other.query(lambda tx: tx.rows(
            "SELECT id FROM information_schema.processlist WHERE id <> CONNECTION_ID() "
            "AND db = DATABASE()"))
        for (one,) in ids:
            other.query(lambda tx, one=one: tx.execute(f"KILL {int(one)}"))
    other.close()
    database.run(lambda tx: tx.put_document("x", "kept"))
    assert database.query(lambda tx: tx.document("x"))[0] == "kept"
