"""Soundtrack records and account requests: in a file, in tables, and moved between the two."""

from __future__ import annotations

import contextlib
import json
import os
import random
import sqlite3
import threading
import time

import pytest

from romarr import account_roles, moved_sqlite, soundtrack_records
from romarr.account_roles import Inbox
from romarr.moved_files import TablesUnavailable
from romarr.soundtrack_records import JOURNAL, LibraryFiles, SoundtrackRecords
from romarr.state_db import DatabaseTakenOver, StateDatabase, Transaction
from romarr.state_tables import write_files
from romarr.store import Store
from romarr.tables import key_for
from tests._databases import connect, database_url, has_mode  # noqa: F401 - a fixture

TABLES = (*soundtrack_records.TABLES, *account_roles.TABLES)
HOUR = 3600


class Lab:
    """ROMarr processes, one after the other, on one folder and one database."""

    def __init__(self, folder, url):
        self.folder = folder
        self.url = url
        self.database = None
        self.opened = []

    def start(self) -> StateDatabase:
        """The next process; it takes the database over."""
        self.database = connect(self.url)
        self.database.claim()
        self.database.run(lambda tx: [table.create(tx) for table in TABLES])
        self.opened.append(self.database)
        return self.database

    def records(self, name="romarr-soundtracks-a.db", *, start=True) -> SoundtrackRecords:
        if start or self.database is None:
            self.start()
        return SoundtrackRecords(self.folder / name, self.database)

    def inbox(self) -> Inbox:
        return Inbox(self.folder / "romarr.json.account-requests.sqlite3", self.start())


@pytest.fixture
def lab(tmp_path, database_url):  # noqa: F811
    made = Lab(tmp_path / "config", database_url)
    made.folder.mkdir()
    yield made
    for database in made.opened:
        database.close()


@pytest.fixture(params=["file", "tables"])
def inbox(request, lab):
    """An inbox in either place: both must keep the same promises."""
    return (Inbox(lab.folder / "romarr.json.account-requests.sqlite3") if request.param == "file"
            else lab.inbox())


@pytest.fixture(params=["file", "tables"])
def records(request, lab):
    """Soundtrack records in either place."""
    return (SoundtrackRecords(lab.folder / "romarr-soundtracks-a.db") if request.param == "file"
            else lab.records())


def dump(path) -> dict:
    """Everything in a SQLite file, as SQLite stores it."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.text_factory = bytes
        names = [row[0].decode() for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite%'")]
        out = {}
        for name in names:
            found = con.execute(f'SELECT * FROM "{name}"')
            columns = [column[0] for column in found.description]
            out[name] = sorted((dict(zip(columns, row, strict=True)) for row in found), key=repr)
        return out


def age(path, seconds: float) -> None:
    """Make a file look as if it was changed so long ago; negative for the future."""
    when = time.time() - seconds
    os.utime(path, (when, when))


def at_once(*jobs) -> list:
    """Run every job in its own thread, all released together; what each returned or raised."""
    results, gate = [None] * len(jobs), threading.Barrier(len(jobs))

    def go(at, job):
        gate.wait()
        try:
            results[at] = job()
        except Exception as err:  # noqa: BLE001 - the test looks at it
            results[at] = err
    threads = [threading.Thread(target=go, args=pair) for pair in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def filled(records: SoundtrackRecords) -> SoundtrackRecords:
    """Some of everything, through the methods the service uses."""
    records._set_sound("42", status="found", cands=json.dumps([{"id": "x", "title": "Space Hunter ♪"}]))
    records._set_sound("42", status="downloaded", files=2, provider="zophar", title="Space Hunter",
                       chosen=json.dumps({"provider": "zophar", "id": "/music/x"}), note="2 new files")
    records._own_track("42", "romm://42/7/a.mp3", "a.mp3", ("ab" * 32, 10))
    records._own_track("42", "romm://42/8/b.mp3", "b.mp3", ("cd" * 32, 2**40))
    records._add_pending([("42", "c.mp3", "ef" * 32, 12)])
    records._add_merge("43", "42", "Mega Man X", "Space Hunter", {"a.mp3": "ab" * 32})
    records._save_dup_scan([{"id": "g", "games": [{"id": "42"}, {"id": "43"}]}])
    records.add_watch("42", "romarr-tag", "Space Hunter OST", client_id="qbit")
    return records


def content(records: SoundtrackRecords) -> dict:
    """Everything the records hold, as rows of the file."""
    return records._records.query(lambda rows: {
        of.name: sorted(rows.find(of), key=repr) for of in soundtrack_records.FILE_TABLES})


# -- the same behaviour in both places -------------------------------------------


def test_soundtrack_records_behave_the_same(records):
    filled(records)
    assert records._sound("42")["note"] == "2 new files" and records._sound("42")["files"] == 2
    assert json.loads(records._sound("42")["cands"])[0]["title"] == "Space Hunter ♪"
    assert records._sound("99") is None
    assert [row["path"] for row in records._journal("42")] == ["romm://42/7/a.mp3", "romm://42/8/b.mp3"]
    records._own_track("42", "romm://42/7/a.mp3", "a.mp3", ("ab" * 32, 10))
    assert records._journal_count("42") == 2, "journaling a track again must not add it twice"
    assert records._pending_count("42") == 1
    records._own_track("42", "romm://42/9/c.mp3", "c.mp3", ("ef" * 32, 12))
    assert records._pending_count("42") == 0 and records._journal_count("42") == 3
    records._mark_undone(records._journal("42")[0]["id"])
    assert [row["id"] for row in records._journal("42")] == [2, 3]
    assert records.held_elsewhere("43", "zophar", "/music/x") == ["Space Hunter"]
    assert records.held_elsewhere("42", "zophar", "/music/x") == []
    assert records.held_elsewhere("43", "zophar", "/music/y") == []
    with pytest.raises(ValueError):
        records._set_sound("42", ts=1.0)


def test_merges_behave_the_same(records):
    filled(records)
    assert records._merges() == [], "one that is still under way cannot be undone yet"
    records._own_track("43", "romm://43/5/a.mp3", "a.mp3", ("ab" * 32, 10))
    records._own_track("43", "romm://43/6/b.mp3", "b.mp3", ("cd" * 32, 10))
    records._finish_merge(1, "43", ["5"], "partial", None)
    assert [(m["id"], m["state"]) for m in records._merges()] == [(1, "partial")]
    assert [row["path"] for row in records._journal("43")] == ["romm://43/6/b.mp3"]
    records._finish_merge(1, "43", ["6"], "merged", "kept on Space Hunter")
    assert records._sound("43")["status"] == "merged" and records._journal("43") == []
    second = records._add_merge("43", "42", "Mega Man X", "Space Hunter", {"b.mp3": "x"})
    records._finish_merge(second, "43", [], "merged", "again")
    assert second == 2 and records._merge_of("43")["id"] == 2
    records._unmerged(2)
    assert records._merge_of("43")["id"] == 1 and records._merged_ids() == {"43"}
    records._prune_dup_groups({"43"})
    assert json.loads(records._dup_scan()["groups"]) == []


def test_watches_behave_the_same(records):
    first = records.add_watch("42", "t1", "One", client_id="a")
    second = records.add_watch("42", "t2", "Two", client_id="a")
    other = records.add_watch("43", "t3", "Three")
    assert [w["id"] for w in records.active_watches()] == [second, other]
    assert not records._set_watch(first, state="importing"), "it was replaced"
    assert records._set_watch(second, state="failed", message="No audio", pct=1)
    assert records.watch_for("42")["id"] == second
    third = records.add_watch("42", "t4", "Four")
    records._set_watch(second, seen=1.5)
    assert records.watch_for("42")["id"] == third
    records.cancel_watch("42")
    assert records.watch_for("42")["state"] == "cancelled"
    assert [w["id"] for w in records.active_watches()] == [other]
    assert records.watch_for("44") is None and not records._set_watch(99, pct=1.0)


def test_the_inbox_behaves_the_same(inbox):
    one = inbox.add("alice", "Super Metroid", "snes")
    two = inbox.add("alice", "Super Metroid", "gba")
    three = inbox.add("bob", "Super Metroid", "snes")
    assert one and two and three and inbox.add("alice", "Super Metroid", "snes") is None
    assert inbox.list("alice") == [two, one] and inbox.list("nobody") == []
    assert inbox.review(one["id"], "approved", "owner") == "saved"
    assert inbox.review(one["id"], "declined", "other") == "reviewed"
    assert inbox.review("0" * 32, "approved", "owner") == "missing"
    assert inbox.list("alice") == [two, {**one, "status": "approved"}]
    listed = {row["id"]: row for row in inbox.list(None)}
    assert listed[one["id"]]["reviewer"] == "owner" and listed[one["id"]]["reviewed_at"]
    assert listed[three["id"]] == {**three, "username": "bob", "reviewer": None, "reviewed_at": None}
    assert inbox.remove(one["id"]) and not inbox.remove(one["id"])
    left = inbox._inbox.query(lambda rows: rows.count(account_roles.REVIEWS))
    assert left == 0, "a review goes with its request"


def test_keys_behave_the_same(inbox, monkeypatch):
    key = inbox.create_key("alice", "member", "p1")
    assert inbox.key_account(key["key"], "p1") == ("member", "alice")
    assert inbox.key_account(key["key"], "p2") == inbox.key_account("other", "p1") == ("", "")
    assert inbox.keys("alice", "p1") == [{"id": key["id"], "expires_at": key["expires_at"]}]
    assert inbox.keys(None, "p1") == [{"id": key["id"], "expires_at": key["expires_at"],
                                       "username": "alice", "role": "member"}]
    assert not inbox.revoke_key(key["id"], "bob") and inbox.keys("bob", "p1") == []
    assert inbox.revoke_key(key["id"], "alice") and inbox.key_account(key["key"], "p1") == ("", "")
    kept = inbox.create_key("alice", "member", "p1")
    for role, policy in (("request-only", "p1"), ("member", "p0")):
        inbox.create_key("alice", role, policy)
    other = inbox.create_key("bob", "request-only", "p0")
    inbox.remove_outdated_keys("alice", "member", "p1")
    assert [row["id"] for row in inbox.keys("alice", "p1")] == [kept["id"]]
    assert inbox.key_account(other["key"], "p0") == ("request-only", "bob")
    assert inbox.revoke_key(other["id"], None)
    later = kept["expires_at"]
    monkeypatch.setattr(account_roles.time, "time", lambda: later)
    assert inbox.key_account(kept["key"], "p1") == ("", ""), "it expires on the second"
    assert inbox.create_key("alice", "member", "p1")
    assert inbox._inbox.query(lambda rows: rows.count(account_roles.ACCOUNT_KEYS)) == 1


@pytest.mark.parametrize("name, close", [("a" * 256, "a" * 255), ("Bob", "bob"), ("é", "e"), ("b", "b ")],
                         ids=["long", "case", "accent", "space"])
def test_accounts_whose_names_are_alike_are_kept_apart(inbox, name, close):
    mine = inbox.add(name, "Super Metroid", "snes")
    assert inbox.add(name, "Super Metroid", "snes") is None
    theirs = inbox.add(close, "Super Metroid", "snes")
    assert inbox.list(name) == [mine] and inbox.list(close) == [theirs]
    key = inbox.create_key(name, "member", "p")
    assert not inbox.revoke_key(key["id"], close) and inbox.keys(close, "p") == []
    assert inbox.key_account(key["key"], "p") == ("member", name)
    assert inbox.list(None)[1]["username"] == name


# -- many threads at once -----------------------------------------------------------


def test_the_request_limits_hold_when_requests_race(inbox, monkeypatch):
    monkeypatch.setattr(Inbox, "MAX_PER_ACCOUNT", 5)
    monkeypatch.setattr(Inbox, "MAX_REQUESTS", 12)
    names = ["alice", "bob", "carol", "dave"] * 6
    results = at_once(*(lambda name=name, n=n: inbox.add(name, f"Game {n}", "snes")
                        for n, name in enumerate(names)))
    assert not [r for r in results if isinstance(r, Exception)]
    assert len([r for r in results if r]) == 12 == len(inbox.list(None))
    assert max(len(inbox.list(name)) for name in names) <= 5


def test_one_accounts_limit_holds_when_its_requests_race(inbox, monkeypatch):
    monkeypatch.setattr(Inbox, "MAX_PER_ACCOUNT", 5)
    results = at_once(*(lambda n=n: inbox.add("alice", f"Game {n}", "snes") for n in range(16)))
    assert len([r for r in results if r]) == 5 == len(inbox.list("alice"))


def test_the_same_request_is_filed_once_when_it_races(inbox):
    results = at_once(*[lambda: inbox.add("alice", "Super Metroid", "snes")] * 12)
    assert len([r for r in results if r]) == 1 == len(inbox.list("alice"))
    assert results.count(None) == 11


def test_the_key_limit_holds_when_keys_are_made_at_once(inbox):
    results = at_once(*[lambda: inbox.create_key("alice", "member", "p")] * 16)
    made = [r for r in results if r]
    assert len(made) == 5 == len(inbox.keys("alice", "p")) and results.count(None) == 11
    assert len({key["key"] for key in made}) == 5


def test_the_first_reviewer_wins_when_reviews_race(inbox):
    for title in ("Super Metroid", "Mega Man X", "Space Hunter"):
        item = inbox.add("alice", title, "snes")
        results = at_once(*(lambda n=n, id_=item["id"]: inbox.review(id_, ("approved", "declined")[n % 2], f"r{n}")
                            for n in range(10)))
        assert sorted(results) == ["reviewed"] * 9 + ["saved"]
        winner = results.index("saved")
        row = next(row for row in inbox.list(None) if row["id"] == item["id"])
        assert (row["reviewer"], row["status"]) == (f"r{winner}", ("approved", "declined")[winner % 2])


def test_a_review_never_outlives_a_request_that_is_deleted_meanwhile(inbox):
    for n in range(8):
        id_ = inbox.add("alice", f"Game {n}", "snes")["id"]
        results = at_once(*(lambda id_=id_, status=status: inbox.review(id_, status, "r") if status
                            else inbox.remove(id_) for status in ("approved", "", "declined", "")))
        assert sorted((results[1], results[3])) == [False, True]
        assert (results[0], results[2]).count("saved") <= 1
    assert inbox._inbox.query(lambda rows: rows.count(account_roles.REVIEWS)) == 0


def test_a_key_revoked_while_others_are_made_stays_revoked(inbox):
    key = inbox.create_key("alice", "member", "old")
    at_once(lambda: inbox.remove_outdated_keys("alice", "member", "new"),
            *[lambda: inbox.create_key("alice", "member", "new")] * 6)
    assert inbox.key_account(key["key"], "old") == ("", "")
    assert len(inbox.keys("alice", "new")) == 5


def test_two_keys_can_never_share_a_digest(lab):
    """The database refuses it itself, whatever the code did."""
    inbox = lab.inbox()
    row = {"digest": "d" * 64, "username": "alice", "role": "member", "policy": "p", "expires_at": 1}
    inbox._inbox.run(lambda rows: rows.add(account_roles.ACCOUNT_KEYS, {**row, "id": "1"}))
    with pytest.raises(Exception, match="(?i)unique|integrity"):
        inbox._inbox.run(lambda rows: rows.add(account_roles.ACCOUNT_KEYS, {**row, "id": "2", "role": "admin"}))
    with pytest.raises(Exception, match="(?i)unique|integrity"):
        inbox._inbox.run(lambda rows: rows.add(account_roles.ACCOUNT_KEYS, {**row, "id": "1", "digest": "e"}))


def test_every_upload_is_journaled_once_when_they_race(records):
    jobs = [lambda n=n: records._own_track("42", f"romm://42/{n % 10}/t.mp3", "t.mp3", ("ab", 1))
            for n in range(20)]
    jobs += [lambda n=n: records._own_track(str(n), f"romm://{n}/1/t.mp3", "t.mp3", ("ab", 1))
             for n in range(5)]
    assert not [r for r in at_once(*jobs) if r]
    assert sorted(row["path"] for row in records._journal("42")) == [
        f"romm://42/{n}/t.mp3" for n in range(10)]
    ids = [row["id"] for key in ("42", *"01234") for row in records._journal(key)]
    assert sorted(ids) == list(range(1, 16)), "every id once, and no gaps"


def test_merges_recorded_at_once_each_have_their_own_id(records):
    ids = at_once(*(lambda n=n: records._add_merge(str(n), "1", "", "", {}) for n in range(12)))
    assert sorted(ids) == list(range(1, 13))


def test_a_game_has_one_live_watch_when_grabs_race(records):
    ids = at_once(*(lambda n=n: records.add_watch("42", f"t{n}", "x") for n in range(12)))
    assert sorted(ids) == list(range(1, 13))
    assert [w["id"] for w in records.active_watches()] == [12]


def test_changes_to_one_game_from_many_threads_are_all_kept(records):
    fields = {"note": "n", "title": "t", "provider": "p", "files": 3, "chosen": "{}", "status": "found"}
    at_once(*(lambda name=name, value=value: records._set_sound("42", **{name: value})
              for name, value in fields.items()))
    row = records._sound("42")
    assert {name: row[name] for name in fields} == fields


# -- any history ends as it would in the file ------------------------------------------


def _random_change(rng, records) -> None:
    """One change, the same for the same random numbers, whatever `records` is."""
    game, other = str(rng.randrange(4)), str(rng.randrange(4))
    roll, number = rng.randrange(14), rng.randrange(1, 9)
    if roll == 0:
        records._set_sound(game, status=rng.choice(["found", "downloaded"]), note=rng.choice(["", None, "é\0"]),
                           chosen=json.dumps({"provider": "p", "id": other}))
    elif roll in (1, 2, 3):
        records._own_track(game, f"romm://{game}/{number}/t{number}.mp3", f"t{number}.mp3", ("ab", number))
    elif roll == 4:
        records._mark_undone(number)
    elif roll == 5:
        records._add_pending([(game, f"t{number}.mp3", "cd", number), (game, "T" * 300, "ef", number)])
    elif roll == 6:
        records._add_merge(game, other, "x", "y", {"a": "b"})
    elif roll == 7:
        records._finish_merge(number, game, [str(n) for n in range(number)],
                              rng.choice(["merged", "partial"]), "kept")
    elif roll == 8:
        records._unmerged(number)
    elif roll == 9:
        records.add_watch(game, f"tag{number}", "Space Hunter", client_id=other)
    elif roll == 10:
        records._set_watch(number, state=rng.choice(["importing", "failed", "added"]), pct=number / 8)
    elif roll == 11:
        records.cancel_watch(game)
    elif roll == 12:
        records._save_dup_scan([{"id": other, "games": [{"id": game}, {"id": "9"}]}])
    else:
        records._prune_dup_groups({other})


def _without_times(records) -> dict:
    return {name: sorted(({column: value for column, value in row.items()
                           if column not in ("ts", "added", "updated", "seen")} for row in rows), key=repr)
            for name, rows in content(records).items()}


@pytest.mark.parametrize("seed", range(6))
def test_failures_stops_and_older_versions_lose_nothing(lab, tmp_path, monkeypatch, seed):
    """Against a plain file: outages, lost answers, `kill -9`, hand-backs and downgrades."""
    model = SoundtrackRecords(tmp_path / "model.db")
    records = lab.records()
    rng, clock = random.Random(seed), time.time()
    for step in range(60):
        fault, change = rng.randrange(12), rng.randrange(2**32)
        database, run = lab.database, lab.database.run
        if fault == 0:      # the change does not reach the database
            with monkeypatch.context() as patch, pytest.raises(ConnectionError):
                patch.setattr(database, "run", _away)
                records._set_sound("1", note="never arrives")
        elif fault == 1:    # it does, but the answer is lost
            records._journal_count("1")
            with monkeypatch.context() as patch, contextlib.suppress(ConnectionError):
                patch.setattr(database, "run", lambda work, run=run: (run(work), _away()))
                _random_change(random.Random(change), records)
            _random_change(random.Random(change), model)
        elif fault == 2:    # killed, and started again
            records = lab.records()
            model = SoundtrackRecords(model.db_path)
        elif fault == 3:    # a newer one takes over, saves, and gives the database back
            newer = connect(lab.url)
            newer.claim()
            _random_change(random.Random(change), SoundtrackRecords(records.db_path, newer))
            StateDatabase.start_failed()
            newer.close()
            model = SoundtrackRecords(model.db_path)
            _random_change(random.Random(change), model)
        elif fault == 4:    # stopped, an older version used, and updated again
            records.leave()
            _random_change(random.Random(change), SoundtrackRecords(records.db_path))
            clock += 1000
            os.utime(records.db_path, (clock, clock))
            records = lab.records()
            _random_change(random.Random(change), SoundtrackRecords(model.db_path))
            model = SoundtrackRecords(model.db_path)
        else:
            _random_change(random.Random(change), records)
            _random_change(random.Random(change), model)
        assert _without_times(records) == _without_times(model), (step, fault)
    records.leave()
    if records.db_path.exists():
        assert _without_times(SoundtrackRecords(records.db_path)) == _without_times(
            SoundtrackRecords(model.db_path))


def _away(*_):
    raise ConnectionError("the database is away")


# -- moving in and out ----------------------------------------------------------------

LATIN = b"caf\xe9"      # not UTF-8


def hostile(path) -> None:
    """A file with values no code of ours writes, in every table."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        def add(table, *rows):
            for row in rows:
                marks = ", ".join("CAST(? AS TEXT)" if value == LATIN else "?" for value in row)
                con.execute(f"INSERT INTO {table} VALUES ({marks})", row)
        add("sound", ("nul\0", "s" * 300, "[", b"\x00\xff", "x", 1, 2.5, None, "late", None),
            (None, None, None, None, None, None, None, None, None, None),
            (None, "again", None, None, None, None, None, None, None, None),
            (" 1", "found", "", None, 0, None, None, LATIN, float("inf"), "é" * 5000),
            ("1", "found", None, None, 2**62, None, None, "\U0001f3b5", 1e308, "~bytes"),
            ("1 ", "found", None, None, -1, None, None, "", 5e-324, '{"~bytes": "00"}'),
            ("k" * 4000, "found", None, None, 0, None, None, "", 0.1, ""))
        add("journal", (7, "1", "romm://1/2/a.mp3", 5, 1.5, 0, None),
            (2**62, None, LATIN, "big", "then", "maybe", b"\x01"), (-4, "1", "", None, None, None, None))
        add("merges", (3, "1", "2", None, "\0", "not json", 1700000000.123456, "merged"))
        add("pending", ("1", "n" * 900, "x", 1, 1.0), ("1", "N" * 900, "x", 1, 1.0), (None, None, None, None, None),
            ("1", "t ", "x", 1, 1.0), ("1", "t", "x", 1, 1.0))
        add("dup_scan", (1, 1.25, json.dumps([{"half": "\ud800"}])))
        add("watch", (9, "1", "tag", "r" * 70000, "downloading", None, "50%", 1.0, None, 3.0, None))
        con.commit()


def test_a_soundtrack_file_moves_in_and_out_unchanged(lab):
    path = lab.folder / "romarr-soundtracks-a.db"
    SoundtrackRecords(path)
    hostile(path)
    age(path, HOUR)
    before, raw = dump(path), path.read_bytes()
    records = lab.records()
    assert records._journal_count("1") == 1
    assert path.read_bytes() == raw, "the file is left as it was"
    os.chmod(path, 0o640)
    path.write_bytes(b"")
    age(path, HOUR)
    records.leave()
    assert dump(path) == before
    assert has_mode(path, 0o640)
    assert SoundtrackRecords(path).active_watches()[0]["id"] == 9


def test_an_inbox_file_moves_in_and_out_unchanged(lab):
    path = lab.folder / "romarr.json.account-requests.sqlite3"
    old = Inbox(path)
    item = old.add("alice", "Super Metroid", "snes")
    old.review(item["id"], "approved", "owner")
    key = old.create_key("alice", "member", "p")
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute("INSERT INTO account_requests VALUES (?, ?, ?, ?, ?)",
                    ("x" * 300, "u" * 300, "t\0", b"\x00", "yesterday"))
        con.execute("INSERT INTO account_request_reviews VALUES (?, ?, ?, ?)", ("gone", "s", LATIN, "?"))
        con.execute("INSERT INTO account_keys VALUES (?, ?, ?, ?, ?, ?)",
                    ("k", b"\x01", "alice ", "r" * 300, "", "never"))
        con.commit()
    before = dump(path)
    inbox = lab.inbox()
    assert inbox.key_account(key["key"], "p") == ("member", "alice")
    assert inbox.list("alice") == [{**item, "status": "approved"}]
    path.unlink()
    inbox.leave()
    assert dump(path) == before
    assert Inbox(path).key_account(key["key"], "p") == ("member", "alice")


def test_ids_stay_the_same_and_go_on_from_there(lab):
    path = lab.folder / "romarr-soundtracks-a.db"
    old = filled(SoundtrackRecords(path))
    before = content(old)
    before["merges"][0]["state"] = "partial"
    records = lab.records()
    assert content(records) == before
    records._own_track("50", "romm://50/1/z.mp3", "z.mp3", ("ab", 1))
    assert records._journal("50")[0]["id"] == 3
    assert records._add_merge("50", "42", "", "", {}) == 2 and records.add_watch("50", "t", "r") == 2
    now = content(records)
    records.leave()
    older = SoundtrackRecords(path)
    now["merges"][1]["state"] = "partial"
    assert content(older) == now
    assert older._add_merge("51", "42", "", "", {}) == 3


def test_a_file_without_the_later_columns_and_tables_moves_in(lab):
    path = lab.folder / "romarr-soundtracks-a.db"
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute("CREATE TABLE sound(key TEXT PRIMARY KEY, status TEXT, cands TEXT, chosen TEXT, "
                    "files INT DEFAULT 0, dest TEXT, provider TEXT, note TEXT, ts REAL)")
        con.execute("CREATE TABLE journal(id INTEGER PRIMARY KEY, key TEXT, path TEXT, size INT, ts REAL, "
                    "undone INT DEFAULT 0)")
        con.execute("CREATE TABLE watch(id INTEGER PRIMARY KEY, key TEXT, tag TEXT, release TEXT, state TEXT, "
                    "message TEXT, pct REAL DEFAULT 0, added REAL, updated REAL, seen REAL)")
        con.execute("INSERT INTO sound(key, status) VALUES ('1', 'found')")
        con.execute("INSERT INTO journal(key, path) VALUES ('1', 'romm://1/2/a.mp3')")
        con.execute("INSERT INTO watch(key, tag, state) VALUES ('1', 't', 'downloading')")
        con.commit()
    raw = path.read_bytes()
    records = lab.records()
    assert records._journal("1") == [{"id": 1, "key": "1", "path": "romm://1/2/a.mp3", "size": None,
                                      "sha256": None, "ts": None, "undone": 0}]
    assert records.active_watches()[0]["client_id"] == "" and records._sound("1")["title"] is None
    assert path.read_bytes() == raw


def test_each_library_has_its_own_records(lab):
    filled(SoundtrackRecords(lab.folder / "romarr-soundtracks-a.db"))
    one = lab.records("romarr-soundtracks-a.db")
    two = lab.records("romarr-soundtracks-b.db", start=False)
    assert two._journal("42") == [] and two._sound("42") is None and two._dup_scan() is None
    two._own_track("42", "romm://42/7/a.mp3", "a.mp3", ("ab", 1))
    two._set_sound("42", note="mine")
    two._mark_undone(1)
    two._save_dup_scan([])
    assert two._journal("42") == [] and one._journal_count("42") == 2
    assert one._sound("42")["note"] == "2 new files" and json.loads(one._dup_scan()["groups"])
    one.leave()
    two.leave()
    assert dump(two.db_path)["journal"][0]["undone"] == 1
    assert len(dump(one.db_path)["journal"]) == 2


def test_records_stay_when_the_folder_moves(lab, tmp_path):
    filled(lab.records())
    lab.folder = tmp_path / "elsewhere"
    lab.folder.mkdir()
    assert lab.records()._journal_count("42") == 2


def test_a_merge_cut_short_can_be_undone_after_a_restart(lab):
    lab.records()._add_merge("43", "42", "Mega Man X", "Space Hunter", {})
    assert [m["state"] for m in lab.records()._merges()] == ["partial"]


def test_an_older_version_carries_on_and_what_it_changed_is_taken_over(lab):
    first = lab.records()
    filled(first)
    first.leave()
    older = SoundtrackRecords(first.db_path)
    assert older._journal_count("42") == 2
    older._own_track("42", "romm://42/9/c.mp3", "c.mp3", ("ab", 1))
    age(first.db_path, -5)
    again = lab.records()
    assert again._journal_count("42") == 3
    [kept] = [p for p in lab.folder.iterdir() if ".database-" in p.name]
    assert len(dump(kept)["journal"]) == 2


def test_a_file_from_before_the_last_change_is_not_taken_over(lab):
    """After `kill -9` the file is from the last orderly stop; the tables are what counts."""
    first = lab.records()
    first._own_track("42", "romm://42/7/a.mp3", "a.mp3", ("ab", 1))
    first.leave()
    first._mark_undone(1)
    again = lab.records()
    assert again._journal_count("42") == 0
    again.leave()
    assert SoundtrackRecords(first.db_path)._journal_count("42") == 0


def test_a_revoked_key_does_not_come_back_from_an_old_file(lab):
    inbox = lab.inbox()
    key = inbox.create_key("alice", "member", "p")
    inbox.leave()
    inbox.revoke_key(key["id"], None)
    assert lab.inbox().key_account(key["key"], "p") == ("", "")


def crash(path, change: str) -> None:
    """Leave `path` as a ROMarr that was killed does: the change only in the write-ahead log."""
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute(change)
    files = {end: path.with_name(path.name + end).read_bytes() for end in ("", "-wal")}
    con.close()
    for end, data in files.items():
        path.with_name(path.name + end).write_bytes(data)


def test_what_a_killed_version_left_in_its_journal_moves_in(lab):
    path = lab.folder / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(path))
    crash(path, "INSERT INTO journal(key, path) VALUES ('42', 'romm://42/9/late.mp3')")
    assert path.with_name(path.name + "-wal").stat().st_size
    assert lab.records()._journal_count("42") == 3


def test_a_journal_left_beside_the_file_does_not_damage_the_new_one(lab):
    records = lab.records()
    filled(records)
    records.leave()
    crash(records.db_path, "DELETE FROM journal")
    for end in ("", "-wal"):
        age(records.db_path.with_name(records.db_path.name + end), HOUR)
    records._own_track("42", "romm://42/9/c.mp3", "c.mp3", ("ab", 1))
    records.leave()
    assert len(dump(records.db_path)["journal"]) == 3
    [kept] = [p for p in lab.folder.iterdir() if ".replaced-" in p.name]
    assert dump(kept)["journal"] == [], "nothing is written over without a copy"


def test_a_file_that_is_in_use_is_left_alone(lab):
    path = lab.folder / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(path))
    with contextlib.closing(sqlite3.connect(path)) as other:
        other.execute("INSERT INTO journal(key, path) VALUES ('42', 'romm://42/9/c.mp3')")
        other.commit()
        records = lab.records()
        with pytest.raises(OSError, match="in use"):
            records._journal("42")
    assert records._journal_count("42") == 3


@pytest.mark.parametrize("damage", ["cut short", "not a database"])
def test_a_damaged_file_fails_every_use_and_is_not_written_over(lab, caplog, damage):
    path = lab.folder / "romarr-soundtracks-a.db"
    records = SoundtrackRecords(path)
    for n in range(300):
        records._own_track("42", f"romm://42/{n}/{'x' * 200}.mp3", "x", ("ab", 1))
    good = path.read_bytes()
    bad = good[:len(good) // 2] if damage == "cut short" else b"x" * 5000
    path.write_bytes(bad)
    records = lab.records()
    for _ in range(2):
        with pytest.raises(OSError, match="could not be moved"):
            records._journal("42")
        with pytest.raises(OSError, match="could not be moved"):
            records._own_track("42", "romm://42/900/a.mp3", "a.mp3", ("ab", 1))
    assert caplog.text.count("could not be moved into the database") == 1
    records.leave()
    assert path.read_bytes() == bad
    path.write_bytes(good)
    assert records._journal_count("42") == 300, "and works again once the file does"


def test_a_damaged_file_that_is_newer_changes_nothing(lab):
    first = lab.records()
    first._own_track("42", "romm://42/7/a.mp3", "a.mp3", ("ab", 1))
    first.leave()
    good = first.db_path.read_bytes()
    first.db_path.write_bytes(b"x" * 5000)
    age(first.db_path, -5)
    records = lab.records()
    for _ in range(2):
        with pytest.raises(OSError, match="could not be moved"):
            records._journal("42")
    assert [p.name for p in lab.folder.iterdir()] == [first.db_path.name], "no copy for each try"
    first.db_path.write_bytes(good)
    assert records._journal_count("42") == 1


def test_a_damaged_inbox_never_lets_anybody_in(lab, caplog):
    path = lab.folder / "romarr.json.account-requests.sqlite3"
    path.write_bytes(b"x" * 5000)
    inbox = lab.inbox()
    assert "could not be moved into the database" in caplog.text
    for use in (lambda: inbox.list(None), lambda: inbox.create_key("a", "member", "p")):
        with pytest.raises(OSError, match="could not be moved"):
            use()
    assert inbox.key_account("k", "p") == ("", "")
    inbox.leave()
    assert path.read_bytes() == b"x" * 5000


def test_a_copy_that_does_not_match_changes_nothing(lab, monkeypatch):
    path = lab.folder / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(path))
    raw = path.read_bytes()
    decode = moved_sqlite.FileTable.decode
    monkeypatch.setattr(moved_sqlite.FileTable, "decode", lambda self, names, row: {
        **decode(self, names, row), "ts": 0.0})
    records = lab.records()
    with pytest.raises(ValueError, match="did not give back"):
        records._journal("42")
    monkeypatch.undo()
    assert lab.database.query(lambda tx: tx.one('SELECT COUNT(*) FROM "romarr_soundtracks"'))[0] == 0
    assert path.read_bytes() == raw and records._journal_count("42") == 2


def test_a_symlink_is_refused(lab, tmp_path):
    (tmp_path / "other.db").write_bytes(b"")
    try:
        (lab.folder / "romarr-soundtracks-a.db").symlink_to(tmp_path / "other.db")
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")
    with pytest.raises(ValueError, match="regular file"):
        lab.records()._journal("42")


def test_a_file_that_turns_up_late_is_not_lost(lab, tmp_path):
    """The first start with the database, before the folder was mounted."""
    away = tmp_path / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(away))
    age(away, HOUR)
    path = lab.folder / away.name
    early = lab.records()
    assert early._journal("42") == [] and early.used()
    early.leave()
    assert not path.exists(), "nothing to write yet"
    path.write_bytes(away.read_bytes())
    age(path, HOUR)
    early.leave()
    assert lab.records()._journal_count("42") == 2


def test_a_file_that_turns_up_is_used_at_once(lab, tmp_path):
    """The share is mounted while ROMarr runs."""
    away = tmp_path / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(away))
    records = lab.records()
    assert records._journal("42") == []
    (lab.folder / away.name).write_bytes(away.read_bytes())
    assert records._journal_count("42") == 2


def test_a_late_file_that_cannot_be_read_is_tried_again(lab, tmp_path):
    away = tmp_path / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(away))
    records = lab.records()
    assert records._journal("42") == []
    path = lab.folder / away.name
    path.write_bytes(b"not a database" * 100)
    for _ in range(2):
        with pytest.raises(OSError):
            records._journal("42")
    path.write_bytes(away.read_bytes())
    assert records._journal_count("42") == 2


def test_a_late_file_that_is_not_used_stops_no_merge(lab, tmp_path):
    away = tmp_path / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(away))
    records = lab.records()
    assert records._merges() == []
    records._add_merge("43", "42", "Mega Man X", "Super Metroid", {})
    path = lab.folder / away.name
    path.write_bytes(away.read_bytes())
    age(path, HOUR)
    records._journal("42")
    [merge] = records._records.query(lambda rows: rows.find(soundtrack_records.MERGES))
    assert merge["state"] == "merging"


def test_a_change_while_romarr_stops_is_in_the_file(lab):
    """The thread that watches a soundtrack torrent may outlast the last write."""
    records = lab.records()
    records._set_sound("1", note="x")
    lab.database.stopping = True
    LibraryFiles(lab.database, lab.folder).leave()
    records._own_track("1", "romm://1/1/a.mp3", "a.mp3", ("ab", 1))
    assert len(dump(records.path)["journal"]) == 1


@pytest.mark.parametrize("who", [None, "alice"])
def test_the_inbox_is_read_as_it_was_at_one_moment(inbox, monkeypatch, who):
    """A request reviewed or deleted meanwhile is listed as it was, and never in between."""
    if inbox._inbox.database is not None and inbox._inbox.database.url.kind == "sqlite":
        pytest.skip("only one transaction at a time")
    one, two = (inbox.add("alice", title, "snes") for title in ("Super Metroid", "Mega Man X"))
    inbox.review(one["id"], "approved", "owner")
    find, reads = moved_sqlite.Rows.find, []

    def meanwhile():
        inbox.review(two["id"], "approved", "owner")
        inbox.remove(one["id"])

    other = threading.Thread(target=meanwhile)

    def and_change(self, *args, **more):
        found = find(self, *args, **more)
        if threading.current_thread() is not other and not reads:
            reads.append(1)
            other.start()
            other.join(0.5)          # SQLite makes it wait until this has been read
        return found

    monkeypatch.setattr(moved_sqlite.Rows, "find", and_change)
    listed = {row["title"]: row["status"] for row in inbox.list(who)}
    other.join()
    assert listed == {"Super Metroid": "approved", "Mega Man X": "pending"}
    assert {row["title"]: row["status"] for row in inbox.list(who)} == {"Mega Man X": "approved"}


def test_a_name_that_looks_like_a_digest_is_another_account(inbox):
    long = "a" * 256
    inbox.add(long, "Super Metroid", "snes")
    inbox.add(key_for(long), "Mega Man X", "snes")
    assert [row["title"] for row in inbox.list(long)] == ["Super Metroid"]


def test_a_late_file_is_kept_when_the_tables_have_been_used(lab, tmp_path):
    away = tmp_path / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(away))
    early = lab.records()
    early._own_track("1", "romm://1/1/a.mp3", "a.mp3", ("ab", 1))
    path = lab.folder / away.name
    path.write_bytes(away.read_bytes())
    age(path, HOUR)
    records = lab.records()
    assert records._journal_count("1") == 1 and records._journal_count("42") == 0
    records.leave()
    [kept] = [p for p in lab.folder.iterdir() if ".replaced-" in p.name]
    assert len(dump(kept)["journal"]) == 2 and len(dump(path)["journal"]) == 1


def test_looking_for_records_creates_nothing(lab):
    records = lab.records()
    assert not records.used()
    assert list(lab.folder.iterdir()) == []
    assert lab.database.query(lambda tx: tx.rows("SELECT id FROM romarr_state WHERE id LIKE 'file:%'")) == []
    records._set_sound("1", note="x")
    assert records.used() and lab.records().used()


def test_an_outage_is_an_error_and_never_an_empty_inbox(lab, monkeypatch):
    inbox = lab.inbox()
    inbox.add("alice", "Super Metroid", "snes")
    monkeypatch.setattr(lab.database, "_connect", lambda: 1 / 0)
    lab.database.close()
    for use in (lambda: inbox.list(None), lambda: inbox.add("alice", "Mega Man X", "snes")):
        with pytest.raises(TablesUnavailable):
            use()
    assert inbox.key_account("k", "p") == ("", "")
    monkeypatch.undo()
    assert len(inbox.list(None)) == 1


def test_a_romarr_that_was_replaced_changes_nothing(lab):
    first = lab.records()
    filled(first)
    second = lab.records()
    second._mark_undone(1)
    for change in (lambda: first._add_merge("1", "2", "", "", {}), lambda: first._mark_undone(2),
                   lambda: first._own_track("1", "romm://1/1/a", "a", ("ab", 1))):
        with pytest.raises(TablesUnavailable, match="taken over"):
            change()
    with pytest.raises(DatabaseTakenOver):
        first.leave()
    assert not first.db_path.exists()
    assert second._journal_count("42") == 1


def test_a_change_whose_answer_was_lost_can_be_repeated(lab, monkeypatch):
    """The connection drops while committing: the row may be there already."""
    records = lab.records()
    records._journal_count("42")
    lost = []

    class Connection:
        def __init__(self, con):
            self._con = con

        def __getattr__(self, name):
            return getattr(self._con, name)

        def commit(self):
            self._con.commit()
            lost.append(1)
            raise ConnectionError("gone")
    connection = lab.database._connect
    lab.database.close()
    monkeypatch.setattr(lab.database, "_connect", lambda: Connection(connection()))
    with pytest.raises(ConnectionError):
        records._own_track("42", "romm://42/7/a.mp3", "a.mp3", ("ab", 1))
    monkeypatch.undo()
    records._own_track("42", "romm://42/7/a.mp3", "a.mp3", ("ab", 1))
    assert lost == [1] and records._journal_count("42") == 1


def test_text_the_file_cannot_hold_is_refused_in_both(records):
    with pytest.raises(UnicodeEncodeError):
        records._set_sound("42", title="half \ud800")
    assert records._sound("42") is None


# -- export and indexes -----------------------------------------------------------------


def test_export_writes_the_files(tmp_path, database_url):  # noqa: F811
    store = Store(tmp_path / "state.json", connect(database_url))
    for name in ("romarr-soundtracks-a.db", "romarr-soundtracks-b.db"):
        filled(SoundtrackRecords(tmp_path / name, store.database))
    env = {"ROMARR_DATABASE_URL": database_url}
    written = write_files(tmp_path / "one", env)
    assert [os.path.basename(path) for path in written] == [
        "romarr.json", "romarr-soundtracks-a.db", "romarr-soundtracks-b.db"], "no inbox was ever used"
    inbox = Inbox(tmp_path / "inbox", store.database)
    key = inbox.create_key("alice", "member", "p")
    out = tmp_path / "two"
    assert str(out / "romarr.json.account-requests.sqlite3") in write_files(out, env)
    assert Inbox(out / "romarr.json.account-requests.sqlite3").key_account(key["key"], "p")[0] == "member"
    assert SoundtrackRecords(out / "romarr-soundtracks-b.db")._journal_count("42") == 2
    if os.name == "posix":
        assert all(has_mode(path, 0o600) for path in out.iterdir())
    store.database.close()


def test_an_orderly_stop_writes_every_file_it_can(tmp_path, database_url, caplog):  # noqa: F811
    store = Store(tmp_path / "state.json", connect(database_url))
    one = filled(SoundtrackRecords(tmp_path / "gone" / "romarr-soundtracks-a.db", store.database))
    inbox = Inbox(tmp_path / "inbox.sqlite3", store.database)
    item = inbox.add("alice", "Super Metroid", "snes")
    store.tables.files += [one, inbox]
    (tmp_path / "gone").write_text("not a folder", encoding="utf-8")
    store.close()
    assert "Could not write" in caplog.text and "romarr-soundtracks-a.db" in caplog.text
    assert Inbox(tmp_path / "inbox.sqlite3").list("alice") == [item]


def test_each_index_is_used(lab):
    """An index nothing uses only slows every write down."""
    records = lab.records()
    inbox = Inbox(lab.folder / "inbox", lab.database)
    key = inbox.create_key("alice", "member", "p")["key"]
    kind = lab.database.url.kind

    def fill(rows):
        for n in range(1, 400):
            rows.put(soundtrack_records.SOUND, {"key": str(n), "status": "found" if n % 40 else "downloaded",
                                                "chosen": "{}", "files": 0})
            rows.add(JOURNAL, {"id": n, "key": str(n % 80), "path": f"romm://{n}", "undone": 0})
            rows.add(soundtrack_records.WATCH, {"id": n, "key": str(n % 80), "state": "added"})
    records._records.run(fill)
    asked = []
    ask = Transaction.rows

    def note(tx, sql, values=()):
        asked.append((sql, values))
        return ask(tx, sql, values)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Transaction, "rows", note)
        records.held_elsewhere("1", "zophar", "x")
        records._journal("7")
        records.watch_for("7")
        assert inbox.key_account(key, "p")[0]

    def plan(tx, sql, values):
        if kind == "postgresql":
            tx.execute("SET LOCAL enable_seqscan = off")
        return str(tx.rows(("EXPLAIN QUERY PLAN " if kind == "sqlite" else "EXPLAIN ") + sql, values))
    plans = " ".join(lab.database.query(lambda tx, one=one: plan(tx, *one)) for one in asked)
    names = [f"{short}_{table.name}_{'_'.join(columns)}" for table in TABLES
             for short, found in (("ix", table.indexes), ("uq", table.unique)) for columns in found]
    assert len(names) == 4
    assert [name for name in names if name not in plans] == []


def test_a_locked_file_is_given_up_on(lab):
    """SQLite's backup would wait for it without end, and hold the database meanwhile."""
    path = lab.folder / "romarr-soundtracks-a.db"
    filled(SoundtrackRecords(path))
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute("PRAGMA journal_mode=DELETE")
    with contextlib.closing(sqlite3.connect(path)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(OSError, match="could not be moved"):
            lab.records()._journal("42")
    assert lab.records()._journal_count("42") == 2


def test_a_stop_writes_the_files_of_libraries_nothing_used(lab):
    """After a kill, a start and a stop with nobody looking at soundtracks."""
    records = lab.records()
    records._own_track("42", "romm://42/7/a.mp3", "a.mp3", ("ab", 1))
    LibraryFiles(lab.start(), lab.folder).leave()
    assert [row["path"] for row in dump(records.db_path)["journal"]] == [b"romm://42/7/a.mp3"]


def test_an_account_key_that_cannot_be_checked_is_refused(lab, monkeypatch, caplog):
    inbox = lab.inbox()
    key = inbox.create_key("alice", "member", "p")["key"]
    assert inbox.key_account(key, "p") == ("member", "alice")
    monkeypatch.setattr(inbox._inbox.database, "query", _away)
    assert inbox.key_account(key, "p") == ("", "")
    assert "refused" in caplog.text and key not in caplog.text
