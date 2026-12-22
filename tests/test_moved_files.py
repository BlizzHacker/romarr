"""A file's content moves into a table, and back out on an orderly stop."""

from __future__ import annotations

import json
import os
import threading
import time

import pytest

from romarr.moved_files import FolderShelf, Shelf, TablesUnavailable, reach
from romarr.state_db import DatabaseTakenOver, StateDatabase
from romarr.store import Store
from romarr.tables import Column, Table
from tests._databases import connect, database_url, has_mode  # noqa: F401 - a fixture

POSITION = Column("position", "int", computed=True, required=True)
JOBS = Table("romarr_test_jobs", POSITION, *Shelf.SCOPED, Column("state", "key"), key_is_field=False,
             indexes=(("scope", "position"),))
ONE = Table("romarr_test_one", POSITION, Column("state", "key"), key_is_field=False)


NOTES = Table("romarr_test_notes", Column("title"), key_is_field=False)


def parse(text):
    return list(json.loads(text).items())


def render(rows):
    return json.dumps(dict(rows))


@pytest.fixture
def shelf(database_url, tmp_path):  # noqa: F811
    """Open a file's shelf, as a new process would."""
    opened = []

    def _open(name="jobs.json", table=JOBS):
        database = connect(database_url)
        opened.append(database)
        database.claim()
        database.run(table.create)
        made = Shelf(database, table, tmp_path / name, parse=parse, render=render)
        made.moved = made.move_in()
        return made
    yield _open
    for database in opened:
        database.close()


ROWS = {"a": {"state": "done", "n": 1}, "b": {"state": "pending", "id": "own"}, "": {}, " a": {"row": "x"},
        "x" * 900: {"state": "s" * 900}, "nul\0": {"state": None}, "nan": {"n": float("nan")}}


@pytest.mark.parametrize("table", [JOBS, ONE], ids=["shared", "own"])
def test_a_file_moves_in_and_out_unchanged(shelf, tmp_path, table):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps(ROWS), encoding="utf-8")
    os.chmod(path, 0o640)
    first = shelf(table=table)
    assert first.moved
    assert render(first.load()) == json.dumps(ROWS)
    assert path.read_text(encoding="utf-8") == json.dumps(ROWS)
    path.unlink()
    path.touch(0o640)
    first.leave()
    assert path.read_text(encoding="utf-8") == json.dumps(ROWS)
    assert has_mode(path, 0o640)
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []
    assert not shelf(table=table).moved


def test_a_file_moves_in_only_once(shelf, tmp_path):
    (tmp_path / "jobs.json").write_text('{"a": {"state": "pending"}}', encoding="utf-8")
    first = shelf()
    first.load()
    first.save([("b", {"state": "done"})])
    again = shelf()
    assert not again.moved
    assert again.load() == [("b", {"state": "done"})]


def test_no_file_is_an_empty_list_until_something_is_saved(shelf, tmp_path):
    first = shelf()
    assert first.load() == [] and not first.moved
    first.save([("a", {})])
    assert shelf().load() == [("a", {})]
    assert not (tmp_path / "jobs.json").exists()


def test_two_files_in_one_table_do_not_mix(shelf, tmp_path):
    (tmp_path / "one.json").write_text('{"a": {"state": "one"}}', encoding="utf-8")
    (tmp_path / "two.json").write_text('{"a": {"state": "two"}}', encoding="utf-8")
    one, two = shelf("one.json"), shelf("two.json")
    one = shelf("one.json")
    one.load()
    one.save([])
    assert shelf("two.json").load() == [("a", {"state": "two"})] == two.load()


def test_a_file_used_without_the_database_since_is_copied_in_again(shelf, tmp_path):
    path = tmp_path / "jobs.json"
    path.write_text('{"a": {}}', encoding="utf-8")
    first = shelf()
    first.load()
    first.save([("a", {}), ("b", {})])
    first.leave()
    path.write_text('{"a": {}, "b": {}, "c": {}}', encoding="utf-8")
    later = time.time() + 5
    os.utime(path, (later, later))
    again = shelf()
    assert again.moved and [key for key, _ in again.load()] == ["a", "b", "c"]
    kept = [p for p in tmp_path.iterdir() if ".database-" in p.name]
    assert [json.loads(p.read_text(encoding="utf-8")) for p in kept] == [{"a": {}, "b": {}}]


def test_a_file_written_before_the_last_save_is_not(shelf, tmp_path):
    """An old container that wrote once more while the update was starting."""
    path = tmp_path / "jobs.json"
    path.write_text('{"a": {}}', encoding="utf-8")
    first = shelf()
    path.write_text('{"stale": {}}', encoding="utf-8")
    earlier = time.time() - 5
    os.utime(path, (earlier, earlier))
    first.load()
    first.save([("new", {})])
    assert shelf().load() == [("new", {})]


def test_an_unreadable_file_stops_the_move(shelf, tmp_path):
    path = tmp_path / "jobs.json"
    path.write_text('{"a": ', encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        shelf()
    path.write_text('{"a": {}}', encoding="utf-8")
    assert shelf().load() == [("a", {})]


def test_a_file_that_was_damaged_since_leaves_nothing_behind(shelf, tmp_path):
    path = tmp_path / "jobs.json"
    path.write_text('{"a": {}}', encoding="utf-8")
    shelf().leave()
    path.write_text('{"a": ', encoding="utf-8")
    later = time.time() + 5
    os.utime(path, (later, later))
    for _ in range(2):
        with pytest.raises(json.JSONDecodeError):
            shelf()
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("jobs")] == ["jobs.json"]
    path.unlink()
    assert shelf().load() == [("a", {})], "without the damaged file, what the database has counts"


def test_a_save_on_top_of_another_ones_wins_whole(shelf):
    """Memory is what counts, as it was with the file."""
    first = shelf()
    first.load()
    first.save([("a", {"n": 1})])
    second = shelf()
    second.load()
    second.save([("a", {"n": 2}), ("b", {})])
    third = shelf()
    third.load()
    first.database._signature = third.database._signature       # given back to the first
    first.save([("a", {"n": 1}), ("c", {})])
    assert first.load() == [("a", {"n": 1}), ("c", {})]


def test_an_outage_is_never_an_empty_list(shelf, monkeypatch):
    first = shelf()
    monkeypatch.setattr(first.database, "_connect", lambda: 1 / 0)
    first.database.close()
    with pytest.raises(ZeroDivisionError):
        first.load()


def test_a_change_undone_after_a_lost_answer_does_not_come_back(shelf, monkeypatch):
    first = shelf()
    first.load()
    first.save([("a", {})])
    run = first.database.run

    def lost(work):
        run(work)
        raise ConnectionError("server closed the connection unexpectedly")

    monkeypatch.setattr(first.database, "run", lost)
    with pytest.raises(ConnectionError):
        first.save([("a", {}), ("b", {})])
    monkeypatch.undo()
    first.save([("a", {})])
    assert shelf().load() == [("a", {})]


def test_an_orderly_stop_writes_every_file_even_if_one_cannot_be(shelf, tmp_path, database_url, caplog):  # noqa: F811
    store = Store(tmp_path / "romarr.json", connect(database_url))
    shelves = []
    for name in ("one.json", "two.json"):
        made = Shelf(store.database, JOBS, tmp_path / name, parse=parse, render=render)
        store.database.run(JOBS.create)
        made.move_in()
        made.load()
        made.save([(name, {})])
        shelves.append(made)
    shelves[0].file._copy_out = lambda tx, path: 1 / 0
    store.tables.files += shelves
    store.close()
    assert "one.json" in caplog.text and not (tmp_path / "one.json").exists()
    assert (tmp_path / "two.json").read_text(encoding="utf-8") == '{"two.json": {}}'


def test_rows_with_the_same_name_are_all_kept(shelf, tmp_path):
    first = shelf(table=ONE)
    first.load()
    rows = [("a", {"state": "1"}), ("a", {"state": "2"}), ("", {}), ("", {"n": 1})]
    first.save(rows)
    assert first.load() == rows


def test_a_table_for_one_file_does_not_depend_on_where_the_file_is(shelf, tmp_path):
    """The data folder got another path after a crash: its file is older than the table."""
    (tmp_path / "jobs.json").write_text('{"a": {}}', encoding="utf-8")
    first = shelf(table=ONE)
    first.load()
    first.save([("a", {}), ("b", {})])
    (tmp_path / "moved").mkdir()
    (tmp_path / "jobs.json").rename(tmp_path / "moved" / "jobs.json")
    again = shelf("moved/jobs.json", table=ONE)
    assert not again.moved and [key for key, _ in again.load()] == ["a", "b"]


def test_a_file_that_was_not_moved_in_is_not_written(shelf, tmp_path):
    path = tmp_path / "jobs.json"
    first = shelf()
    first.load()
    first.save([("a", {})])
    path.write_text("{", encoding="utf-8")
    os.utime(path, (time.time() + 5,) * 2)
    again = Shelf(first.database, JOBS, path, parse=parse, render=render)
    with pytest.raises(ValueError):
        again.move_in()
    again.leave()
    assert path.read_text(encoding="utf-8") == "{"
    path.unlink()
    again.move_in()
    assert again.load() == [("a", {})], "it can be tried again, and nothing was lost"


def test_a_stop_after_no_change_writes_nothing(shelf, tmp_path):
    path = tmp_path / "jobs.json"
    first = shelf()
    first.load()
    first.save([("a", {})])
    first.leave()
    before = path.stat().st_ino
    first.leave()
    again = shelf()
    again.leave()
    assert path.stat().st_ino == before
    again.load()
    again.save([("b", {})])
    again.leave()
    assert json.loads(path.read_text(encoding="utf-8")) == {"b": {}}
    path.write_text("{}", encoding="utf-8")
    again.leave()
    assert json.loads(path.read_text(encoding="utf-8")) == {"b": {}}


def test_an_error_names_no_secret():
    for raised in (RuntimeError("postgresql://romarr:hunter2@db"), DatabaseTakenOver("db")):
        def fail(error=raised):
            raise error
        with pytest.raises(TablesUnavailable) as seen:
            reach(fail)
        assert "db" not in str(seen.value) and seen.value.__suppress_context__


# -- a folder of files --------------------------------------------------------


@pytest.fixture
def folder(database_url, tmp_path):  # noqa: F811
    """Open the folder's shelf, as a new process would."""
    opened = []

    def _open(name="notes") -> FolderShelf:
        database = connect(database_url)
        opened.append(database)
        database.claim()
        database.run(NOTES.create)
        made = FolderShelf(database, NOTES, tmp_path / name, pattern="*/*.json")
        made.move_in()
        return made
    yield _open
    for database in opened:
        database.close()


def write(tmp_path, name, content, *, after: float = 0):
    path = tmp_path / "notes" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    if after:
        os.utime(path, (time.time() + after,) * 2)
    return path


def on_disk(tmp_path) -> dict:
    root = tmp_path / "notes"
    return {path.relative_to(root).as_posix(): json.loads(path.read_text(encoding="utf-8"))
            for path in root.glob("*/*.json")}


NOTED = {"a/one": {"title": "One", "n": 1}, "a/Two (v1.0)": {"title": None}, "b/one": {},
         "b/" + "x" * 250: {"title": "nul\0 \ud800", "n": float("inf")}, "b/ spaced ": {"title": 5}}


def test_a_folder_moves_in_and_back(folder, tmp_path):
    paths = [write(tmp_path, name, content) for name, content in NOTED.items()]
    before = [path.read_bytes() for path in paths]
    first = folder()
    assert first.all() == NOTED and first.get("a/one") == NOTED["a/one"]
    assert first.get("a/none") is None
    assert [path.read_bytes() for path in paths] == before
    first.put("a/new", {"title": "New"})
    first.put("a/one", {"title": "Changed"})
    first.remove("b/one")
    assert not (tmp_path / "notes/b/one.json").exists(), "what is deleted is gone at once"
    first.leave()
    now = {f"{name}.json": content for name, content in {
        **NOTED, "a/new": {"title": "New"}, "a/one": {"title": "Changed"}}.items() if name != "b/one"}
    assert on_disk(tmp_path) == now
    assert has_mode(tmp_path / "notes/a/new.json", 0o600)
    again = folder()
    assert {f"{name}.json": content for name, content in again.all().items()} == now
    assert [p for p in tmp_path.rglob("*") if ".tmp" in p.name or ".database-" in p.name] == []


def test_what_an_older_version_did_to_a_folder_is_taken_over(folder, tmp_path):
    for name in ("a/one", "a/two", "a/three"):
        write(tmp_path, name, {"title": name})
    folder().leave()
    write(tmp_path, "a/one", {"title": "changed"}, after=5)
    write(tmp_path, "b/new", {"title": "new"}, after=5)
    (tmp_path / "notes/a/two.json").unlink()
    again = folder()
    assert again.all() == {"a/one": {"title": "changed"}, "b/new": {"title": "new"},
                           "a/three": {"title": "a/three"}}


def test_a_folder_that_is_missing_empties_nothing(folder, tmp_path):
    write(tmp_path, "a/one", {"title": "One"})
    folder().leave()
    (tmp_path / "notes").rename(tmp_path / "elsewhere")
    assert folder().all() == {"a/one": {"title": "One"}}


def test_a_file_too_large_for_the_database_does_not_keep_the_others_out(folder, tmp_path, monkeypatch):
    monkeypatch.setattr(StateDatabase, "largest_value", lambda self: 5000)
    path = write(tmp_path, "a/large", {"title": "x" * 3000})
    write(tmp_path, "a/one", {"title": "One"})
    first = folder()
    assert first.all() == {"a/one": {"title": "One"}}
    with pytest.raises(OSError):
        first.get("a/large")
    first.leave()
    assert len(path.read_text(encoding="utf-8")) > 3000


def test_a_file_damaged_later_is_left_alone_too(folder, tmp_path):
    write(tmp_path, "a/one", {"title": "One"})
    folder().leave()
    path = write(tmp_path, "a/one", "{", after=5)
    again = folder()
    with pytest.raises(OSError):
        again.get("a/one")
    again.leave()
    assert path.read_text(encoding="utf-8") == "{"


def test_a_row_newer_than_the_files_is_kept_when_its_file_is_gone(folder, tmp_path):
    path = write(tmp_path, "a/one", {"title": "One"})
    folder().leave()
    folder().put("a/one", {"title": "newer"})
    path.unlink()
    assert folder().all() == {"a/one": {"title": "newer"}}


def test_after_a_crash_the_table_counts_and_not_the_older_files(folder, tmp_path):
    write(tmp_path, "a/one", {"title": "One"})
    write(tmp_path, "a/two", {"title": "Two"})
    folder().leave()
    crashed = folder()
    crashed.put("a/one", {"title": "newer"})
    crashed.put("a/new", {"title": "New"})
    gone = tmp_path / "notes/a/two.json"
    text = gone.read_text(encoding="utf-8")
    crashed.remove("a/two")
    gone.write_text(text, encoding="utf-8")       # it could not be deleted
    again = folder()
    assert again.all() == {"a/one": {"title": "newer"}, "a/new": {"title": "New"}}
    again.leave()
    assert on_disk(tmp_path) == {"a/one.json": {"title": "newer"}, "a/new.json": {"title": "New"}}


def test_a_file_used_after_a_crash_wins_and_the_row_is_kept_beside_it(folder, tmp_path):
    write(tmp_path, "a/one", {"title": "One"})
    folder().leave()
    folder().put("a/one", {"title": "from the table"})
    write(tmp_path, "a/one", {"title": "from the older version"}, after=5)
    assert folder().get("a/one") == {"title": "from the older version"}
    kept = list((tmp_path / "notes/a").glob("one.json.database-*"))
    assert [json.loads(path.read_text(encoding="utf-8")) for path in kept] == [
        {"title": "from the table"}]


@pytest.mark.parametrize("text", ["{", "[1]", "\udcff"])
def test_a_damaged_file_in_a_folder_stays_until_it_is_replaced(folder, tmp_path, text, caplog):
    path = write(tmp_path, "a/bad", "")
    path.write_bytes(text.encode("utf-8", "surrogateescape"))
    write(tmp_path, "a/good", {"title": "Good"})
    before = path.read_bytes()
    for _ in range(2):
        first = folder()
        assert "bad.json cannot be read" in caplog.text
        caplog.clear()
        assert first.all() == {"a/good": {"title": "Good"}}
        with pytest.raises(OSError, match="bad.json cannot be read"):
            first.get("a/bad")
        first.leave()
        assert path.read_bytes() == before
    first.put("a/bad", {"title": "Now good"})
    first.leave()
    assert folder().get("a/bad") == {"title": "Now good"} == json.loads(path.read_text("utf-8"))


def test_a_file_damaged_beside_its_row_is_protected_at_every_start(folder, tmp_path):
    """The row is older than the damage, and must not come back in its place unasked."""
    path = write(tmp_path, "a/one", {"title": "One"})
    folder().leave()
    write(tmp_path, "a/one", "{broken", after=5)
    first = folder()
    os.utime(path, (time.time() - 60,) * 2)
    for _ in range(3):
        with pytest.raises(OSError, match="cannot be read"):
            first.get("a/one")
        first.leave()
        assert path.read_text(encoding="utf-8") == "{broken"
        first = folder()
    path.write_text('{"title": "Restored"}', encoding="utf-8")
    os.utime(path, (time.time() - 3600,) * 2)
    restored = folder()
    assert restored.get("a/one") == {"title": "Restored"}
    kept, = path.parent.glob("one.json.database-*")
    assert json.loads(kept.read_text(encoding="utf-8")) == {"title": "One"}


@pytest.mark.parametrize("content", [
    {"~name": "other", "title": "x"}, {"~name": {"a": [1]}}, {"~row": {"title": "x"}, "n": 1},
    {"~row": {}}, {"~no-key": True}, {"~key": "other"},
], ids=repr)
def test_a_file_with_fields_like_the_tables_own_keeps_its_name(folder, tmp_path, content):
    write(tmp_path, "a/one", content)
    write(tmp_path, "a/" + "x" * 250, content)
    first = folder()
    first.put("b/new", content)
    assert first.all() == {"a/one": content, "a/" + "x" * 250: content, "b/new": content}
    assert first.get("a/one") == content


def test_a_replaced_file_stays_replaced_after_a_crash(folder, tmp_path):
    path = write(tmp_path, "a/one", "{broken")
    first = folder()
    first.put("a/one", {"title": "New"})             # and no orderly stop
    os.utime(path, (time.time() - 60,) * 2)
    assert folder().get("a/one") == {"title": "New"}


def test_a_late_change_does_not_take_its_own_file_for_another(shelf, tmp_path):
    first = shelf()
    first.load()
    first.save([("a", {"title": "One"})])
    first.database.stopping = True
    first.leave()
    first.save([("a", {"title": "Late"})])
    assert "Late" in first.path.read_text(encoding="utf-8")
    assert not list(first.path.parent.glob("*.replaced-*"))


def test_two_threads_that_write_the_file_leave_the_newer_one(shelf, database_url, monkeypatch):  # noqa: F811
    """The first has read the rows when the other changes them and writes the file too."""
    if database_url.startswith("sqlite"):
        pytest.skip("only one transaction at a time")
    first = shelf()
    first.load()
    first.save([("a", {"title": "One"})])
    first.database.stopping = True
    copy_out, started = first.file._copy_out, []
    other = threading.Thread(target=first.save, args=([("a", {"title": "Late"})],))

    def slowly(tx, path):
        copy_out(tx, path)
        if not started:
            started.append(1)
            other.start()
            other.join(1)

    monkeypatch.setattr(first.file, "_copy_out", slowly)
    first.leave()
    other.join()
    assert "Late" in first.path.read_text(encoding="utf-8")


def test_a_change_to_a_folder_after_its_last_write_is_on_disk(folder, tmp_path):
    first = folder()
    first.put("a/one", {"title": "One"})
    first.database.stopping = True
    first.leave()
    first.put("a/one", {"title": "Late"})
    assert on_disk(tmp_path) == {"a/one.json": {"title": "Late"}}


def test_a_folder_in_an_outage_is_not_empty(folder, tmp_path, monkeypatch):
    write(tmp_path, "a/one", {"title": "One"})
    first = folder()
    monkeypatch.setattr(first.database, "_connect", lambda: 1 / 0)
    first.database.close()
    fresh = FolderShelf(first.database, NOTES, tmp_path / "notes", pattern="*/*.json")
    for ask in (first.all, lambda: first.get("a/one"), lambda: first.put("a/one", {}),
                lambda: first.remove("a/one"), fresh.all, fresh.move_in):
        with pytest.raises(TablesUnavailable):
            ask()
    assert (tmp_path / "notes/a/one.json").exists()
    monkeypatch.undo()
    assert fresh.all() == {"a/one": {"title": "One"}}


@pytest.mark.parametrize("name", ["../out", "a/../../out", "/etc/out"])
def test_a_name_cannot_leave_the_folder(folder, name):
    first = folder()
    for ask in (lambda: first.put(name, {}), lambda: first.remove(name)):
        with pytest.raises(ValueError):
            ask()


def test_files_of_a_folder_can_be_written_at_once(folder):
    first = folder()
    failed = []

    def work(n):
        try:
            for i in range(10):
                first.put(f"a/{n}", {"title": str(i)})
                first.put(f"b/{n}-{i}", {"n": i})
                first.remove(f"b/{n}-{i}")
        except Exception as err:  # noqa: BLE001 - reported below
            failed.append(err)
    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert failed == []
    assert folder().all() == {f"a/{n}": {"title": "9"} for n in range(8)}
def test_a_share_that_was_not_there_at_first_is_copied_in_when_it_is(shelf, tmp_path):
    path = tmp_path / "jobs.json"
    first = shelf()
    first.load()
    first.leave()
    assert not path.exists(), "nothing was ever moved, so there is nothing to leave"
    path.write_text('{"a": {"state": "done"}}', encoding="utf-8")
    earlier = time.time() - 3600
    os.utime(path, (earlier, earlier))
    assert shelf().load() == [("a", {"state": "done"})]


def test_an_orderly_stop_keeps_a_file_it_does_not_know(shelf, tmp_path):
    """The share turned up only after something was saved, so its file was never copied in."""
    path = tmp_path / "jobs.json"
    first = shelf()
    first.load()
    first.save([("new", {})])
    path.write_text('{"old": {}}', encoding="utf-8")
    os.chmod(path, 0o640)
    first.leave()
    assert path.read_text(encoding="utf-8") == '{"new": {}}'
    assert has_mode(path, 0o640)
    [kept] = [p for p in tmp_path.iterdir() if ".replaced-" in p.name]
    assert kept.read_text(encoding="utf-8") == '{"old": {}}'
    first.leave()
    assert len([p for p in tmp_path.iterdir() if ".replaced-" in p.name]) == 1


def test_a_journal_left_by_a_crash_does_not_reach_the_new_file(shelf, tmp_path):
    """SQLite would undo the "unfinished" change in the file that was just written."""
    path = tmp_path / "jobs.json"
    path.write_text('{"a": {}}', encoding="utf-8")
    first = shelf()
    (tmp_path / "jobs.json-journal").write_bytes(b"left over")
    first.leave()
    assert not (tmp_path / "jobs.json-journal").exists()


def test_a_file_that_turns_up_after_the_first_start_is_copied_in(shelf, tmp_path):
    """Its folder was not mounted yet. Nothing was saved since, so nothing is in its way."""
    path = tmp_path / "jobs.json"
    first = shelf()
    first.leave()
    assert not path.exists(), "an empty file would only hide the real one"
    path.write_text('{"a": {}}', encoding="utf-8")
    earlier = time.time() - 3600
    os.utime(path, (earlier, earlier))
    first.leave()
    again = shelf()
    assert again.moved and again.load() == [("a", {})]
    assert [p.name for p in tmp_path.iterdir() if ".database-" in p.name] == []


def test_a_file_that_was_never_read_is_not_written_over_without_a_copy(shelf, tmp_path):
    path = tmp_path / "jobs.json"
    first = shelf()
    first.load()
    first.save([("new", {})])
    path.write_text('{"old": {}}', encoding="utf-8")
    earlier = time.time() - 3600
    os.utime(path, (earlier, earlier))
    again = shelf()
    assert not again.moved and again.load() == [("new", {})]
    again.leave()
    assert path.read_text(encoding="utf-8") == '{"new": {}}'
    [kept] = [p for p in tmp_path.iterdir() if ".replaced-" in p.name]
    assert kept.read_text(encoding="utf-8") == '{"old": {}}'


def test_what_was_deleted_with_the_files_is_deleted_and_kept_beside(folder, tmp_path, caplog):
    path = write(tmp_path, "a/one", {"title": "One"})
    write(tmp_path, "a/two", {"title": "Two"})
    folder()                                    # copied in, then killed
    path.unlink()                               # by an older version, say
    assert folder().all() == {"a/two": {"title": "Two"}}
    [kept] = path.parent.glob("one.json.database-*")
    assert json.loads(kept.read_text(encoding="utf-8")) == {"title": "One"}
    assert "one.json was deleted without the database" in caplog.text


def test_a_deleted_conversation_leaves_no_copy(folder, tmp_path):
    path = write(tmp_path, "a/one", {"title": "One"})
    made = folder()
    kept = [path.with_name("one.json.database-x"), path.with_name("one.json.replaced-x")]
    for copy in kept:
        copy.write_text("One", encoding="utf-8")
    made.remove("a/one")
    assert not [p for p in [path, *kept] if p.exists()]
    path = write(tmp_path, "a/two", {"title": "Two"}, after=5)
    shelf = FolderShelf(made.database, NOTES, tmp_path / "notes", pattern="*/*.json", forget=True)
    shelf.move_in()
    path.unlink()
    shelf = FolderShelf(made.database, NOTES, tmp_path / "notes", pattern="*/*.json", forget=True)
    assert shelf.all() == {} and list(path.parent.iterdir()) == []


def test_another_folder_deletes_nothing(folder, tmp_path):
    """The data folder moved, and only some of the files with it."""
    write(tmp_path, "a/one", {"title": "One"})
    folder().leave()
    other = tmp_path / "moved" / "a"
    other.mkdir(parents=True)
    (other / "new.json").write_text('{"title": "New"}', encoding="utf-8")
    assert folder("moved").all() == {"a/one": {"title": "One"}, "a/new": {"title": "New"}}


def test_a_stop_keeps_a_copy_of_a_file_something_else_changed(folder, tmp_path):
    path = write(tmp_path, "a/one", {"title": "One"})
    made = folder()
    path.write_text('{"title": "restored by hand"}', encoding="utf-8")
    made.leave()
    assert on_disk(tmp_path) == {"a/one.json": {"title": "One"}}
    [kept] = path.parent.glob("one.json.replaced-*")
    assert json.loads(kept.read_text(encoding="utf-8")) == {"title": "restored by hand"}
    made.put("a/one", {"title": "Changed"})
    made.leave()
    assert len(list(path.parent.glob("one.json.*-*"))) == 1, "its own change needs no copy"


def test_two_requests_that_move_a_folder_in_do_not_undo_each_other(database_url, tmp_path, monkeypatch):  # noqa: F811
    write(tmp_path, "a/one", {"title": "One"})
    database = connect(database_url)
    database.claim()
    database.run(NOTES.create)
    shelf = FolderShelf(database, NOTES, tmp_path / "notes", pattern="*/*.json")
    select, reading, saved = shelf._select, threading.Event(), threading.Event()

    def slow(tx, name=None):
        found = select(tx, name)
        if threading.current_thread() is reader and not reading.is_set():
            reading.set()           # it has seen an empty table, and is slow to fill it
            saved.wait(1)
        return found

    monkeypatch.setattr(shelf, "_select", slow)
    reader = threading.Thread(target=shelf.all)
    reader.start()
    assert reading.wait(10)
    shelf.put("a/one", {"title": "Changed"})
    saved.set()
    reader.join(10)
    assert shelf.get("a/one") == {"title": "Changed"}
    database.close()
