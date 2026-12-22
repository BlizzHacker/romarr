"""ROMarr's state in tables: moving in, saving, starting again, and moving back."""

from __future__ import annotations

import copy
import json
import os
import random
import threading

import pytest

from romarr import state_tables
from romarr.state_db import DatabaseUnavailable, StateDatabase
from romarr.state_tables import HISTORY, MARKER, STATE_TABLES, StateTables
from romarr.store import (
    DEFAULT_SETTINGS,
    Event,
    QueueItem,
    StateUnreadable,
    Store,
    SwitchCompressionJob,
    WantedItem,
)
from tests._databases import connect, database_url, has_mode, tables  # noqa: F401 - a fixture


@pytest.fixture
def start(tmp_path, database_url):  # noqa: F811
    """Start ROMarr's Store on the database, as a new process would."""
    opened = []

    def _start(path="romarr.json") -> Store:
        opened.append(Store(tmp_path / path, connect(database_url)))
        StateDatabase.start_finished()
        return opened[-1]
    yield _start
    for store in opened:
        store.database.close()


def content(store: Store) -> dict:
    """Everything a Store holds, as JSON gives it back (which has no tuples)."""
    return json.loads(json.dumps(store.document()))


def filled(store: Store) -> Store:
    """Something of every kind, through the methods ROMarr uses."""
    store.want("Super Metroid", "snes")
    store.want("Pokémon Test Quest", "gba", parts=["base", "update"])
    store.note_failure("Super Metroid", "snes", "no usable release")
    store.enqueue(QueueItem("Super Metroid", "snes", "Super Metroid (USA)", 5, "grabbed",
                            download_id="SABnzbd_nzo_1", selected_file={"hash": "aa", "index": 3}))
    store.enqueue(QueueItem("Mega Man X", "snes", "", 0, "failed", "no usable release", download_complete=True))
    store.record(Event("grabbed", "Super Metroid", "snes", "Super Metroid (USA)", indexer="Busy Indexer"))
    store.record(Event("patched", "Mega Man X", "snes", patch={"base_id": "42", "source": "local"}))
    store.put_item("indexers", {"name": "Prowlarr", "type": "prowlarr", "url": "http://prowlarr:9696",
                                "enable": True, "api_key": "k"})
    store.put_item("blocklist", {"id": "btih:abc", "title": "Bad (USA)", "size": 7,
                                 "blocked_at": 1700000000, "reason": "dead"})
    store.set_game_meta("snes", "Super Metroid", status="playing", rating=9)
    store.note_cover_miss("snes", "Space Hunter", 1700000000.5, "space hunter")
    store.indexer_backoff = {"busy indexer": {"name": "Busy Indexer", "level": 2,
                                              "until": 1800000000.25, "by": "grab"}}
    store.track_switch_compression(SwitchCompressionJob("/a.nsp", "switch", "Space Hunter", "http://c", "j1"))
    store.update_settings({"max_queue": 900})
    store.save(raise_on_error=True)
    return store


def older_version(tmp_path, url, document: str) -> None:
    """Save a state document the way ROMarr 1.30.2 does: no owner, no tables."""
    database = connect(url)
    database.write(document)
    database.close()


# -- saving and starting again ------------------------------------------------


def test_everything_is_there_after_a_restart(start):
    before = content(filled(start()))
    assert content(start()) == before


def test_a_fresh_start_has_the_default_settings(start):
    start()
    assert content(start())["settings"] == DEFAULT_SETTINGS


def test_each_kind_of_thing_has_a_table(start, database_url):  # noqa: F811
    store = filled(start())
    assert {"romarr_state", *(t.name for t in STATE_TABLES)} <= set(tables(store.database))
    counts = store.database.query(lambda tx: {
        t.name: tx.one(f'SELECT COUNT(*) FROM "{t.name}"')[0] for t in STATE_TABLES})
    assert counts["romarr_queue"] == counts["romarr_wanted"] == counts["romarr_history"] == 2
    for name in ("indexers", "blocklist", "games", "cover_lookups", "indexer_status", "switch_jobs"):
        assert counts[f"romarr_{name}"] == 1, name
    names = {row[0] for row in store.database.query(
        lambda tx: tx.rows('SELECT "name" FROM "romarr_settings"'))}
    assert "max_queue" in names and not names & {"blocklist", "game_meta", "cover_lookups"}


def test_one_change_writes_one_row(start, monkeypatch):
    store = filled(start())
    for n in range(200):
        store.queue.append(QueueItem(f"Game {n}", "snes", "", 0, "failed"))
    store.save(raise_on_error=True)
    written = []
    put = state_tables.Table.put
    monkeypatch.setattr(state_tables.Table, "put",
                        lambda self, tx, rows: written.extend((self.name, row[0]) for row in rows)
                        or put(self, tx, rows))
    row = store.queue[100]
    row.state = "imported"
    store.save(raise_on_error=True)
    assert written == [("romarr_queue", row.id)]
    written.clear()
    store.save(raise_on_error=True)
    assert written == []


def test_a_setting_that_is_removed_stays_removed(start):
    store = start()
    store.settings["_totp_secret"] = "x"
    store.save()
    del store.settings["_totp_secret"]
    store.save()
    assert "_totp_secret" not in start().settings


@pytest.mark.parametrize("value", [
    [], {}, None, "text", [1, 2], [{"id": "a"}, "text"], [{"no": "id"}, {"no": "id"}],
    [{"id": "a"}, {"id": "a", "x": 1}], [{"id": 7}], [{"id": "a", "position": 9, "extra": "e"}],
    [{"id": "a", "name": None, "enable": 1, "type": ["x"]}], [{"id": "a", "~no-key": True}],
], ids=repr)
def test_a_list_setting_of_any_shape_comes_back(start, value):
    store = start()
    store.settings["indexers"] = copy.deepcopy(value)
    store.save(raise_on_error=True)
    assert start().settings["indexers"] == value


@pytest.mark.parametrize("value", [
    {}, {"a": {}}, {"a": 1}, {"": {"game": "x"}}, {" a ": {"rating": 1}, "a": {"rating": 2}},
    {"k" * 4000: {"notes": "x"}}, {"a": {"~name": "b"}}, {"A": {}, "a": {}},
    {"a": {"~row": {"rating": 5}, "notes": "keep"}}, {"k" * 4000: {"~row": {}, "~name": None}},
    {"a": {"~no-key": True}},
], ids=lambda value: repr(value)[:40])
def test_a_named_setting_of_any_shape_comes_back(start, value):
    store = start()
    store.settings["game_meta"] = copy.deepcopy(value)
    store.settings["x" * 300] = value
    store.save(raise_on_error=True)
    again = start().settings
    assert again["game_meta"] == value and again["x" * 300] == value


def test_rows_written_before_these_names_were_reserved_are_read_as_they_are():
    from romarr.tables import named, unnamed
    assert unnamed("a", {"~row": {"rating": 5}, "notes": "keep"}) == ("a", {"~row": {"rating": 5}, "notes": "keep"})
    key, _ = named(" a ", {})
    assert unnamed(key, {"rating": 1, "~name": " a "}) == (" a ", {"rating": 1})


def test_any_order_of_changes_gives_the_same_state_as_the_file(start, tmp_path):
    """The file rewrites everything, so it is what the tables have to agree with."""
    rng = random.Random(7)
    titles = ["Super Metroid", "Mega Man X", "Space Hunter", "Pokémon Quest", "Backoff Test Quest"]
    stores = [start(), Store(tmp_path / "file.json", None)]

    def both(change):
        for store in stores:
            change(store)

    for _ in range(300):
        title, other = rng.choice(titles), rng.choice(titles)
        roll, at = rng.randrange(12), f"2026-12-21T10:00:{rng.randrange(60):02d}+00:00"
        size, pick = rng.randrange(10**6), rng.random()

        def change(store, title=title, other=other, roll=roll, at=at, size=size, pick=pick):
            queue = store.queue
            chosen = queue[int(pick * len(queue))] if queue else None
            if roll < 3:
                store.enqueue(QueueItem(title, "snes", f"{title} {size}", 1, "grabbed", at=at,
                                        id=f"{title}-{size}"))
            elif roll == 3 and chosen:
                store.remove_queue_rows(lambda row: row.id == chosen.id)
            elif roll == 4 and chosen:
                chosen.state, chosen.detail = "failed", other
                store.save()
            elif roll == 5:
                store.set_queue(reversed(store.queue))
            elif roll == 6:
                store.wanted.append(WantedItem(title, "snes", added=at))
                store.save()
            elif roll == 7:
                store.unwant(title, "snes")
            elif roll == 8:
                store.record(Event("imported", title, "snes", size=size, at=at))
            elif roll == 9:
                store.set_game_meta("snes", title, rating=size % 11)
            elif roll == 10:
                store.put_item("blocklist", {"id": title, "size": size})
            else:
                store.delete_item("blocklist", other)
        both(change)
    assert content(stores[0]) == content(stores[1])
    assert content(start()) == content(Store(tmp_path / "file.json", None))


# -- moving in ----------------------------------------------------------------


def test_the_file_moves_in_once_and_is_left_alone(start, tmp_path):
    path = tmp_path / "romarr.json"
    before = content(filled(Store(path, None)))
    text = path.read_bytes()
    moved = start()
    assert content(moved) == before
    moved.want("Mega Man X", "snes")
    assert path.read_bytes() == text
    assert [w.game for w in start().wanted] == ["Super Metroid", "Pokémon Test Quest", "Mega Man X"]


def test_the_document_an_older_version_kept_in_the_database_moves_in(start, tmp_path, database_url):  # noqa: F811
    before = content(filled(Store(tmp_path / "old.json", None)))
    text = (tmp_path / "old.json").read_text(encoding="utf-8")
    older_version(tmp_path, database_url, text)
    moved = start()
    assert content(moved) == before
    assert moved.database.read() == text


def test_a_hand_edited_file_moves_in_as_it_is(start, tmp_path):
    raw = {
        "settings": {"max_queue": "lots", "auto_update": "yes", "weird": [None, {"a": float("nan")}],
                     "blocklist": [{"id": 5}, {"id": "x", "size": "big"}], "game_meta": []},
        "wanted": [{"game": "Super Metroid", "platform": "snes", "attempts": "3", "added": ""},
                   {"game": "super metroid", "platform": "snes", "added": "x"}],
        "queue": [{"game": "a\0b", "platform": "", "release": "", "seeders": None, "state": "odd", "at": 0,
                   "from_a_newer_version": 1}],
        "events": [{"kind": "", "game": "x" * 5000, "platform": "p" * 300, "at": "long ago",
                    "patch": {"base_id": 7}}, {"kind": "imported", "game": "", "platform": "", "at": None}],
    }
    (tmp_path / "romarr.json").write_text(json.dumps(raw), encoding="utf-8")
    plain = Store(tmp_path / "romarr.json", None)
    expected = json.dumps(content(plain), sort_keys=True)
    assert json.dumps(content(start()), sort_keys=True) == expected
    assert json.dumps(content(start()), sort_keys=True) == expected


def test_a_copy_that_does_not_match_changes_nothing(start, tmp_path, database_url, monkeypatch):  # noqa: F811
    filled(Store(tmp_path / "romarr.json", None))
    encode = state_tables.QUEUE.encode
    monkeypatch.setattr(state_tables.QUEUE, "encode", lambda key, fields, kind, **more: encode(
        key, {**fields, "game": "wrong"}, kind, **more))
    with pytest.raises(StateUnreadable, match="queue"):
        start()
    StateDatabase.start_failed()
    database = connect(database_url)
    assert database.query(lambda tx: tx.document(MARKER)) is None
    assert database.query(lambda tx: tx.one('SELECT COUNT(*) FROM "romarr_history"'))[0] == 0
    monkeypatch.undo()
    assert len(start().queue) == 2


def test_a_copy_cut_short_starts_again(start, tmp_path, monkeypatch):
    before = content(filled(Store(tmp_path / "romarr.json", None)))
    monkeypatch.setattr(state_tables.HISTORY, "put", lambda *_: 1 / 0)
    with pytest.raises(StateUnreadable, match="ZeroDivisionError"):
        start()
    monkeypatch.undo()
    assert content(start()) == before


def test_two_first_starts_at_once_leave_one_state(tmp_path, database_url):  # noqa: F811
    """Whichever claims last owns it; neither may find half a copy."""
    before = content(filled(Store(tmp_path / "romarr.json", None)))
    results = []

    def begin():
        try:
            results.append(Store(tmp_path / "romarr.json", connect(database_url)))
        except StateUnreadable as err:
            results.append(err)

    threads = [threading.Thread(target=begin) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    owners = [store for store in results if isinstance(store, Store) and not store.replaced()]
    assert len(results) == 4 and len(owners) == 1
    assert content(owners[0]) == before
    owners[0].want("Mega Man X", "snes")
    assert not owners[0].taken_over


# -- moving back and forth ----------------------------------------------------


def test_an_older_version_carries_on_after_an_orderly_stop(start, tmp_path):
    store = filled(start())
    before = content(store)
    store.close()
    (tmp_path / "back.json").write_text(store.database.read(), encoding="utf-8")
    assert content(Store(tmp_path / "back.json", None)) == before


def test_what_an_older_version_changed_is_taken_over(start, tmp_path, database_url):  # noqa: F811
    store = filled(start())
    store.close()
    (tmp_path / "back.json").write_text(store.database.read(), encoding="utf-8")
    old = Store(tmp_path / "back.json", None)
    old.want("Space Hunter", "snes")
    old.unwant("Super Metroid", "snes")
    old.record(Event("imported", "Space Hunter", "snes"))
    older_version(tmp_path, database_url, (tmp_path / "back.json").read_text(encoding="utf-8"))
    again = start()
    assert content(again) == content(old)
    ids = again.database.query(lambda tx: tx.rows('SELECT "id" FROM "romarr_history" ORDER BY "id"'))
    assert [row[0] for row in ids] == [1, 2, 3], "known events are not copied twice"
    kept = [path for path in tmp_path.iterdir() if path.name.startswith("romarr.json.database-")]
    assert [[row["game"] for row in json.loads(path.read_text(encoding="utf-8"))["wanted"]]
            for path in kept] == [["Super Metroid", "Pokémon Test Quest"]]
    assert content(start()) == content(old)


def test_a_late_save_of_an_older_version_does_not_undo_newer_ones(start, tmp_path, database_url):  # noqa: F811
    """An old container that writes once more while the update is starting."""
    filled(Store(tmp_path / "romarr.json", None))
    store = start()
    older_version(tmp_path, database_url, json.dumps({"settings": {}}))
    store.want("Mega Man X", "snes")
    assert "Mega Man X" in [w.game for w in start().wanted]


def test_a_newer_schema_stops_this_version(start):
    store = filled(start())
    marker = json.loads(store.database.query(lambda tx: tx.document(MARKER))[0])
    marker["schema"].append(999)
    store.database.run(lambda tx: tx.put_document(MARKER, json.dumps(marker)))
    with pytest.raises(DatabaseUnavailable, match="newer ROMarr"):
        start()
    assert not store.replaced(), "and does not take the database from the one that knows it"


def test_a_new_schema_step_runs_once(start, monkeypatch):
    before = content(filled(start()))
    ran = []
    extra = state_tables.Table("romarr_extra")
    number = max(state_tables.SCHEMA) + 1
    monkeypatch.setitem(state_tables.SCHEMA, number, lambda tx: (ran.append(1), extra.create(tx)))
    assert content(start()) == before
    store = start()
    store.want("Mega Man X", "snes")
    assert ran == [1]
    assert json.loads(store.database.query(lambda tx: tx.document(MARKER))[0])["schema"][-1] == number
    assert "romarr_extra" in tables(store.database)


def test_export_writes_the_file_and_changes_nothing(start, tmp_path, database_url):  # noqa: F811
    store = filled(start())
    env = {"ROMARR_DATABASE_URL": database_url}
    written = state_tables.write_files(tmp_path / "out", env)
    assert written == [str(tmp_path / "out" / "romarr.json")]
    assert has_mode(tmp_path / "out" / "romarr.json", 0o600)
    assert content(Store(tmp_path / "out" / "romarr.json", None)) == content(store)
    store.want("Mega Man X", "snes")
    assert not store.taken_over, "exporting does not take the database over"
    with pytest.raises(FileExistsError):
        state_tables.write_files(tmp_path / "out", env)


def test_an_export_by_root_belongs_to_the_folders_owner(start, tmp_path, database_url, monkeypatch):  # noqa: F811
    """`docker exec` is root; ROMarr must be able to use the files, and the folders they are in."""
    start()
    monkeypatch.setattr(state_tables, "EXPORTS", [lambda database: [("a.json", ""), ("b/c/d.json", "")]])
    owned = []
    monkeypatch.setattr(state_tables.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(state_tables.os, "chown", lambda path, *ids: owned.append(path), raising=False)
    out = tmp_path / "out"
    state_tables.write_files(out, {"ROMARR_DATABASE_URL": database_url})
    assert sorted(owned) == [out, out / "a.json", out / "b", out / "b/c", out / "b/c/d.json"]


def test_export_of_a_database_that_has_not_been_updated(tmp_path, database_url):  # noqa: F811
    filled(Store(tmp_path / "old.json", None))
    older_version(tmp_path, database_url, (tmp_path / "old.json").read_text(encoding="utf-8"))
    state_tables.write_files(tmp_path / "out", {"ROMARR_DATABASE_URL": database_url})
    assert (tmp_path / "out" / "romarr.json").read_text(encoding="utf-8") == (
        tmp_path / "old.json").read_text(encoding="utf-8")


def test_a_backup_holds_the_state_of_now(start):
    """Not `romarr.json`, which is from before the move."""
    pytest.importorskip("requests")
    from types import SimpleNamespace

    from romarr.health_fixes import create_backup
    store = filled(start())
    made = create_backup(SimpleNamespace(store=store))
    assert made["ok"]
    backup = store.path.parent / "backups" / made["backup"]
    assert json.loads(backup.read_text(encoding="utf-8")) == content(store)


# -- when things go wrong -----------------------------------------------------


def test_a_state_that_came_back_is_written_whole(start):
    """A newer ROMarr saved, failed to start, and gave the database back."""
    first = filled(start())
    second = Store(first.path, connect_like(first))
    second.unwant("Super Metroid", "snes")
    second.record(Event("ignored", "Space Hunter", "snes"))
    StateDatabase.start_failed()
    first.record(Event("imported", "Mega Man X", "snes"))
    assert not first.taken_over
    again = start()
    assert content(again)["wanted"] == content(first)["wanted"]
    assert [e.kind for e in again.events] == ["grabbed", "patched", "ignored", "imported"]


def given_back(first: Store, *, kind: str = "ignored") -> None:
    """A newer ROMarr took the database, saved an event, failed to start, and gave it back."""
    second = Store(first.path, connect_like(first))
    second.record(Event(kind, "Space Hunter", "snes"))
    second.database.close()
    StateDatabase.start_failed()


def test_history_has_no_gap_after_the_state_came_back(start):
    first = filled(start())
    given_back(first)
    first.record(Event("imported", "Mega Man X", "snes"))
    kinds = ["imported", "ignored", "patched", "grabbed"]
    assert [event["kind"] for event in first.history()] == kinds
    assert sorted(kind for kind, _, _, count in first.history_counts() for _ in range(count)) == sorted(kinds)
    assert [event.kind for event in start().events] == kinds[::-1]


def test_a_failed_look_at_what_came_back_loses_no_event(start, monkeypatch):
    """The event this ROMarr adds was numbered like the one the other saved."""
    first = filled(start())
    given_back(first)
    select = state_tables.Table.select

    def lost(self, *args):
        if self is HISTORY:
            raise ConnectionError("server closed the connection unexpectedly")
        return select(self, *args)

    monkeypatch.setattr(state_tables.Table, "select", lost)
    first.record(Event("imported", "Mega Man X", "snes"))              # not saved
    monkeypatch.undo()
    first.save(raise_on_error=True)
    assert [event.kind for event in start().events] == ["grabbed", "patched", "ignored", "imported"]


def test_a_durable_event_that_fails_leaves_what_came_back(start, monkeypatch):
    first = filled(start())
    given_back(first)
    monkeypatch.setattr(state_tables.Table, "put", lambda *_args: 1 / 0)
    with pytest.raises(OSError, match="ZeroDivisionError"):
        first.record(Event("imported", "Mega Man X", "snes"), durable=True)
    monkeypatch.undo()
    assert [event["kind"] for event in first.history()] == ["ignored", "patched", "grabbed"]


def test_a_change_after_the_last_save_reaches_an_older_version(start, tmp_path, database_url):  # noqa: F811
    """A job may still be running when ROMarr stops."""
    store = filled(start())
    store.close()
    store.want("Space Hunter", "snes")
    database = connect(database_url)
    try:
        wanted = json.loads(database.read())["wanted"]
    finally:
        database.close()
    assert "Space Hunter" in [row["game"] for row in wanted]
    assert content(start()) == content(store)


def connect_like(store: Store) -> StateDatabase:
    return StateDatabase(store.database.url)


def test_a_save_whose_answer_was_lost_is_not_repeated(start, monkeypatch):
    """The server committed, and the connection dropped before it said so."""
    store = filled(start())
    run = store.database.run

    def lost(work):
        run(work)
        raise ConnectionError("server closed the connection unexpectedly")

    monkeypatch.setattr(store.database, "run", lost)
    store.record(Event("imported", "Space Hunter", "snes"))
    with pytest.raises(OSError, match="ConnectionError"):
        store.update_settings({"max_queue": 700})
    assert store.settings["max_queue"] == 900
    monkeypatch.undo()
    store.want("Mega Man X", "snes")
    assert content(start()) == content(store)
    assert [e.kind for e in start().events] == ["grabbed", "patched", "imported"]


def test_changes_during_an_outage_are_saved_when_it_ends(start, monkeypatch):
    store = filled(start())
    monkeypatch.setattr(store.database, "_connect", lambda: 1 / 0)
    store.database.close()
    store.want("Mega Man X", "snes")
    store.record(Event("imported", "Mega Man X", "snes"))
    store.unwant("Super Metroid", "snes")
    monkeypatch.undo()
    store.save(raise_on_error=True)
    assert content(start()) == content(store)


def test_what_json_cannot_hold_changes_nothing(start):
    store = filled(start())
    before = content(store)
    store.settings["broken"] = object()
    with pytest.raises(OSError, match="TypeError"):
        store.save(raise_on_error=True)
    assert content(start()) == before


def test_saves_from_many_threads_all_arrive(start):
    store = start()
    threads = [threading.Thread(target=lambda n=n: [
        store.enqueue(QueueItem(f"Game {n}-{i}", "snes", "", 0, "grabbed")) for i in range(10)])
        for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert len(start().queue) == 80


def test_an_orderly_stop_saves_what_an_outage_kept_back(start, tmp_path, monkeypatch):
    store = filled(start())
    monkeypatch.setattr(store.database, "_connect", lambda: 1 / 0)
    store.database.close()
    store.want("Mega Man X", "snes")
    monkeypatch.undo()
    store.close()
    (tmp_path / "back.json").write_text(store.database.read(), encoding="utf-8")
    assert content(Store(tmp_path / "back.json", None)) == content(store) == content(start())


def test_an_orderly_stop_after_a_failed_update_leaves_the_state_of_the_one_that_ran(start, tmp_path):
    """The update saved something, failed to start, and nothing was saved since."""
    first = filled(start())
    second = Store(first.path, connect_like(first))
    second.unwant("Super Metroid", "snes")
    StateDatabase.start_failed()
    first.close()
    (tmp_path / "back.json").write_text(first.database.read(), encoding="utf-8")
    assert content(Store(tmp_path / "back.json", None)) == content(first) == content(start())


def test_a_change_undone_after_a_lost_answer_does_not_come_back(start, monkeypatch):
    """Memory is as it was, so nothing seems to have changed; the database disagrees."""
    store = filled(start())
    run = store.database.run

    def lost(work):
        run(work)
        raise ConnectionError("server closed the connection unexpectedly")

    monkeypatch.setattr(store.database, "run", lost)
    with pytest.raises(OSError):
        store.restore_settings({"_password_hash": "new"})
    monkeypatch.undo()
    store.save(raise_on_error=True)
    assert "_password_hash" not in start().settings


def test_events_since_the_last_orderly_stop_do_not_double_the_history(start, tmp_path, database_url):  # noqa: F811
    store = start()
    for n in range(5):
        store.record(Event("grabbed", f"Game {n}", "snes"))
    store.close()
    (tmp_path / "back.json").write_text(store.database.read(), encoding="utf-8")
    store.record(Event("imported", "Before the crash", "snes"))
    old = Store(tmp_path / "back.json", None)
    old.record(Event("imported", "By the older version", "snes"))
    older_version(tmp_path, database_url, (tmp_path / "back.json").read_text(encoding="utf-8"))
    assert [e["game"] for e in start().history(100)] == [
        "By the older version", "Before the crash", *(f"Game {n}" for n in (4, 3, 2, 1, 0))]


@pytest.mark.parametrize("before,after", [(1, True), (0, False), (True, 1), ({"a": 1}, {"a": True}), (2, 2.0)])
def test_a_change_of_type_alone_is_saved(start, before, after):
    store = start()
    store.settings["compress_switch_imports"] = before
    store.save()
    store.settings["compress_switch_imports"] = after
    store.save()
    assert repr(start().settings["compress_switch_imports"]) == repr(after)


def test_a_save_with_nothing_to_write_does_not_claim_to_own_the_database(start):
    first = start()
    Store(first.path, connect_like(first))
    assert first.replaced()
    first.save()
    assert first.taken_over


@pytest.mark.skipif(os.name == "nt", reason="encrypted state needs POSIX")
def test_encryption_never_starts_empty_beside_tables(start, tmp_path, database_url, monkeypatch):  # noqa: F811
    filled(start())
    monkeypatch.setattr("romarr.state_crypto.from_env", lambda env, path: (object(), False))
    with pytest.raises(StateUnreadable, match="unencrypted, in tables"):
        Store(tmp_path / "romarr.json", connect(database_url))


def test_rows_the_file_would_load_do_not_stop_the_move(start, tmp_path):
    (tmp_path / "romarr.json").write_text(json.dumps({
        "settings": {}, "wanted": [{"game": None, "platform": "snes", "added": ""}],
        "indexer_backoff": {"a": 5, "b": {"level": 1}}}), encoding="utf-8")
    store = start()
    assert store.wanted[0].game is None and store.indexer_backoff == {"b": {"level": 1}}
    assert content(start()) == content(store)


def test_a_state_too_big_for_one_value_stops_an_older_version(start, tmp_path, monkeypatch, caplog):
    """MariaDB's max_allowed_packet. An older version must not go back in time instead."""
    store = filled(start())
    store.close()
    monkeypatch.setattr(StateDatabase, "largest_value", lambda self: 2000)
    store.want("Mega Man X", "snes")
    store.close()
    assert "max_allowed_packet" in caplog.text
    (tmp_path / "back.json").write_text(store.database.read(), encoding="utf-8")
    with pytest.raises(StateUnreadable):
        Store(tmp_path / "back.json", None)
    assert content(start()) == content(store)


@pytest.mark.parametrize("encoding,in_tables", [("SQL_ASCII", True), ("LATIN1", False)])
def test_a_postgres_database_that_is_not_utf8(tmp_path, database_url, encoding, in_tables):  # noqa: F811
    if not database_url.startswith("postgresql"):
        pytest.skip("a PostgreSQL setting")
    server = connect(database_url)
    con = server._connect()
    con.autocommit = True
    name = f"romarr_{encoding.lower()}"
    con.execute(f"DROP DATABASE IF EXISTS {name}")
    con.execute(f"CREATE DATABASE {name} ENCODING '{encoding}' LOCALE 'C' TEMPLATE template0")
    try:
        url = database_url.rpartition("/")[0] + f"/{name}"
        store = filled(Store(tmp_path / "romarr.json", connect(url)))
        store.want("ゼルダ", "snes")
        assert (store.tables is not None) is in_tables
        again = Store(tmp_path / "romarr.json", connect(url))
        assert content(again) == content(store)
        for each in (store, again):
            each.database.close()
    finally:
        con.execute(f"DROP DATABASE {name} WITH (FORCE)")
        con.close()


# -- history ------------------------------------------------------------------


@pytest.fixture
def long_history(start, monkeypatch):
    """300 events with only the newest 40 in memory."""
    monkeypatch.setattr(Store, "MAX_EVENTS", 40)
    store = start()
    for n in range(300):
        store.events.append(Event(
            "patched" if n % 50 == 0 else ("grabbed", "imported")[n % 2], f"Game {n % 30}",
            ("snes", "gba")[n % 3 == 0], detail=str(n), indexer="Busy Indexer" if n % 2 == 0 else "",
            patch={"base_id": n % 100} if n % 50 == 0 else {}))
        del store.events[:-40]
        store.save(raise_on_error=True)
    return store


def details(events) -> list[int]:
    return [int(event["detail"]) for event in events]


def test_history_goes_back_further_than_memory(long_history):
    assert len(long_history.events) == 40
    assert details(long_history.history(1000)) == list(range(299, -1, -1))
    assert details(long_history.history(60)) == list(range(299, 239, -1))
    assert len(long_history.history(10)) == 10


def test_history_of_one_kind_game_or_patch(long_history):
    everything = list(range(299, -1, -1))
    assert details(long_history.history(1000, "imported")) == [n for n in everything if n % 2 and n % 50]
    assert details(long_history.history(1000, platform="snes", title="GAME 7")) == [
        n for n in everything if n % 30 == 7 and n % 3]
    assert details(long_history.history(1000, "patched", patch_base="50")) == [250, 150, 50]


def test_history_is_counted_whole(long_history):
    counts = long_history.history_counts()
    assert sum(count for *_, count in counts) == 300
    assert sum(count for kind, *_, count in counts if kind == "patched") == 6


def test_history_survives_a_restart_and_goes_on(long_history, start):
    again = start()
    again.record(Event("imported", "Space Hunter", "snes", detail="300"))
    assert details(again.history(1000)) == list(range(300, -1, -1))


def test_history_from_memory_when_the_database_is_away(long_history, monkeypatch):
    monkeypatch.setattr(long_history.database, "query", lambda work: 1 / 0)
    assert len(long_history.history(1000)) == 40
    assert sum(count for *_, count in long_history.history_counts()) == 40


def test_each_history_index_is_used(long_history, database_url):  # noqa: F811
    """An index nothing uses only slows every write down."""
    database = long_history.database
    kind = database.url.kind
    asked = []

    class Recording(StateTables):
        def __init__(self):
            super().__init__(database)
    look = Recording()
    rows = HISTORY.select

    def note(tx, tail="", values=()):
        names = ", ".join(f'"{column.name}"' for column in HISTORY.columns)
        asked.append((f'SELECT {names} FROM "{HISTORY.name}" {tail}', values))
        return rows(tx, tail, values)

    HISTORY.select = note
    try:
        look.older_history(5, platform="snes", title="Game 7", before=250)
        look.older_history(5, kind="patched", before=250)
        look.older_history(5, patch_base="50", before=250)
    finally:
        del HISTORY.select

    def plan(tx, sql, values):
        if kind == "postgresql":
            tx.execute("SET LOCAL enable_seqscan = off")
        explain = "EXPLAIN QUERY PLAN " if kind == "sqlite" else "EXPLAIN "
        return str(tx.rows(explain + sql, values))

    plans = [database.query(lambda tx, one=one: plan(tx, *one)) for one in asked]
    for (columns, found) in zip(HISTORY.indexes, plans, strict=False):
        assert any(f"ix_romarr_history_{'_'.join(columns)}" in text for text in plans), (columns, found)
