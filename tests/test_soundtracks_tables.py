"""Soundtracks and account roles in a running ROMarr whose state is in a database.

The records themselves are tested in test_moved_sqlite.py; here it is the
jobs that act on files in RomM, and the service that puts it all together.
"""

from __future__ import annotations

import json
import os
import time

import pytest
from soundtracks_support import PASSWORD, TOKEN, FakeRomm

from romarr import soundtracks as st
from romarr.account_roles import FILE_SUFFIX, Inbox
from romarr.app import ROMarr
from romarr.libraries import Game
from romarr.soundtrack_records import FILE_TABLES, TABLES
from romarr.state_crypto import create_key
from tests._databases import connect, database_url  # noqa: F401 - a fixture

A, B = {"id": "10", "name": "Game A"}, {"id": "11", "name": "Game B"}
KEEP = {"01.mp3": b"one", "02.mp3": b"two"}


@pytest.fixture
def romm():
    fake = FakeRomm()
    fake.rom = {"fs_name": "Some Game", "has_multiple_files": True}
    yield fake
    fake.close()


@pytest.fixture
def start(tmp_path, database_url, romm, monkeypatch):  # noqa: F811
    """Start ROMarr on the database, as a new process would; or without one."""
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    running = []

    def _start(url=database_url, **more) -> ROMarr:
        env = {"ROMARR_DATA": str(tmp_path / "romarr.json"), "ROMARR_API_KEY": "k",
               "ROMM_URL": romm.url, "ROMM_USERNAME": "u", "ROMM_PASSWORD": PASSWORD,
               "ROMARR_OIDC_ROLE_GROUPS": '{"players": "member"}', **more}
        if url:
            env["ROMARR_DATABASE_URL"] = url
        service = ROMarr(env)
        service._library_cache = ([Game(id=str(n), name=f"Game {n}", platform="snes", platform_slug="snes")
                                   for n in (10, 11, 42)], time.monotonic(), "")
        running.append(service)
        return service
    yield _start
    for service in running:
        if service.store.database is not None:
            service.store.database.close()


def upload(service, monkeypatch, names=("01 A.mp3", "02 B.mp3")) -> None:
    """Download a soundtrack of two tracks into game 42."""
    monkeypatch.setattr(st, "stream", lambda url, on_total=None: iter([url.encode()]))
    store = service.soundtrack_store()
    store.providers = {"fake": (None, lambda cid: {"downloads": [{"kind": "files", "files": [
        {"url": "https://archive.org/download/x/" + name, "name": name} for name in names]}]})}
    game, api = service._soundtrack_target("42")
    store.start_download(game, api, {"provider": "fake", "id": "x"}, "files", run_async=False)
    assert store.jobs()[0]["state"] == "done"


def test_an_upload_can_be_undone_whichever_way_romarr_was_started_since(start, romm, tmp_path, monkeypatch):
    first = start()
    before = dict(romm.tracks[42])
    upload(first, monkeypatch)
    assert first.soundtrack_game("42")["undoable"] == 2
    name = first.soundtrack_store().db_path.name
    assert not (tmp_path / name).exists(), "the records are in the database"
    second = start()
    assert second.soundtrack_game("42")["undoable"] == 2
    second.store.close()
    # What an older version finds: the state document, and this file.
    (tmp_path / "romarr.json").write_text(second.store.database.read(), encoding="utf-8")
    files = start(url="")
    assert files.store.tables is None and files.soundtrack_game("42")["undoable"] == 2
    assert files.soundtrack_undo("42") == {"removed": 2, "remaining": 0}
    assert romm.tracks[42] == before


def test_account_requests_and_keys_move_in_and_out(start, tmp_path):
    path = tmp_path / ("romarr.json" + FILE_SUFFIX)
    old = start(url="")
    item = old.account_inbox.add("alice", "Super Metroid", "snes")
    key = old.account_inbox.create_key("alice", "member", "p")
    first = start()
    assert first.account_inbox.list("alice") == [item]
    assert first.account_inbox.key_account(key["key"], "p") == ("member", "alice")
    first.account_inbox.revoke_key(key["id"], "alice")
    first.store.close()
    assert Inbox(path).list("alice") == [item] and Inbox(path).keys("alice", "p") == []


@pytest.mark.skipif(os.name == "nt", reason="encrypted state needs POSIX")
def test_encrypted_state_leaves_these_files_as_files(start, tmp_path):
    pytest.importorskip("cryptography")
    create_key(tmp_path / "keys")
    service = start(ROMARR_ENCRYPT_STATE="1")
    assert service.store.tables is None
    assert service.account_inbox.add("alice", "Super Metroid", "snes")
    assert (tmp_path / ("romarr.json" + FILE_SUFFIX)).exists()


def test_watches_are_seen_after_a_restart_without_a_file(start, tmp_path):
    first = start()
    assert not first._soundtracks_watching()
    assert [p.name for p in tmp_path.iterdir() if "soundtracks" in p.name] == []
    first.soundtrack_store().add_watch("42", "romarr-tag", "Space Hunter OST")
    again = start()
    assert again._soundtracks_watching()
    again.soundtrack_watch_cancel("42")
    assert not again._soundtracks_watching()


@pytest.fixture
def store(tmp_path, database_url):  # noqa: F811
    """One library's soundtracks on a database, without the rest of ROMarr."""
    database = connect(database_url)
    database.claim()
    database.run(lambda tx: [table.create(tx) for table in TABLES])
    yield st.Soundtracks(tmp_path / "romarr-soundtracks-a.db", database=database)
    database.close()


@pytest.fixture
def api(romm):
    return st.RommApi(romm.url, lambda refresh=False: TOKEN)


def test_a_merge_can_be_undone(store, api, romm):
    romm.seed(10, KEEP, "Game A")
    romm.seed(11, KEEP, "Game B")
    store.start_dup_scan(api, run_async=False)
    assert [len(group["games"]) for group in store.dups()["groups"]] == [2]
    store.start_merge(A, [B], api, run_async=False)
    assert romm.tracks[11] == {} and store.dups()["groups"] == []
    [merge] = store.dups()["merged"]
    assert merge == {"id": 1, "drop_id": "11", "keep_id": "10", "drop_title": "Game B",
                     "keep_title": "Game A", "ts": merge["ts"], "state": "merged"}
    store.start_unmerge(B, api, run_async=False)
    assert sorted(romm.tracks[11].values()) == ["01.mp3", "02.mp3"] and store.dups()["merged"] == []
    assert store.undo(B, api) == {"removed": 2, "remaining": 0}
    assert len(romm.tracks[10]) == 2


def fail(*_):
    raise ConnectionError("the database is away")


def test_nothing_is_deleted_when_the_merge_cannot_be_recorded(store, api, romm, monkeypatch):
    romm.seed(10, KEEP, "Game A")
    romm.seed(11, KEEP, "Game B")
    store.dups()
    monkeypatch.setattr(store._records.database, "run", fail)
    store.start_merge(A, [B], api, run_async=False)
    assert store.jobs()[0]["state"] == "error" and len(romm.tracks[11]) == 2


def test_a_merge_whose_end_was_not_recorded_is_offered_for_undo(store, api, romm, monkeypatch, tmp_path):
    romm.seed(10, KEEP, "Game A")
    romm.seed(11, KEEP, "Game B")
    monkeypatch.setattr(store, "_finish_merge", fail)
    store.start_merge(A, [B], api, run_async=False)
    assert store.jobs()[0]["state"] == "error" and romm.tracks[11] == {}
    again = st.Soundtracks(tmp_path / "romarr-soundtracks-a.db", database=store._records.database)
    assert [merge["state"] for merge in again.dups()["merged"]] == ["partial"]
    again.start_unmerge(B, api, run_async=False)
    assert sorted(romm.tracks[11].values()) == ["01.mp3", "02.mp3"]


def test_an_undo_cut_short_by_an_outage_goes_on_where_it_stopped(store, api, romm, monkeypatch):
    romm.seed(11, KEEP, "Game B")
    kept = dict(romm.tracks[11])
    for name, data in (("03.mp3", b"three"), ("04.mp3", b"four")):
        romm.next_id += 1
        romm.tracks[11][romm.next_id] = name
        romm.blobs[(11, romm.next_id)] = data
        api.receipts[("11", name)] = (st.hashlib.sha256(data).hexdigest(), len(data))
    store._journal_sent("11", ["03.mp3", "04.mp3"], api)
    monkeypatch.setattr(store, "_mark_undone", fail)
    with pytest.raises(ConnectionError):
        store.undo(B, api)
    assert len(romm.tracks[11]) == 3
    monkeypatch.undo()
    assert store.undo(B, api) == {"removed": 1, "remaining": 0}
    assert romm.tracks[11] == kept


def test_the_login_never_reaches_the_tables(store, api, romm):
    romm.seed(10, KEEP, "Game A")
    romm.seed(11, KEEP, "Game B")
    romm.fail_delete = set(romm.tracks[11])      # RomM repeats the login in this error
    store.start_merge(A, [B], api, run_async=False)
    kept = store._records.query(lambda rows: [rows.find(of) for of in FILE_TABLES])
    assert "partial" in json.dumps(kept) and TOKEN not in json.dumps(kept)
