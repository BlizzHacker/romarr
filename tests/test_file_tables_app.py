"""ROMarr with its small files in a database: each feature, and a whole life of one install."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from romarr import builtin_plugins, chat_agent, handheld_sync
from romarr import library as lib
from romarr.app import ROMarr
from romarr.dat import DatIndex, parse_dat
from romarr.state_db import StateDatabase
from romarr.state_tables import write_files
from tests._databases import database_url  # noqa: F401 - a fixture

BODY = b"verified-rom-bytes-" + b"y" * 512
USER = chat_agent.user_key("owner")
PRESET = {"name": "my deck", "target": "deck", "mapping": "roms-onion"}


@pytest.fixture
def start(tmp_path, database_url):  # noqa: F811
    """Start ROMarr in one data folder, with the database or without."""
    opened = []

    def _start(database: bool = True) -> ROMarr:
        env = {"ROMARR_DATA": str(tmp_path / "config" / "romarr.json"), "LIBRARY_KIND": "folder",
               "LIBRARY_PATH": str(tmp_path / "roms")}
        if database:
            env["ROMARR_DATABASE_URL"] = database_url
        service = ROMarr(env)
        StateDatabase.start_finished()
        opened.append(service)
        service.dats = DatIndex()
        service.dats.add(parse_dat(
            '<datafile><header><name>Test</name></header><game name="Mega Man X (USA)">'
            f'<rom name="Mega Man X (USA).sfc" size="{len(BODY)}" '
            f'sha1="{hashlib.sha1(BODY).hexdigest()}"/></game></datafile>'))
        return service
    (tmp_path / "roms" / "snes").mkdir(parents=True)
    (tmp_path / "config").mkdir()
    yield _start
    for service in opened:
        service.close()
        if service.store.database is not None:
            service.store.database.close()


@pytest.fixture
def outage(monkeypatch):
    """Take a service's database away."""
    def _outage(service) -> None:
        def refuse():
            raise RuntimeError("postgresql://romarr:hunter2@db")
        monkeypatch.setattr(service.store.database, "_connect", refuse)
        service.store.database.close()
    return _outage


def presets(service) -> handheld_sync.HandheldSync:
    service.store.settings["builtin_plugins"] = builtin_plugins.set_enabled(
        service.store.settings, "handheld-sync", True)
    return handheld_sync.get(service)


def ledger(service):
    from romarr.save_sync import Ledger
    return Ledger(Path(service.store.path).parent / "save-sync" / "ledger.json", service.save_ledger)


def use(service, tag: str) -> None:
    """Leave something in each of the files."""
    service.hashes.add(hashlib.sha1(tag.encode()).hexdigest(), f"Super Metroid {tag}", "snes")
    service.hashes.save()
    service.netplay_invites.create_invite(game=f"Super Metroid {tag}")
    chat_agent.save_history(service, chat_agent.user_key(tag), [{"role": "user", "content": tag}])
    presets(service).save_preset({"kind": "project-rom", "preset": {**PRESET, "name": tag}})
    agreed = ledger(service)
    agreed.for_remote("romm")[f"saves/{tag}.srm"] = {"sha256": tag, "version": "1"}
    agreed.save()


def holds(service) -> dict:
    """What is in each of them."""
    return {"hashes": [vars(entry) for entry in service.hashes.entries()],
            "invites": [one["game"] for one in service.netplay_invites.list_invites()],
            "chats": {tag: chat_agent.load_history(service, chat_agent.user_key(tag))
                      for tag in ("one", "two", "three")},
            "presets": presets(service).presets(), "ledger": ledger(service).data}


def test_an_install_can_go_to_a_database_and_back(start, tmp_path, database_url):  # noqa: F811
    config = tmp_path / "config"
    plain = start(database=False)
    use(plain, "one")
    files = {path: path.read_bytes() for path in config.rglob("*.json")}
    stored = start()
    assert holds(stored) == holds(plain)
    assert {path: path.read_bytes() for path in files if path.name != "romarr.json"} == {
        path: body for path, body in files.items() if path.name != "romarr.json"}
    use(stored, "two")
    presets(stored).delete_preset({"kind": "project-rom", "name": "one"})
    now = holds(stored)
    written = write_files(tmp_path / "out", {"ROMARR_DATABASE_URL": database_url})
    stored.store.close()

    older = start(database=False)
    assert holds(older) == now
    exported = {Path(path).relative_to(tmp_path / "out") for path in written}
    assert {path.as_posix() for path in exported} >= {
        "romarr.json", "romarr-hashes.json", "netplay_invites.json", "save-sync/ledger.json",
        "handheld/presets/project-rom/two.json", f"chat/{chat_agent.user_key('two')}.json"}
    for path in exported - {Path("romarr.json")}:
        assert json.loads((tmp_path / "out" / path).read_text(encoding="utf-8")) == json.loads(
            (config / path).read_text(encoding="utf-8")), path

    use(older, "three")
    chat_agent.clear_history(older, chat_agent.user_key("one"))
    presets(older).delete_preset({"kind": "project-rom", "name": "two"})
    for path in config.rglob("*.json"):
        os.utime(path, (time.time() + 5,) * 2)
    now = holds(older)
    assert now["chats"]["one"] == [] and now["chats"]["two"]
    assert holds(start()) == now


def test_a_damaged_file_stops_only_its_own_feature(start, tmp_path, caplog):
    config = tmp_path / "config"
    chat = config / "chat" / f"{USER}.json"
    for path in (config / "netplay_invites.json", config / "save-sync" / "ledger.json", chat,
                 config / "handheld" / "presets" / "deploy-rom" / "bad.json"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{", encoding="utf-8")
    service = start()
    for name in ("netplay_invites.json", "ledger.json", chat.name, "bad.json"):
        assert name in caplog.text
    for ask in (service.netplay_invites.list_invites, lambda: ledger(service),
                lambda: chat_agent.load_history(service, USER)):
        with pytest.raises(OSError):
            ask()
    with pytest.raises(handheld_sync.SyncError, match="cannot be read"):
        presets(service).preset("deploy-rom", "bad")
    presets(service).save_preset({"kind": "project-rom", "preset": PRESET})
    assert [one["name"] for one in presets(service).presets("project-rom")["project-rom"]] == ["my deck"]
    service.store.want("Super Metroid", "snes")
    service.store.close()
    assert chat.read_text(encoding="utf-8") == "{"
    assert (config / "netplay_invites.json").read_text(encoding="utf-8") == "{"


# -- reconcile ----------------------------------------------------------------------


def test_a_reconcile_reads_each_file_once(start, tmp_path, monkeypatch):
    rom = tmp_path / "roms" / "snes" / "Rockman.smc"
    rom.write_bytes(BODY)
    (tmp_path / "roms" / "snes" / "other.smc").write_bytes(b"x")
    service = start()
    service.store.want("Something Else", "snes")
    read = []
    source = lib._source_for
    monkeypatch.setattr(lib, "_source_for", lambda path, platform: read.append(path.name)
                        or source(path, platform))
    assert service.reconcile_platform("snes")["verified"] == 1
    assert sorted(read) == ["Rockman.smc", "other.smc"]
    read.clear()
    again = start()
    again.store.want("Mega Man X", "snes")
    assert again.reconcile_platform("snes")["count"] == 1 and read == []
    rom.write_bytes(BODY + b"changed")
    assert again.reconcile_platform("snes")["verified"] == 0 and read == ["Rockman.smc"]
    assert not (tmp_path / "config" / "reconcile-hashes.json").exists()


def test_a_reconcile_in_an_outage_reads_nothing(start, tmp_path, monkeypatch, outage):
    (tmp_path / "roms" / "snes" / "a.smc").write_bytes(BODY)
    service = start()
    service.store.want("Something Else", "snes")
    service.reconcile_platform("snes")
    monkeypatch.setattr(service, "_reconcile_file_hashes",
                        lambda *a, **k: pytest.fail("read the library again"))
    outage(service)
    with pytest.raises(OSError) as raised:
        service.reconcile_platform("snes")
    assert "hunter2" not in str(raised.value)


# -- chat -------------------------------------------------------------------------------


def test_a_chat_in_an_outage_ends_with_an_error_and_can_go_on(start, monkeypatch, outage, caplog):
    service = start()
    monkeypatch.setattr(chat_agent, "config", lambda service: {"enabled": True})
    monkeypatch.setattr(chat_agent, "_loop", lambda service, user, cfg, messages, **options: iter([
        messages.append({"role": "assistant", "content": "Hello"}) or {"type": "text", "delta": "Hello"}]))
    assert [event["type"] for event in chat_agent.chat(service, "owner", "one")] == ["text", "done"]
    outage(service)
    for _ in range(2):
        events = list(chat_agent.chat(service, "owner", "two"))
        assert [event["type"] for event in events] == ["error"]
        assert "could not be read" in events[0]["message"], "and not that one is still running"
    with pytest.raises(OSError):
        chat_agent.clear_history(service, USER)
    monkeypatch.undo()
    assert "hunter2" not in caplog.text
    assert [one["content"] for one in chat_agent.load_history(start(), USER)] == ["one", "Hello"]


def test_a_cleared_chat_is_gone_from_the_table_and_the_disk(start, tmp_path):
    chat_agent.save_history(start(database=False), USER, [{"role": "user", "content": "private"}])
    service = start()
    assert chat_agent.load_history(service, USER)
    chat_agent.clear_history(service, USER)
    assert chat_agent.load_history(service, USER) == []
    assert list((tmp_path / "config" / "chat").iterdir()) == []
    assert chat_agent.load_history(start(), USER) == []


# -- presets ------------------------------------------------------------------------------


def test_presets_can_be_renamed_copied_and_deleted(start):
    sync = presets(start())
    sync.save_preset({"kind": "project-rom", "preset": PRESET})
    sync.save_preset({"kind": "project-rom", "preset": {**PRESET, "name": "Anbernic"}})
    with pytest.raises(handheld_sync.SyncError, match="already exists"):
        sync.save_preset({"kind": "project-rom", "previous_name": "my deck",
                          "preset": {**PRESET, "name": "Anbernic"}})
    sync.save_preset({"kind": "project-rom", "previous_name": "my deck",
                      "preset": {**PRESET, "name": "deck 2"}})
    sync.copy_preset({"kind": "project-rom", "name": "deck 2", "new_name": "deck 3"})
    with pytest.raises(handheld_sync.SyncError, match="already exists"):
        sync.copy_preset({"kind": "project-rom", "name": "deck 2", "new_name": "deck 3"})
    sync.delete_preset({"kind": "project-rom", "name": "deck 2"})
    again = presets(start())
    assert [one["name"] for one in again.presets()["project-rom"]] == ["Anbernic", "deck 3"]
    assert again.preset("project-rom", "deck 3")["target"] == "deck"
    with pytest.raises(handheld_sync.SyncError, match="No project-rom preset"):
        again.preset("project-rom", "deck 2")
    with pytest.raises(handheld_sync.SyncError, match="kind must be one of"):
        again.delete_preset({"kind": "../x", "name": "deck 3"})


# -- save sync -------------------------------------------------------------------------------


def test_save_sync_in_an_outage_copies_nothing(start, tmp_path, outage, monkeypatch):
    """Without the ledger every save would look like a conflict."""
    from romarr.save_sync import FolderRemote, SaveFolders
    service = start()
    here, there = tmp_path / "saves", tmp_path / "there"
    for folder in (here, there / "saves"):
        folder.mkdir(parents=True)
    old = (time.time() - 60,) * 2
    (here / "a.srm").write_bytes(b"1")
    os.utime(here / "a.srm", old)
    service.store.settings["save_sync_enabled"] = True
    remote = FolderRemote(there, settle=0)
    monkeypatch.setattr(service, "save_sync_remotes", lambda: ([remote], []))
    monkeypatch.setattr(service, "save_folders",
                        lambda: SaveFolders({"saves": here}, tmp_path / "backups"))
    assert service.save_sync_run()["ok"]
    assert ledger(start()).data[remote.id]["saves/a.srm"]["sha256"] == hashlib.sha256(b"1").hexdigest()
    (here / "b.srm").write_bytes(b"2")
    os.utime(here / "b.srm", old)
    last = start()
    last.store.settings["save_sync_enabled"] = True
    monkeypatch.setattr(last, "save_sync_remotes", lambda: ([remote], []))
    monkeypatch.setattr(last, "save_folders",
                        lambda: SaveFolders({"saves": here}, tmp_path / "backups"))
    outage(last)
    result = last.save_sync_run()
    assert not result["ok"] and "database" in result["error"] and "hunter2" not in result["error"]
    assert not (there / "saves" / "b.srm").exists()
