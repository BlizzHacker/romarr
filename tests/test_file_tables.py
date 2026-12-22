"""The small files beside the state, in tables: hashes, invites and save sync."""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from pathlib import Path

import pytest

from romarr import reconcile_hashes
from romarr.file_tables import (
    FILE_TABLES,
    HASHES,
    INVITES,
    RECONCILE,
    SAVE_SYNC,
    exported,
    ledger_shelf,
)
from romarr.hashes import Entry, HashIndex
from romarr.moved_files import TablesUnavailable
from romarr.netplay_invites import NetplayInviteStore
from romarr.reconcile_hashes import ReconcileHashes
from romarr.save_sync import Ledger
from romarr.store import StateUnreadable
from romarr.tables import Table
from tests._databases import connect, database_url  # noqa: F401 - a fixture

SECRET = "postgresql://romarr:hunter2@db"


@pytest.fixture
def database(database_url):  # noqa: F811
    """A database with the tables, owned by this test."""
    opened = connect(database_url)
    opened.claim()
    opened.run(lambda tx: [table.create(tx) for table in FILE_TABLES])
    yield opened
    opened.close()


@pytest.fixture
def written(monkeypatch):
    """Every row written, as (table, key)."""
    rows = []
    put = Table.put

    def note(self, tx, given, **options):
        given = list(given)
        rows.extend((self.name, row[0]) for row in given)
        put(self, tx, given, **options)
    monkeypatch.setattr(Table, "put", note)
    return rows


class Outage:
    """Take the database away, and give it back."""

    def __init__(self, database, monkeypatch):
        self.database, self.monkeypatch = database, monkeypatch

    def __enter__(self):
        def refuse():
            raise RuntimeError(f"could not reach {SECRET}")
        self.monkeypatch.setattr(self.database, "_connect", refuse)
        self.database.close()

    def __exit__(self, *_):
        self.monkeypatch.undo()


def answer_lost(database, monkeypatch):
    """The next write is committed, and the connection drops before that is known."""
    run = database.run

    def lost(work):
        monkeypatch.undo()
        run(work)
        raise RuntimeError("server closed the connection")
    monkeypatch.setattr(database, "run", lost)


def sha(n) -> str:
    return f"{n:040x}"


# -- romarr-hashes.json ---------------------------------------------------------


@pytest.fixture
def index(database, tmp_path):
    """Open the hash index, as a new process would."""
    def _open() -> HashIndex:
        made = HashIndex(tmp_path / "romarr-hashes.json", database)
        made.load()
        return made
    return _open


def test_the_hash_index_moves_in_and_back(index, tmp_path):
    path = tmp_path / "romarr-hashes.json"
    plain = HashIndex(path)
    plain.add(sha(1), "Super Metroid (USA)", "snes", False, "snes/a.sfc", sha(11))
    plain.add(sha(2), "Super Metroid (Europe)", "snes", False, "snes/b.sfc")
    plain.add("not a hash" * 90, "Nul\0 \ud800", "x" * 600, True, " spaced ")
    plain.save()
    before = path.read_bytes()
    first = index()
    assert first.entries() == plain.entries()
    assert first.for_game("Super Metroid", "snes").sha1 == sha(1), "the first one still counts"
    assert first.by_sha1(sha(11)).sha1 == sha(1)
    assert path.read_bytes() == before
    first.add(sha(3), "Mega Man X", "snes", True)
    first.save()
    assert path.read_bytes() == before, "only a stop writes the file"
    first.leave()
    plain.load()
    assert plain.entries() == first.entries() == index().entries()


def test_the_table_and_the_file_keep_the_same_index(index, tmp_path):
    """Any order of changes, with restarts between them."""
    chance = random.Random(7)
    plain, stored = HashIndex(tmp_path / "plain.json"), index()
    names = ["Super Metroid (USA)", "Super Metroid (Europe)", "Mega Man X", "Space Hunter"]
    for step in range(250):
        n = chance.randrange(12)
        what = chance.choice(("add", "add", "add", "move", "remove", "audit", "restart", "clear"))
        args = (sha(n), names[n % 4], ("snes", "gba")[n % 3 == 0], bool(step % 2), f"p{n}",
                chance.choice((None, "", sha(100 + n % 5))))
        audit = [Entry(sha(m), names[m % 4], "snes", bool(m % 2), f"p{m}")
                 for m in chance.sample(range(12), 4)]
        for one in (plain, stored):
            if what == "add":
                one.add(*args)
            elif what == "move":
                one.move_paths({f"p{n}": f"p{(n + 1) % 12}"}, physical_hashes={f"p{n}": sha(200 + n)})
            elif what == "remove":
                one.remove_paths({f"p{n}", f"p{n + 1}"}, root=tmp_path)
            elif what == "audit":
                one.replace_platform("snes", [Entry(**vars(entry)) for entry in audit])
            elif what == "clear":
                one.clear_platform("gba")
        if chance.random() < .5 or what == "restart":
            plain.save()
            stored.save()
            if what == "restart":
                plain.load()
                stored = index()
        assert stored.entries() == plain.entries(), (step, what)
        assert stored._by_game == plain._by_game, (step, what)
    stored.leave()
    assert json.loads(stored.path.read_text(encoding="utf-8"))["entries"] == [
        vars(entry) for entry in stored.entries()]


def test_one_imported_file_writes_one_row(index, written):
    first = index()
    for n in range(50):
        first.add(sha(n), f"Game {n}", "snes", path=f"snes/{n}")
    first.save()
    written.clear()
    first.add(sha(99), "Mega Man X", "snes")
    first.save()
    first.move_paths({"snes/7": "snes/seven"})
    first.save()
    assert written == [(HASHES.name, sha(99)), (HASHES.name, sha(7))]
    assert index().entries() == first.entries()


def test_a_failed_audit_changes_neither_memory_nor_table(index, database, monkeypatch):
    first = index()
    first.add(sha(1), "Super Metroid", "snes")
    first.add(sha(2), "Space Hunter", "gba")
    first.save()
    first.add(sha(3), "Mega Man X", "gba")
    before = first.entries()
    with Outage(database, monkeypatch), pytest.raises(OSError) as raised:
        first.replace_platform("snes", [Entry(sha(4), "Mega Man X", "snes"),
                                        Entry(sha(1), "Super Metroid", "snes")])
    assert "hunter2" not in str(raised.value)
    assert first.entries() == before and first.for_game("Super Metroid", "snes").sha1 == sha(1)
    assert [entry.sha1 for entry in index().entries()] == [sha(1), sha(2)]
    first.save()
    assert index().entries() == before, "what was not saved before the audit still is"


def test_an_audit_with_a_wrong_entry_changes_nothing(index):
    first = index()
    first.add(sha(1), "Super Metroid", "snes")
    first.save()
    with pytest.raises(ValueError):
        first.replace_platform("snes", [Entry(sha(2), "a", "snes"), Entry(sha(3), "b", "gba")])
    assert [entry.sha1 for entry in first.entries()] == [sha(1)]
    first.add(sha(4), "Mega Man X", "snes")
    first.save()
    assert index().entries() == first.entries()


def test_changes_to_the_index_during_an_outage_are_saved_after_it(index, database, monkeypatch, caplog):
    first = index()
    with Outage(database, monkeypatch):
        first.add(sha(1), "Super Metroid", "snes")
        first.save()
        with pytest.raises(OSError):
            first.save(strict=True)
    assert "could not write the hash index" in caplog.text and "hunter2" not in caplog.text
    first.save()
    assert index().entries() == first.entries()
    with Outage(database, monkeypatch):
        first.add(sha(2), "Mega Man X", "snes")
        first.save()
    first.leave()
    assert sha(2) in first.path.read_text(encoding="utf-8"), "a stop tries once more"


def test_an_index_save_whose_answer_was_lost_is_made_good(index, database, monkeypatch):
    first = index()
    first.add(sha(1), "Super Metroid", "snes")
    first.save()
    answer_lost(database, monkeypatch)
    with pytest.raises(OSError):
        first.replace_platform("snes", [Entry(sha(2), "Mega Man X", "snes")])
    first.add(sha(3), "Space Hunter", "snes")
    first.save()
    assert [entry.sha1 for entry in index().entries()] == [sha(1), sha(3)]
    assert index().entries() == first.entries()


def test_an_audit_that_failed_does_not_come_back_after_a_lost_answer(index, database, monkeypatch):
    """It was told to have failed, and nothing has changed since."""
    first = index()
    first.add(sha(1), "Super Metroid", "snes")
    first.save()
    answer_lost(database, monkeypatch)
    with pytest.raises(OSError):
        first.replace_platform("snes", [Entry(sha(2), "Mega Man X", "snes")])
    first.leave()
    assert [entry.sha1 for entry in index().entries()] == [sha(1)]
    assert sha(2) not in first.path.read_text(encoding="utf-8")


def test_another_owners_changes_to_the_index_do_not_mix_with_it(index, database, database_url):  # noqa: F811
    first = index()
    first.add(sha(1), "Super Metroid", "snes")
    first.save()
    other = connect(database_url)
    other.claim()
    theirs = HashIndex(first.path, other)
    theirs.load()
    theirs.add(sha(2), "Mega Man X", "snes")
    theirs.save()
    first.add(sha(3), "Space Hunter", "snes")
    with pytest.raises(OSError, match="taken over"):
        first.save(strict=True)
    other._transaction(lambda cur: other._withdraw(cur))
    other.close()
    first.save(strict=True)
    assert index().entries() == first.entries()


def test_the_index_is_never_taken_for_empty_in_an_outage(index, database, monkeypatch, tmp_path):
    first = index()
    first.add(sha(1), "Super Metroid", "snes")
    first.save()
    again = HashIndex(first.path, database)
    with Outage(database, monkeypatch), pytest.raises(StateUnreadable) as raised:
        again.load()
    assert "hunter2" not in str(raised.value)


@pytest.mark.parametrize("text", ["{", "[]", '{"entries": 5}', '{"entries": null}'])
def test_a_damaged_index_file_starts_empty(index, tmp_path, text, caplog):
    path = tmp_path / "romarr-hashes.json"
    path.write_text(text, encoding="utf-8")
    first = index()
    assert len(first) == 0 and "damaged" in caplog.text
    first.add(sha(1), "Super Metroid", "snes")
    first.save()
    first.leave()
    assert len(index()) == 1


def test_a_hash_added_while_romarr_stops_is_in_the_file(index, tmp_path):
    first = index()
    first.load()
    first._file.database.stopping = True
    first.leave()
    first.add("ab" * 20, "Super Metroid", "snes")
    first.save()
    assert "ab" * 20 in (tmp_path / "romarr-hashes.json").read_text(encoding="utf-8")


def test_a_damaged_index_file_does_not_empty_the_table(index, tmp_path):
    first = index()
    first.add(sha(1), "Super Metroid", "snes")
    first.save()
    first.leave()
    first.path.write_text("{", encoding="utf-8")
    later(first.path)
    assert len(index()) == 1


def test_an_index_file_that_may_not_be_read_is_left_alone(index, tmp_path, monkeypatch, caplog):
    path = tmp_path / "romarr-hashes.json"
    path.write_text('{"entries": [{"sha1": "aa", "name": "Super Metroid"}]}', encoding="utf-8")
    opened = Path.open

    def refuse(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "Permission denied")
        return opened(self, *args, **kwargs)
    monkeypatch.setattr(Path, "open", refuse)
    first = index()
    first.add(sha(1), "Mega Man X", "snes")
    first.save()
    first.leave()
    monkeypatch.undo()
    assert "left as it is" in caplog.text
    assert "Super Metroid" in path.read_text(encoding="utf-8")


def later(path: Path) -> None:
    """As if something changed the file after the last stop."""
    import os
    os.utime(path, (time.time() + 5,) * 2)


def test_index_changes_from_many_threads_all_arrive(index):
    first = index()

    def add(n):
        for i in range(10):
            first.add(sha(n * 100 + i), f"Game {n} {i}", f"p{n}")
            first.save(strict=True)
    in_threads(add)
    assert len(index()) == 80
    assert index().entries() == first.entries()


def in_threads(work, count: int = 8) -> None:
    failed = []

    def run(n):
        try:
            work(n)
        except Exception as err:  # noqa: BLE001 - reported below
            failed.append(err)
    threads = [threading.Thread(target=run, args=(n,)) for n in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert failed == []


# -- reconcile-hashes.json --------------------------------------------------------

HASH = ({"sha1": "a" * 40, "size": 5},)


@pytest.fixture
def table(database, tmp_path):
    made = ReconcileHashes(database, tmp_path / "reconcile-hashes.json")
    made.move_in()
    return made


def walk(table, files: dict[str, int], folder="/library/snes", archive=False) -> list[str]:
    """Walk through a folder of files with these sizes; the ones that had to be read."""
    read = []
    one = table.walk(Path(folder), archive=archive)
    for path in one.files(Path(folder, name) for name in files):
        key = (str(path), archive, files[path.name], 10**18 + 1, 10**18 + 2)
        if one.get(key) is None:
            read.append(path.name)
            one.put(key, HASH)
    return read


def stored(database) -> list[str]:
    """The files with a row, with `/` in their paths on Windows too."""
    return sorted(row[0].replace("\\", "/") for row in database.query(
        lambda tx: tx.rows(f'SELECT "file" FROM "{RECONCILE.name}"')))


def test_only_changed_files_are_read_again(table, monkeypatch):
    monkeypatch.setattr(reconcile_hashes, "BATCH", 3)
    files = {f"{n}.sfc": n for n in range(10)} | {"x" * 400: 1, "odd\udcff.sfc": 1}
    assert walk(table, files) == list(files)
    assert walk(table, files) == []
    assert walk(table, files | {"4.sfc": 40, "new.sfc": 1}) == ["4.sfc", "new.sfc"]
    assert walk(table, files, archive=True) == list(files), "the archive itself has other hashes"


def test_rows_of_files_that_are_gone_are_deleted(table, database, written):
    walk(table, {"a": 1, "b": 1, "c": 1})
    walk(table, {"a": 1}, folder="/library/gba")
    written.clear()
    walk(table, {"a": 1, "c": 1})
    assert stored(database) == ["/library/gba/a", "/library/snes/a", "/library/snes/c"]
    assert written == []


def test_an_empty_folder_keeps_its_rows(table, database):
    """A share that is not mounted looks like one, and reading it all again takes hours."""
    walk(table, {"a": 1})
    walk(table, {})
    assert stored(database) == ["/library/snes/a"]


def test_an_outage_stops_the_walk(table, database, monkeypatch):
    walk(table, {"a": 1})
    with Outage(database, monkeypatch), pytest.raises(TablesUnavailable) as raised:
        walk(table, {"a": 1})
    assert "hunter2" not in str(raised.value)


def rows_of_file(count: int) -> list:
    return [[[str(Path(f"/library/snes/{n}")), False, n, 10**18 + 1, 10**18 + 2], [{"sha1": sha(n)}]]
            for n in range(count)]


def test_reconcile_hashes_move_in_and_back(database, tmp_path):
    path = tmp_path / "reconcile-hashes.json"
    good = rows_of_file(1200)
    path.write_text(json.dumps([*good, "damaged", [["/x"], []], [[1, 2, "x", 4, 5], []],
                                [["/y", False, 1, 1, 1], ["no"]]]), encoding="utf-8")
    table = ReconcileHashes(database, path)
    table.move_in()
    files = {str(n): n for n in range(1200)}
    assert walk(table, files) == []
    assert walk(table, {"1": 1}) == [] and stored(database) == ["/library/snes/1"], \
        "the walk before gave the rows their folder"
    walk(table, files)
    table.leave()
    left = json.loads(path.read_text(encoding="utf-8"))
    assert sorted(row[0] for row in left) == sorted(row[0] for row in good)


def test_the_file_adds_to_the_rows_there_are(database, tmp_path):
    path = tmp_path / "reconcile-hashes.json"
    table = ReconcileHashes(database, path)
    table.move_in()
    walk(table, {"a": 1, "b": 1})
    table.leave()
    path.write_text(json.dumps(rows_of_file(1)), encoding="utf-8")
    later(path)
    again = ReconcileHashes(database, path)
    again.move_in()
    assert stored(database) == ["/library/snes/0", "/library/snes/a", "/library/snes/b"]


def test_the_file_gets_no_more_than_an_older_version_reads(table, monkeypatch):
    monkeypatch.setattr(reconcile_hashes, "FILE_LIMIT", 4)
    walk(table, {str(n): n for n in range(9)})
    table.leave()
    assert len(json.loads(table.file.path.read_text(encoding="utf-8"))) == 4


def test_an_archive_with_very_many_members_is_read_each_time(table, monkeypatch):
    monkeypatch.setattr(reconcile_hashes, "MOST_MEMBERS", 0)
    assert walk(table, {"a": 1}) == ["a"] == walk(table, {"a": 1})


def test_a_damaged_reconcile_file_is_read_as_nothing(database, tmp_path, caplog):
    path = tmp_path / "reconcile-hashes.json"
    path.write_text("[[", encoding="utf-8")
    table = ReconcileHashes(database, path)
    table.move_in()
    assert "damaged" in caplog.text
    assert walk(table, {"a": 1}) == ["a"] and walk(table, {"a": 1}) == []


def test_walks_through_one_folder_at_once(table, monkeypatch):
    monkeypatch.setattr(reconcile_hashes, "BATCH", 7)
    files = {str(n): n for n in range(60)}
    in_threads(lambda n: walk(table, dict(random.Random(n).sample(list(files.items()), 60))), 4)
    assert walk(table, files) == []


def test_the_folder_index_is_used(table, database):
    """An index nothing uses only slows every write down."""
    walk(table, {str(n): n for n in range(300)})
    walk(table, {str(n): n for n in range(300)}, folder="/library/gba")
    kind = database.url.kind
    asked = []

    class Recorder:
        def __init__(self, tx):
            self.tx = tx

        def __getattr__(self, name):
            return getattr(self.tx, name)

        def one(self, sql, values=()):
            asked.append((sql, values))
            return self.tx.one(sql, values)

        def rows(self, sql, values=()):
            asked.append((sql, values))
            return self.tx.rows(sql, values)

    query, run = database.query, database.run
    database.query = lambda work: query(lambda tx: work(Recorder(tx)))
    database.run = lambda work: run(lambda tx: work(Recorder(tx)))
    try:
        walk(table, {"1": 1})
    finally:
        del database.query, database.run

    def plan(tx, sql, values):
        if kind == "postgresql":
            tx.execute("SET LOCAL enable_seqscan = off")
        return str(tx.rows(("EXPLAIN QUERY PLAN " if kind == "sqlite" else "EXPLAIN ") + sql, values))

    by_folder = [one for one in asked if '"folder" = ?' in one[0]]
    assert len(by_folder) == 2, "the count and the list of files"
    plans = database.query(lambda tx: [plan(tx, *one) for one in by_folder])
    assert all("ix_romarr_reconcile_hashes_folder" in text for text in plans), plans
    by_file = next(one for one in asked if '"file" IN' in one[0])
    text = database.query(lambda tx: plan(tx, *by_file)).lower()
    assert "autoindex" in text or "pkey" in text or "primary" in text, text


# -- netplay_invites.json -----------------------------------------------------------


@pytest.fixture
def invites(database, tmp_path):
    return lambda: NetplayInviteStore(tmp_path / "netplay_invites.json", database)


def test_invites_move_in_and_back(invites, tmp_path):
    path = tmp_path / "netplay_invites.json"
    plain = NetplayInviteStore(path)
    plain.create_invite(game="Super Metroid", platform="snes", host_name="Ann")
    plain.create_invite(game="Mega Man X", session_type="parsec", note="Nul\0 \ud800")
    plain._invites += [{"id": "inv_x", "created_at": "soon", "n": [1]}, {"id": "inv_x"}, {"id": 5},
                       {"game": None}, {"id": "y" * 400, "expires_at": 1e400}]
    plain._save()
    text = path.read_text(encoding="utf-8")
    first = invites()
    assert json.dumps(first._invites, sort_keys=True) == json.dumps(plain._invites, sort_keys=True)
    first.leave()
    assert json.loads(path.read_text(encoding="utf-8").replace("Infinity", "0")) == json.loads(
        text.replace("Infinity", "0"))


def test_a_new_invite_writes_one_row_and_comes_first(invites, written):
    first = invites()
    for n in range(5):
        first.create_invite(game=f"Game {n}")
    written.clear()
    made = first.create_invite(game="Super Metroid")
    first.rsvp(made["token"], player_name="Ben", by_token=True)
    assert written == [(INVITES.name, made["id"])] * 2
    assert [one["game"] for one in invites().list_invites()] == [
        "Super Metroid", *(f"Game {n}" for n in reversed(range(5)))]
    assert first.delete_invite(made["id"]) and invites().get_by_token(made["token"]) is None


def test_the_oldest_invites_go_when_there_are_too_many(invites):
    first = invites()
    for n in range(203):
        first.create_invite(game=f"Game {n}")
    again = invites().list_invites()
    assert len(again) == 200 and again[0]["game"] == "Game 202"


def test_a_damaged_invites_file_is_not_written_over(invites, tmp_path, caplog):
    path = tmp_path / "netplay_invites.json"
    path.write_text('[{"id": ', encoding="utf-8")
    first = invites()
    assert "damaged" in caplog.text
    for ask in (first.list_invites, lambda: first.create_invite(game="Super Metroid"),
                lambda: first.get_by_token("t"), lambda: first.delete_invite("i"),
                lambda: first.update_status("i", "closed"),
                lambda: first.rsvp("i", player_name="Ben")):
        with pytest.raises(OSError, match="damaged"):
            ask()
    first.leave()
    assert path.read_text(encoding="utf-8") == '[{"id": '
    path.rename(tmp_path / "aside")
    assert first.list_invites() == [], "no restart is needed once it is out of the way"


def test_invites_during_an_outage(invites, database, monkeypatch, caplog):
    first = invites()
    first.create_invite(game="Super Metroid")
    with Outage(database, monkeypatch):
        assert len(first.list_invites()) == 1, "what is in memory can still be read"
        with pytest.raises(OSError):
            first.create_invite(game="Mega Man X")
        second = invites()
        with pytest.raises(OSError):
            second.list_invites()
    assert "hunter2" not in caplog.text
    assert [one["game"] for one in second.list_invites()] == ["Super Metroid"]
    first.leave()
    assert "Mega Man X" in first.path.read_text(encoding="utf-8"), "a stop saves what is in memory"


def test_an_invite_whose_answer_was_lost_is_there_once(invites, database, monkeypatch):
    first = invites()
    first.create_invite(game="Super Metroid")
    answer_lost(database, monkeypatch)
    with pytest.raises(OSError):
        first.create_invite(game="Mega Man X")
    first.create_invite(game="Space Hunter")
    assert [one["game"] for one in invites().list_invites()] == ["Space Hunter", "Mega Man X",
                                                               "Super Metroid"]


# -- save-sync/ledger.json ------------------------------------------------------------

AGREED = {"romm:1": {"saves/a.srm": {"sha256": "a" * 64, "version": "7"},
                     "saves/" + "b" * 300: {"sha256": "", "version": None, "x": [1]}},
          "peer:2": {"saves/a.srm": {"remote": "r", "file": 5}, "nul\0": {}, "bare": "text"},
          "wrong": [1, 2], "peer:2 saves/a.srm": {"": {"sha256": "c"}}}


@pytest.fixture
def ledger(database, tmp_path):
    """Open the ledger as the first pass after a start does."""
    path = tmp_path / "save-sync" / "ledger.json"
    path.parent.mkdir()

    def _open() -> Ledger:
        return Ledger(path, ledger_shelf(database, path))
    return _open


def test_the_ledger_moves_in_and_back(ledger, tmp_path):
    path = tmp_path / "save-sync" / "ledger.json"
    path.write_text(json.dumps(AGREED), encoding="utf-8")
    first = ledger()
    assert first.data == AGREED
    first.for_remote("folder:3")["states/b.state"] = {"sha256": "d", "version": "d"}
    first.save()
    assert ledger().data == first.data
    first._shelf.leave()
    assert Ledger(path).data == first.data
    assert path.read_bytes() == json.dumps(first.data, indent=1, sort_keys=True).encode()


def test_a_pass_writes_the_saves_that_changed(ledger, written):
    first = ledger()
    for remote in ("a", "b"):
        for n in range(20):
            first.for_remote(remote)[f"saves/{n}"] = {"sha256": sha(n), "version": "1"}
    first.save()
    written.clear()
    first.for_remote("a")["saves/new"] = {"sha256": "x", "version": "1"}
    first.for_remote("b")["saves/3"] = {"sha256": "y", "version": "2"}
    first.save()
    assert written == [(SAVE_SYNC.name, "a saves/new"), (SAVE_SYNC.name, "b saves/3")]
    assert ledger().data == first.data


def test_a_ledger_that_cannot_be_read_stops_the_pass(ledger, database, monkeypatch, tmp_path):
    path = tmp_path / "save-sync" / "ledger.json"
    for text in ("[]", '{"a": '):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(OSError, match="damaged"):
            ledger()
        assert path.read_text(encoding="utf-8") == text
    path.unlink()
    first = ledger()
    first.for_remote("a")["saves/a"] = {"sha256": "x"}
    with Outage(database, monkeypatch):
        with pytest.raises(OSError) as raised:
            first.save()
        with pytest.raises(OSError):
            ledger()
    assert "hunter2" not in str(raised.value)
    first.save()
    assert ledger().data == {"a": {"saves/a": {"sha256": "x"}}}


# -- export -----------------------------------------------------------------------------


def test_nothing_is_exported_that_was_never_in_the_database(database):
    assert list(exported(database)) == []


def test_the_export_is_what_a_stop_writes(index, invites, ledger, table, database, tmp_path, caplog):
    caplog.set_level(logging.ERROR)
    first = index()
    first.add(sha(1), "Super Metroid", "snes")
    first.save()
    invites().create_invite(game="Super Metroid")
    agreed = ledger()
    agreed.for_remote("a")["saves/a"] = {"sha256": "x"}
    agreed.save()
    walk(table, {"a": 1})
    found = dict(exported(database))
    assert sorted(found) == ["netplay_invites.json", "reconcile-hashes.json", "romarr-hashes.json",
                             "save-sync/ledger.json"]
    for one in (first, invites(), agreed._shelf, table):
        one.leave()
    for name, text in found.items():
        assert (tmp_path / name).read_text(encoding="utf-8") == text
