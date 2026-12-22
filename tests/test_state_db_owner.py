"""One ROMarr at a time writes to a state database.

Each instance keeps the whole document in memory, so a second one on the same
database used to overwrite whatever the first had saved. These run on SQLite;
tests/test_state_db_tls_integration.py runs the same hand-over on MariaDB and
PostgreSQL.
"""

from __future__ import annotations

import logging
import shutil
import socket
import sqlite3
import subprocess
from dataclasses import replace
from unittest.mock import Mock

import pytest

from romarr import ui
from romarr.app import ROMarr, serve
from romarr.downloaders import SabConfig, SABnzbd
from romarr.selection import Release
from romarr.state_db import ENV_VAR, StateDatabase, parse_url
from romarr.state_tables import StateTables
from romarr.store import SeerrRequest, StateUnreadable, Store


@pytest.fixture
def url(tmp_path):
    return f"sqlite:///{tmp_path}/shared.db"


@pytest.fixture
def start(tmp_path, url):
    """Open the shared database the way a starting instance does."""
    def _start(name):
        return Store(tmp_path / name / "romarr.json", StateDatabase(parse_url(url)))
    return _start


def stored_games(url):
    """What the database holds, read without claiming it."""
    return [w["game"] for w in StateTables(StateDatabase(parse_url(url))).load(1)["wanted"]]


def test_an_earlier_instance_cannot_overwrite_the_later_one(start, url, caplog):
    first = start("a")
    first.want("Super Metroid", "snes")
    second = start("b")
    second.want("Mega Man X", "snes")
    with caplog.at_level(logging.ERROR, logger="romarr.store"):
        first.want("Space Hunter", "snes")
        first.want("Backoff Test Quest", "snes")
    assert stored_games(url) == ["Super Metroid", "Mega Man X"]
    assert first.taken_over and not second.taken_over
    assert len(caplog.records) == 1, "said once, not on every save"
    assert "Another ROMarr" in caplog.text


def test_a_caller_that_needs_the_save_is_told_it_failed(start):
    first = start("a")
    start("b")
    with pytest.raises(OSError, match="another ROMarr"):
        first.update_settings({"max_queue": 900})


def test_what_the_earlier_instance_saved_during_the_start_is_kept(start, url, tmp_path):
    """An update that overlaps two containers must not lose the last save."""
    first = start("a")
    first.want("Super Metroid", "snes")
    late = StateDatabase(parse_url(url))
    claim = late.claim

    def saved_just_before(seed=None):
        if not late._signature:
            first.want("Mega Man X", "snes")
        return claim(seed)

    late.claim = saved_just_before
    second = Store(tmp_path / "b" / "romarr.json", late)
    assert [w.game for w in second.wanted] == ["Super Metroid", "Mega Man X"]


def test_a_restart_after_a_crash_is_never_locked_out(start, url):
    """The old signature is still there; nothing has to expire first."""
    start("a").want("Super Metroid", "snes")
    again = start("a")
    again.want("Mega Man X", "snes")
    assert stored_games(url) == ["Super Metroid", "Mega Man X"]


@pytest.mark.parametrize("damaged", ["[1]", "{broken", ""])
def test_an_instance_that_cannot_read_the_state_leaves_the_owner_alone(start, url, tmp_path, damaged):
    """Starting from defaults here would lock out the one with the good copy."""
    first = start("a")
    first.want("Super Metroid", "snes")
    StateDatabase(parse_url(url)).write(damaged)
    with pytest.raises(StateUnreadable):
        start("b")
    first.want("Mega Man X", "snes")
    assert stored_games(url) == ["Super Metroid", "Mega Man X"]


def test_an_update_that_fails_to_start_hands_the_database_back(start, url, tmp_path):
    """Its port is taken, so the running version must go on saving."""
    first = start("a")
    first.want("Super Metroid", "snes")
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        with pytest.raises(OSError):
            serve(port=taken.getsockname()[1], env={
                ENV_VAR: url, "ROMARR_DATA": str(tmp_path / "b" / "romarr.json"),
                "ROMARR_HOST": "127.0.0.1", "LIBRARY_PATH": str(tmp_path)})
    first.want("Mega Man X", "snes")
    assert not first.taken_over
    assert stored_games(url) == ["Super Metroid", "Mega Man X"]


@pytest.mark.parametrize("kind,code,claimed", [
    ("mysql", 1213, True), ("mysql", 1142, False), ("sqlite", 1213, False)])
def test_only_a_deadlock_is_tried_again(url, monkeypatch, kind, code, claimed):
    """MariaDB ends one of two first claims; a refused permission stays refused."""
    db = StateDatabase(parse_url(url))
    monkeypatch.setattr("romarr.state_db.time.sleep", lambda seconds: None)
    monkeypatch.setattr(db, "url", replace(db.url, kind=kind))
    answers = [RuntimeError(code, "from the server"), "{}"]

    def transaction(work):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(db, "_transaction", transaction)
    if claimed:
        assert db.claim() == "{}"
    else:
        with pytest.raises(RuntimeError):
            db.claim()
    monkeypatch.setattr(StateDatabase, "_starting", None)


def test_a_claim_whose_answer_was_lost_is_still_handed_back(start, url, tmp_path):
    """The server committed and the connection dropped before it could say so."""
    first = start("a")
    StateDatabase.start_finished()
    first.want("Super Metroid", "snes")
    lossy = StateDatabase(parse_url(url))
    connect = lossy._connect

    class LostAnswer:
        def __init__(self):
            self._con = connect()

        def __getattr__(self, name):
            return getattr(self._con, name)

        def commit(self):
            self._con.commit()
            raise ConnectionError("server closed the connection unexpectedly")

    lossy._connect = LostAnswer
    with pytest.raises(StateUnreadable):
        Store(tmp_path / "b" / "romarr.json", lossy)
    lossy._connect = connect
    StateDatabase.start_failed()
    first.want("Mega Man X", "snes")
    assert stored_games(url) == ["Super Metroid", "Mega Man X"]


def test_a_failed_start_that_had_to_reload_hands_back_to_the_right_instance(start, url, tmp_path):
    first = start("a")
    first.want("Super Metroid", "snes")
    late = StateDatabase(parse_url(url))
    claim, saves = late.claim, ["Mega Man X"]

    def overtaken(seed=None):
        if saves:
            first.want(saves.pop(), "snes")
        return claim(seed)

    late.claim = overtaken
    second = Store(tmp_path / "b" / "romarr.json", late)
    assert [w.game for w in second.wanted] == ["Super Metroid", "Mega Man X"]
    StateDatabase.start_failed()
    first.want("Space Hunter", "snes")
    assert stored_games(url) == ["Super Metroid", "Mega Man X", "Space Hunter"]


def test_overlapping_failed_starts_leave_the_running_instance_in_charge(start, url):
    """B and C both claim, then both fail, in either order."""
    for order in ((0, 1), (1, 0)):
        running = start("a")
        StateDatabase.start_finished()
        failing = []
        for name in ("b", "c"):
            start(name)
            failing.append(StateDatabase._starting)
        for which in order:
            StateDatabase._starting = failing[which]
            StateDatabase.start_failed()
        assert running.replaced() is False
        running.want(f"Game {order}", "snes")
        assert f"Game {order}" in stored_games(url)


def test_a_failed_start_does_not_disturb_one_that_succeeded(start):
    start("a")
    StateDatabase.start_finished()
    start("b")
    failing = StateDatabase._starting
    newest = start("c")
    StateDatabase.start_finished()
    StateDatabase._starting = failing
    StateDatabase.start_failed()
    assert newest.replaced() is False


def test_claiming_again_never_takes_the_database_from_a_later_instance(url):
    """A start that has to read again claims twice; another may have started in between."""
    first, later = StateDatabase(parse_url(url)), StateDatabase(parse_url(url))
    first.claim()
    later.claim()
    StateDatabase.start_finished()
    first.claim()
    assert later.owned() and not first.owned()


def test_nothing_is_given_back_once_it_is_running(start):
    """An error long after the start must not wake the version it replaced."""
    first = start("a")
    second = start("b")
    StateDatabase.start_finished()
    StateDatabase.start_failed()
    assert first.replaced() is True and second.replaced() is False


@pytest.mark.parametrize("fails", ["load_dats_in_background", "discord"])
def test_a_failure_after_the_port_is_bound_still_gives_it_back(start, url, tmp_path, monkeypatch, fails):
    running = start("a")
    StateDatabase.start_finished()

    def refuse(*args, **kwargs):
        raise RuntimeError("can't start new thread")

    if fails == "discord":
        monkeypatch.setattr("romarr.discord_bot.DiscordBot.start", refuse)
    else:
        monkeypatch.setattr(ROMarr, "load_dats_in_background", refuse)
    with pytest.raises(RuntimeError):
        serve(port=0, env={ENV_VAR: url, "ROMARR_DATA": str(tmp_path / "b" / "romarr.json"),
                           "ROMARR_HOST": "127.0.0.1", "LIBRARY_PATH": str(tmp_path)})
    assert running.replaced() is False


def test_unusable_rows_are_never_copied_into_an_empty_database(url, tmp_path):
    """Repairing the file has to be enough to start."""
    path = tmp_path / "romarr.json"
    path.write_text('{"settings": {}, "wanted": [{}]}', encoding="utf-8")
    with pytest.raises(TypeError):
        Store(path, StateDatabase(parse_url(url)))
    assert StateDatabase(parse_url(url)).read() is None
    path.write_text('{"settings": {}, "wanted": [{"game": "Super Metroid", "platform": "snes"}]}',
                    encoding="utf-8")
    assert [w.game for w in Store(path, StateDatabase(parse_url(url))).wanted] == ["Super Metroid"]


def test_a_job_already_running_does_not_hand_off_after_a_takeover(tmp_path, url, start):
    service = ROMarr(env={ENV_VAR: url, "ROMARR_DATA": str(tmp_path / "a" / "romarr.json"),
                          "LIBRARY_PATH": str(tmp_path)})
    service.scheduler.stop()
    start("b")
    assert service.store.taken_over is False, "nothing has told it yet"
    assert not service._automatic_downloads_allowed()


@pytest.mark.parametrize("during", ["search", "pacing"])
def test_a_takeover_while_a_grab_waits_stops_the_hand_off(tmp_path, url, start, monkeypatch, during):
    service = ROMarr(env={ENV_VAR: url, "ROMARR_DATA": str(tmp_path / "a" / "romarr.json"),
                          "LIBRARY_PATH": str(tmp_path)})
    service.scheduler.stop()
    monkeypatch.setattr(service, "downloads_allowed", lambda: True)
    client = SABnzbd(SabConfig("http://sab:8080", "k"))
    client.add = Mock(return_value=True)
    service.clients = [client]
    pick = Release(title="Super Metroid (USA)", size=3_000_000, seeders=0, categories=(1030,),
                   download_url="http://indexer.example/1.nzb", indexer="Busy Indexer",
                   protocol="usenet")
    service.store.put_seerr_request(SeerrRequest(
        external_request_id="r1", platform="snes", game="Super Metroid", status="searching"))
    taken = []

    def take_over():
        if not taken:
            taken.append(start("b"))

    def search(*_args, **_kwargs):
        take_over()
        return [pick]

    if during == "search":
        monkeypatch.setattr(service, "_search_releases", search)
        out = service._automatic_request("Super Metroid", "snes", "r1")
    else:
        monkeypatch.setattr(service.grab_pacer, "wait", lambda _url: take_over())
        out = service._automatic_grab(pick, "Super Metroid", "snes")
    assert taken and not out["ok"]
    assert "taken over" in out["error"]
    client.add.assert_not_called()
    assert service.queue == []
    assert service.store.get_seerr_request("r1").status == "searching", "it can still be sent"


def test_a_first_move_never_replaces_what_another_instance_has_saved(start, url, tmp_path):
    """Both find the database empty; the one that saves first keeps its state."""
    Store(tmp_path / "old.json", None).want("Super Metroid", "snes")
    mover = StateDatabase(parse_url(url))
    read, others = mover.read, ["Mega Man X"]

    def read_then_overtaken():
        text = read()
        if others:
            start("a").want(others.pop(), "snes")
        return text

    mover.read = read_then_overtaken
    moved = Store(tmp_path / "old.json", mover)
    assert [w.game for w in moved.wanted] == ["Mega Man X"]
    assert stored_games(url) == ["Mega Man X"]


def test_a_database_from_an_older_version_is_taken_over_unchanged(start, url, tmp_path):
    """1.30.2 wrote one row and knows nothing of owners or tables."""
    Store(tmp_path / "old.json", None).want("Super Metroid", "snes")
    StateDatabase(parse_url(url)).write((tmp_path / "old.json").read_text(encoding="utf-8"))
    con = sqlite3.connect(tmp_path / "shared.db")
    before = con.execute("SELECT id, body FROM romarr_state").fetchall()
    assert [row[0] for row in before] == ["state"]
    updated = start("b")
    assert [w.game for w in updated.wanted] == ["Super Metroid"]
    # What an older version reads is still there, in the same place.
    assert con.execute("SELECT id, body FROM romarr_state WHERE id = 'state'").fetchall() == before
    con.close()


def test_the_first_move_from_the_json_file_still_works(tmp_path, url):
    Store(tmp_path / "romarr.json", None).want("Super Metroid", "snes")
    moved = Store(tmp_path / "romarr.json", StateDatabase(parse_url(url)))
    moved.want("Mega Man X", "snes")
    assert stored_games(url) == ["Super Metroid", "Mega Man X"]
    assert [w.game for w in Store(tmp_path / "romarr.json", None).wanted] == ["Super Metroid"]


def test_a_replaced_instance_stops_its_scheduled_work_and_says_why(tmp_path, url, start):
    service = ROMarr(env={ENV_VAR: url, "ROMARR_DATA": str(tmp_path / "a" / "romarr.json"),
                          "LIBRARY_PATH": str(tmp_path)})
    service.scheduler.stop()
    ran = []
    service.scheduler._jobs.clear()
    service.scheduler.add("Job", "A job", lambda: 1, lambda: ran.append(1))
    job = service.scheduler._jobs[0]
    service.scheduler._run_scheduled(job)
    assert ran == [1]
    assert service._automatic_downloads_allowed()
    assert service.storage_status()["taken_over"] is False
    start("b")
    job._last_started = None
    service.scheduler._run_scheduled(job)
    assert ran == [1], "it noticed before doing anything, not after a save failed"
    assert not service._automatic_downloads_allowed()
    assert service.storage_status()["taken_over"] is True
    # The newer one could not start after all.
    StateDatabase.start_failed()
    service.scheduler._run_scheduled(job)
    assert ran == [1, 1]
    assert service._automatic_downloads_allowed()


def test_an_outage_is_not_mistaken_for_a_new_owner(start, monkeypatch):
    store = start("a")
    monkeypatch.setattr(store.database, "owned", lambda: 1 / 0)
    assert store.replaced() is False


def test_the_status_line_says_it_is_not_saving():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = ui.JS.index("j('/api/v1/system/storage').then(")
    call = ui.JS[start:ui.JS.index(".catch(()=>{});", start) + len(".catch(()=>{});")]
    script = """
const assert = require('assert');
const line = {}, $ = () => line, activePage = 'general', opVer = 1;
let pageVersion = 1;
let taken = true;
const j = async () => ({state: 'PostgreSQL (db/romarr)', taken_over: taken, cache: {backend: 'memory'}});
const show = async () => { """ + call + """ await new Promise(r => setTimeout(r, 5)); return line.textContent; };
(async () => {
  assert((await show()).includes('Not saving'));
  taken = false;
  assert(!(await show()).includes('Not saving'));
  taken = true; pageVersion = 2;
  assert(!(await show()).includes('Not saving'), 'an answer for a page since left is dropped');
})().catch(err => { console.error(err); process.exit(1); });
"""
    res = subprocess.run([node, "-"], input=script, encoding="utf-8", capture_output=True, timeout=15, check=False)
    assert res.returncode == 0, res.stderr
