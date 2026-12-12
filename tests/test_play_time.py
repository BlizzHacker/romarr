"""Native process, authenticated browser leases and journal duration regressions."""
from __future__ import annotations

import datetime
import sqlite3
import sys
import threading
import time
from http.server import ThreadingHTTPServer

import pytest
import requests

from romarr.app import ROMarr, make_handler
from romarr.backlog import BacklogStore
from romarr.clients import Romm, RommConfig
from romarr.libraries import Game
from romarr.play_journal import PlayJournal
from romarr.play_time import PlayTime, BROWSER_LEASE


@pytest.fixture
def timed(tmp_path):
    db = tmp_path / "backlog.db"
    journal = PlayJournal(db, tmp_path / "screenshots")
    now = [0.0]
    enabled = [True]
    clock = PlayTime(lambda: journal, lambda: enabled[0], clock=lambda: now[0])
    return journal, clock, now, enabled


def test_browser_abandonment_only_counts_pulse_intervals_and_never_twice(timed):
    journal, clock, now, enabled = timed
    token = clock.open_browser("Çhọc Game", "snes")
    now[0] = 15
    assert clock.browser_event(token, closed=False, credit=True)
    now[0] = 30
    assert clock.browser_event(token, closed=False, credit=True)
    now[0] += BROWSER_LEASE + 50000
    assert "1 expired" in clock.expire()
    assert not clock.browser_event(token, closed=True, credit=True)
    [row] = journal.entries(journal.key(title="Çhọc Game", platform="snes"))
    assert row["seconds"] == 30 and row["source"] == "browser"

    token = clock.open_browser("Away", "snes")
    now[0] += 9
    assert clock.browser_event(token, closed=True, credit=False)
    assert not journal.entries(journal.key(title="Away", platform="snes"))

    another = clock.open_browser("disabled", "snes")
    enabled[0] = False
    now[0] += 3
    assert not clock.browser_event(another, closed=True, credit=True)
    assert not journal.entries("snes:disabled")


def test_visible_close_counts_last_short_interval_but_restart_does_not(timed):
    journal, clock, now, enabled = timed
    token = clock.open_browser("Runner", "gba")
    now[0] = 3
    assert clock.browser_event(token, closed=True, credit=True)
    assert not clock.browser_event(token, closed=True, credit=True)
    assert journal.summary("gba:runner")["seconds"] == 3
    new = PlayTime(lambda: journal, lambda: enabled[0], clock=lambda: now[0])
    assert not new.browser_event(token, closed=True, credit=True)


def test_legacy_notes_duration_and_unicode_never_played(timed):
    journal, clock, now, _ = timed
    db = journal.db_path
    backlog = BacklogStore(db)
    backlog.upsert(game_key="42", title="Çhọc Game", platform="snes")
    backlog.upsert(title="Notes only", platform="snes")
    note = journal.add_entry(title="Notes only", platform="snes", note="not started")
    assert "source" not in note and "seconds" not in note
    token = clock.open_browser("Çhọc Game", "snes")
    now[0] = 3
    assert clock.browser_event(token, closed=True, credit=True)
    manual = journal.add_entry(title="Çhọc Game", platform="snes", minutes=60, note="story")
    assert journal.summary("snes:çhọc game") == {"seconds": 3603, "games": 1, "sessions": 2}
    assert backlog.list_entries(never_played=True)["items"][0]["title"] == "Notes only"
    assert backlog.spin_roulette([{"id":"42", "name":"Çhọc Game", "platform":"snes"}],
                                played_keys=journal.played_keys())["pick"]["title"] == "Notes only"
    journal.delete_entry(manual["id"])
    assert journal.totals()["minutes"] == 0


def test_existing_sqlite_journal_migrates_without_losing_manual_notes(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
          CREATE TABLE play_journal (id INTEGER PRIMARY KEY, game_key TEXT NOT NULL, title TEXT NOT NULL,
          platform TEXT NOT NULL, played_on TEXT NOT NULL, minutes INTEGER NOT NULL,
          note TEXT NOT NULL, created_at REAL NOT NULL);
          INSERT INTO play_journal VALUES (1,'snes:old','Old','snes','2024-01-03',18,'memo',1);
        """)
    journal = PlayJournal(path, tmp_path / "shots")
    [old] = journal.entries("snes:old")
    assert old == {"id":1, "game_key":"snes:old", "played_on":"2024-01-03", "minutes":18, "note":"memo"}
    journal.add_automatic(title="Old", platform="snes", played_on=datetime.date.today(),
                           seconds=12, source="native")
    assert PlayJournal(path, tmp_path / "shots").summary()["seconds"] == 1092


@pytest.fixture
def server(tmp_path):
    rom = tmp_path / "Local GBA.gba"
    rom.write_bytes(b"test fixture")
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "play-test",
                      "ROMM_URL": "https://romm.fixture"})
    service.store.settings["auto_play_time"] = True
    service.game_libraries = [
        ({"id": "romm", "name": "RomM", "url": "https://romm.fixture"},
         Romm(RommConfig(base_url="https://romm.fixture"))),
    ]
    service._library_cache = ([
        Game("77", "Browser Game", "Nintendo Game Boy Advance", source="RomM", library_id="romm", platform_slug="gba"),
        Game(str(rom), "Local Named Game", "gba", source="Folder", library_id="folder",
             local_path=str(rom)),
    ], 0, "")
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as httpd:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with requests.Session() as session:
                session.headers["X-Api-Key"] = "play-test"
                yield service, rom, session, f"http://127.0.0.1:{httpd.server_address[1]}/api/v1"
        finally:
            httpd.shutdown()


def test_browser_events_are_authenticated_and_bound_to_cached_origin(server):
    service, _, session, url = server
    now = [0]
    service.play_time.clock = lambda: now[0]
    path = url + "/backlog/browser-play"
    body = {"action":"begin", "target":"https://romm.fixture", "rom_id":"77", "title":"Fake"}
    assert requests.post(path, json=body, timeout=5).status_code == 401
    assert session.post(path, json=body, headers={"Sec-Fetch-Site":"cross-site"}, timeout=5).status_code == 403
    assert session.post(path, json={**body, "target":"https://other.fixture"}, timeout=5).json() == {"tracked":False}
    response = session.post(path, json=body, timeout=5).json()
    assert response["tracked"] and len(response["token"]) == 32
    now[0] += 17
    session.post(path, json={"action":"end", "credit":True, "token":response["token"]}, timeout=5).raise_for_status()
    summary = session.get(url + "/backlog/journal", params={"title":"Browser Game","platform":"gba"}, timeout=5).json()
    assert summary["play_time"]["seconds"] == 17 and summary["entries"][0]["source"] == "browser"
    assert session.get(url + "/stats", timeout=5).json()["play_time"]["seconds"] == 17


def test_real_native_subprocess_closure_records_named_game_and_preserves_discord(server, monkeypatch):
    from romarr import discord_presence, runtime_setup
    service, rom, session, url = server
    called = []
    monkeypatch.setattr(discord_presence, "on_launch", lambda *args: called.append(args))
    fake = {"command": [sys.executable, "-c", "import time; time.sleep(2.1)"],
            "cwd": str(rom.parent)}
    monkeypatch.setattr(runtime_setup.RuntimeSetupManager, "build_launch_command", lambda *a, **kw:fake)
    payload = {"platform":"gba", "rom_path":str(rom)}
    dry = session.post(url + "/systems/launch", json={**payload, "dry_run":True}, timeout=5).json()
    assert dry["dry_run"] and not called
    assert service.play_journal().summary()["seconds"] == 0
    launch = session.post(url + "/systems/launch", json=payload, timeout=5).json()
    assert launch["launched"] and len(called) == 1
    assert called[0][1] == "Local GBA"  # preserve the preexisting Discord display name
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        result = service.play_journal().entries("gba:local named game")
        if result:
            break
        time.sleep(0.025)
    assert len(result) == 1 and result[0]["source"] == "native"
    assert 2 <= result[0]["seconds"] <= 4
