"""Game saves synced between devices: linked ROMarrs, RomM and shared folders.

The promises proven here: a save changed on one side reaches the other; a
save changed on both sides is a conflict that keeps both copies; nothing is
ever deleted; anything replaced is backed up first and can be put back; and
a linked ROMarr can only touch saves when the owner allowed it.
"""

from __future__ import annotations

import os
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

from romarr import save_sync
from romarr.save_sync import (Entry, FolderRemote, Ledger, RommRemote, SaveConflict,
                              SaveFolders, game_stem, is_rommable, plan, serve_put,
                              sync_once)

OLD = time.time() - 3600


def _folders(root: Path) -> SaveFolders:
    return SaveFolders({"saves": root / "saves", "states": root / "states"}, root / "data")


def _write(path: Path, data: bytes, mtime: float = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


def _entry(sha: str, mtime: float = 0.0) -> Entry:
    return Entry("saves/x.srm", 1, mtime, sha, sha)


# -- the decision table -------------------------------------------------------------

def test_plan_moves_each_file_the_way_only_one_side_changed():
    local = {"saves/a.srm": _entry("A"), "saves/b.srm": _entry("B2"),
             "saves/c.srm": _entry("C"), "saves/d.srm": _entry("D")}
    remote = {"saves/b.srm": _entry("B"), "saves/c.srm": _entry("C2"),
              "saves/d.srm": _entry("D"), "saves/e.srm": _entry("E")}
    base = {"saves/b.srm": "B", "saves/c.srm": "C"}
    ops = {a.key: a.op for a in plan(local, remote, base)}
    assert ops == {"saves/a.srm": "upload", "saves/b.srm": "upload",
                   "saves/c.srm": "download", "saves/d.srm": "same",
                   "saves/e.srm": "download"}


def test_plan_calls_a_change_on_both_sides_a_conflict_and_the_newer_wins():
    local = {"saves/x.srm": _entry("L", mtime=200)}
    remote = {"saves/x.srm": _entry("R", mtime=100)}
    [action] = plan(local, remote, {"saves/x.srm": "BASE"})
    assert (action.op, action.winner) == ("conflict", "local")
    [action] = plan(local, {"saves/x.srm": _entry("R", mtime=300)}, {})
    assert (action.op, action.winner) == ("conflict", "remote"), (
        "two different files never agreed on are a conflict too")


def test_game_stem_and_what_romm_takes():
    assert game_stem("Chrono Trigger (USA).srm") == "Chrono Trigger (USA)"
    assert game_stem("Chrono Trigger (USA).state1") == "Chrono Trigger (USA)"
    assert game_stem("Chrono Trigger (USA).state.auto") == "Chrono Trigger (USA)"
    assert is_rommable("saves", "Zelda.srm")
    assert not is_rommable("saves", "Zelda.png")
    assert is_rommable("states", "Zelda.state3")
    assert not is_rommable("states", "Zelda.srm")


def test_a_path_from_the_other_side_cannot_leave_the_save_folders(tmp_path):
    folders = _folders(tmp_path)
    for bad in ("../x.srm", "saves/../../x.srm", "config/retroarch.cfg", "saves", "/etc/passwd"):
        with pytest.raises(ValueError):
            folders.path_of(bad)


# -- a shared folder, end to end ------------------------------------------------------

def test_two_devices_meet_through_a_shared_folder(tmp_path):
    share = tmp_path / "share"
    share.mkdir()
    phone, tablet = _folders(tmp_path / "phone"), _folders(tmp_path / "tablet")
    ledgers = [Ledger(tmp_path / "phone.json"), Ledger(tmp_path / "tablet.json")]
    _write(tmp_path / "phone" / "saves" / "snes" / "Zelda.srm", b"phone save 1")

    sync_once(phone, FolderRemote(share), ledgers[0], settle=0)
    report = sync_once(tablet, FolderRemote(share), ledgers[1], settle=0)
    assert report.downloaded == ["saves/snes/Zelda.srm"]
    assert (tmp_path / "tablet" / "saves" / "snes" / "Zelda.srm").read_bytes() == b"phone save 1"

    # The tablet plays on; the phone gets the newer save, and its old one is backed up.
    _write(tmp_path / "tablet" / "saves" / "snes" / "Zelda.srm", b"tablet save 2", OLD + 60)
    sync_once(tablet, FolderRemote(share), ledgers[1], settle=0)
    report = sync_once(phone, FolderRemote(share), ledgers[0], settle=0)
    assert report.downloaded == ["saves/snes/Zelda.srm"] and not report.conflicts
    assert (tmp_path / "phone" / "saves" / "snes" / "Zelda.srm").read_bytes() == b"tablet save 2"
    kept = phone.backups()
    assert [b["path"] for b in kept] == ["saves/snes/Zelda.srm"]
    assert (phone.backup_root / kept[0]["id"]).read_bytes() == b"phone save 1"

    # Nothing changed: nothing moves.
    report = sync_once(phone, FolderRemote(share), ledgers[0], settle=0)
    assert (report.uploaded, report.downloaded, report.unchanged) == ([], [], 1)


def test_a_save_changed_on_both_sides_keeps_both_copies(tmp_path):
    share = tmp_path / "share"
    share.mkdir()
    device = _folders(tmp_path / "pc")
    ledger = Ledger(tmp_path / "ledger.json")
    _write(tmp_path / "pc" / "saves" / "Metroid.srm", b"start")
    sync_once(device, FolderRemote(share), ledger, settle=0)

    _write(tmp_path / "pc" / "saves" / "Metroid.srm", b"pc progress", OLD + 100)
    _write(share / "saves" / "Metroid.srm", b"other progress", OLD + 200)
    report = sync_once(device, FolderRemote(share), ledger, settle=0)
    assert [c["path"] for c in report.conflicts] == ["saves/Metroid.srm"]
    assert report.conflicts[0]["kept"] == "Shared folder", "the newer copy wins"
    assert (tmp_path / "pc" / "saves" / "Metroid.srm").read_bytes() == b"other progress"
    kept = {(device.backup_root / b["id"]).read_bytes() for b in device.backups()}
    assert {b"pc progress", b"other progress"} <= kept, "both copies are kept"

    # The losing copy can be put back, and the save it replaces is kept too.
    mine = next(b for b in device.backups()
                if (device.backup_root / b["id"]).read_bytes() == b"pc progress")
    device.restore(mine["id"])
    assert (tmp_path / "pc" / "saves" / "Metroid.srm").read_bytes() == b"pc progress"
    assert any((device.backup_root / b["id"]).read_bytes() == b"other progress"
               for b in device.backups())


def test_deleting_a_save_is_never_synced(tmp_path):
    share = tmp_path / "share"
    share.mkdir()
    device = _folders(tmp_path / "pc")
    ledger = Ledger(tmp_path / "ledger.json")
    save = _write(tmp_path / "pc" / "saves" / "Kirby.srm", b"kirby")
    sync_once(device, FolderRemote(share), ledger, settle=0)
    save.unlink()
    report = sync_once(device, FolderRemote(share), ledger, settle=0)
    assert report.downloaded == ["saves/Kirby.srm"], "a missing save comes back"
    assert (share / "saves" / "Kirby.srm").read_bytes() == b"kirby"


def test_a_save_still_being_written_waits(tmp_path):
    device = _folders(tmp_path / "pc")
    _write(tmp_path / "pc" / "saves" / "Live.srm", b"x", time.time())
    found, skipped = device.scan(settle=5)
    assert not found and skipped == ["saves/Live.srm: still being written"]


def test_backups_are_capped_per_file(tmp_path):
    device = _folders(tmp_path / "pc")
    for n in range(save_sync.BACKUPS_PER_FILE + 5):
        device.backup("RomM", "saves/a.srm", f"v{n}".encode())
    assert len(device.backups()) == save_sync.BACKUPS_PER_FILE


def test_serve_put_refuses_a_stale_upload(tmp_path):
    device = _folders(tmp_path / "server")
    _write(tmp_path / "server" / "saves" / "a.srm", b"server copy")
    with pytest.raises(SaveConflict):
        serve_put(device, "saves/a.srm", b"from pc", mtime=OLD, claimed_sha="",
                  expected_sha=save_sync.sha256_bytes(b"something older"), label="PC")
    with pytest.raises(ValueError):
        serve_put(device, "saves/a.srm", b"from pc", mtime=OLD, claimed_sha="0" * 64,
                  expected_sha="", label="PC")
    serve_put(device, "saves/a.srm", b"from pc", mtime=OLD, claimed_sha="",
              expected_sha=save_sync.sha256_bytes(b"server copy"), label="PC")
    assert (tmp_path / "server" / "saves" / "a.srm").read_bytes() == b"from pc"
    assert [b["path"] for b in device.backups()] == ["saves/a.srm"]


# -- RomM -----------------------------------------------------------------------------

class _Response:
    def __init__(self, status=200, payload=None, content=b""):
        self.status_code, self._payload, self.content = status, payload, content
        self.ok = status < 400

    def json(self):
        return self._payload

    def iter_content(self, size=1):
        for start in range(0, len(self.content), size):
            yield self.content[start:start + size]

    def close(self):
        pass

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class _FakeRomm:
    """Just enough of RomM's saves and states API."""

    def __init__(self):
        self.saves = [{"id": 7, "rom_id": 3, "file_name": "Zelda (USA).srm",
                       "emulator": "snes9x", "file_size_bytes": 5,
                       "updated_at": "2026-12-01T10:00:00Z", "_data": b"argos"}]
        self.posts = []
        self.headers = []

    def get(self, url, headers=None, params=None, timeout=None, stream=False):
        self.headers.append(headers)
        path = url.split("://", 1)[1].split("/", 1)[1]
        if path == "api/saves":
            return _Response(payload=[{k: v for k, v in r.items() if k != "_data"}
                                      for r in self.saves])
        if path == "api/states":
            return _Response(payload={"items": []})
        if path.startswith("api/saves/") and path.endswith("/content"):
            row = next(r for r in self.saves if str(r["id"]) == path.split("/")[2])
            return _Response(content=row["_data"])
        if path == "api/roms":
            return _Response(payload={"items": [
                {"id": 3, "fs_name": "Zelda (USA).sfc", "fs_name_no_ext": "Zelda (USA)"},
                {"id": 4, "fs_name": "Metroid (USA).sfc", "fs_name_no_ext": "Metroid (USA)"}]})
        return _Response(404)

    def post(self, url, params=None, headers=None, files=None, timeout=None):
        (field, (name, data, _mime)), = files.items()
        self.posts.append((url.rsplit("/", 1)[1], dict(params), field, name, data))
        row = {"id": 100 + len(self.posts), "rom_id": params["rom_id"], "file_name": name,
               "emulator": params.get("emulator"), "file_size_bytes": len(data),
               "updated_at": f"2026-12-02T10:00:0{len(self.posts)}Z", "_data": data}
        self.saves = [r for r in self.saves if r["file_name"] != name] + [row]
        return _Response(payload={k: v for k, v in row.items() if k != "_data"})


def test_romm_saves_reach_this_device_and_new_ones_go_back(tmp_path):
    fake = _FakeRomm()
    romm = RommRemote("http://romm.test", lambda: "tok", session=fake)
    device = _folders(tmp_path / "pc")
    (tmp_path / "pc" / "saves" / "snes9x").mkdir(parents=True)
    _write(tmp_path / "pc" / "saves" / "Metroid (USA).srm", b"metroid")
    _write(tmp_path / "pc" / "saves" / "notes.txt", b"not a save RomM takes")
    ledger = Ledger(tmp_path / "ledger.json")

    report = sync_once(device, romm, ledger, settle=0)
    assert report.downloaded == ["saves/snes9x/Zelda (USA).srm"], (
        "a save from Argosy lands in the matching core folder")
    assert (tmp_path / "pc" / "saves" / "snes9x" / "Zelda (USA).srm").read_bytes() == b"argos"
    assert report.uploaded == ["saves/Metroid (USA).srm"]
    [(kind, params, field, name, data)] = fake.posts
    assert (kind, params, field, name, data) == (
        "saves", {"rom_id": 4}, "saveFile", "Metroid (USA).srm", b"metroid")
    assert fake.headers[0]["Authorization"] == "Bearer tok"

    # Played on this device: the new save goes to the same RomM game and emulator.
    _write(tmp_path / "pc" / "saves" / "snes9x" / "Zelda (USA).srm", b"pc zelda", OLD + 50)
    report = sync_once(device, romm, ledger, settle=0)
    assert report.uploaded == ["saves/snes9x/Zelda (USA).srm"] and not report.conflicts
    assert fake.posts[-1][1] == {"rom_id": 3, "emulator": "snes9x"}

    # Nothing changed: RomM's copies are not downloaded again.
    calls = len(fake.headers)
    report = sync_once(device, romm, ledger, settle=0)
    assert (report.uploaded, report.downloaded) == ([], [])
    assert len(fake.headers) - calls == 2, "only the two lists were read"


def test_romm_without_a_token_says_why(tmp_path):
    romm = RommRemote("http://romm.test", lambda: None, session=_FakeRomm())
    report = sync_once(_folders(tmp_path), romm, Ledger(tmp_path / "l.json"), settle=0)
    assert "assets" in report.error


# -- two real ROMarrs -------------------------------------------------------------------

@pytest.fixture
def pair(tmp_path, monkeypatch):
    """Borb is the owner's server; Ant is the owner's Windows PC."""
    from romarr.app import ROMarr, make_handler

    monkeypatch.delenv("ROMARR_DESKTOP", raising=False)
    borb = ROMarr({"ROMARR_DATA": str(tmp_path / "server" / "romarr.json"),
                   "LIBRARY_PATH": str(tmp_path / "server_roms"), "ROMARR_API_KEY": "bk"})
    ant = ROMarr({"ROMARR_DATA": str(tmp_path / "pc" / "romarr.json"),
                  "LIBRARY_PATH": str(tmp_path / "pc_roms"), "ROMARR_API_KEY": "ak"})
    borb.scheduler.stop()
    ant.scheduler.stop()
    servers = []
    try:
        # Each server is stopped at the end once it is serving, even when
        # the setup after it fails.
        for service in (borb, ant):
            srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
            try:
                threading.Thread(target=srv.serve_forever, daemon=True).start()
            except BaseException:
                srv.server_close()
                raise
            servers.append(srv)
        b_url, a_url = (f"http://127.0.0.1:{srv.server_port}" for srv in servers)
        borb.federation.url, ant.federation.url = b_url, a_url
        invite = borb.federation.invite("Server")
        ant_peer = ant.federation.redeem(invite.blob())
        borb_peer = borb.federation.accept(invite.peer_id, invite.secret, name="PC", url=a_url)
        borb.federation.confirm(borb_peer.peer_id)
        for service, side in ((borb, "server"), (ant, "pc")):
            service.save_sync_configure({"enabled": True,
                                         "saves_path": str(tmp_path / side / "my-saves"),
                                         "states_path": str(tmp_path / side / "my-states")})
        yield {"borb": borb, "ant": ant, "borb_peer": borb_peer, "ant_peer": ant_peer,
               "b_url": b_url, "a_url": a_url, "root": tmp_path}
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


def test_a_linked_romarr_needs_the_owners_permission(pair):
    ant_peer = pair["ant_peer"]
    url = pair["b_url"] + "/api/v1/peer/saves"
    assert requests.get(url, timeout=5).status_code == 401
    assert requests.get(url, headers=ant_peer.headers(), timeout=5).status_code == 403
    refused = requests.put(url, params={"path": "saves/x.srm"}, data=b"x",
                           headers=ant_peer.headers(), timeout=5)
    assert refused.status_code == 403
    assert not (pair["root"] / "server" / "my-saves" / "x.srm").exists()

    pair["ant"].federation.peers[ant_peer.peer_id].sync_saves = True
    result = pair["ant"].save_sync_run()
    assert not result["ok"] and "has not allowed save sync" in result["errors"][0]


def test_saves_sync_both_ways_between_linked_romarrs(pair):
    borb, ant, root = pair["borb"], pair["ant"], pair["root"]
    # The owner allows it on the server (Sharing > "They may keep their saves
    # here") and switches it on for the server on the PC.
    response = requests.post(pair["b_url"] + "/api/v1/peer/policy",
                             json={"peer_id": pair["borb_peer"].peer_id, "share_saves": True},
                             headers={"X-Api-Key": "bk"}, timeout=5)
    assert response.json()["share_saves"] is True
    response = requests.post(pair["a_url"] + "/api/v1/peer/policy",
                             json={"peer_id": pair["ant_peer"].peer_id, "sync_saves": True},
                             headers={"X-Api-Key": "ak"}, timeout=5)
    assert response.json()["sync_saves"] is True

    _write(root / "pc" / "my-saves" / "Chrono Trigger (USA).srm", b"pc save")
    _write(root / "server" / "my-states" / "duckstation" / "FF7.ss1", b"server state")
    result = ant.save_sync_run()
    assert result["ok"], result
    assert (root / "server" / "my-saves" / "Chrono Trigger (USA).srm").read_bytes() == b"pc save"
    assert (root / "pc" / "my-states" / "duckstation" / "FF7.ss1").read_bytes() == b"server state"

    # A newer save on the server comes down; the PC's old one is kept as a backup.
    _write(root / "server" / "my-saves" / "Chrono Trigger (USA).srm", b"server save 2", OLD + 30)
    assert ant.save_sync_run()["ok"]
    assert (root / "pc" / "my-saves" / "Chrono Trigger (USA).srm").read_bytes() == b"server save 2"
    status = requests.get(pair["a_url"] + "/api/v1/saves", headers={"X-Api-Key": "ak"},
                          timeout=5).json()
    assert status["last"]["downloaded"] == 1
    assert [p["name"] for p in status["peers"] if p["sync_saves"]] == ["Server"]
    [backup] = status["backups"]
    assert backup["path"] == "saves/Chrono Trigger (USA).srm"
    restored = requests.post(pair["a_url"] + "/api/v1/saves/restore", json={"id": backup["id"]},
                             headers={"X-Api-Key": "ak"}, timeout=5).json()
    assert restored["ok"]
    assert (root / "pc" / "my-saves" / "Chrono Trigger (USA).srm").read_bytes() == b"pc save"

    # The server never lost its own copy either: the PC's first save, which
    # its newer one replaced on the server, was not kept there because the
    # server wrote the newer one itself. Its own folder still holds it.
    assert (root / "server" / "my-saves" / "Chrono Trigger (USA).srm").read_bytes() == b"server save 2"
    assert borb.save_sync_status()["enabled"] is True


def test_save_sync_is_off_until_switched_on(tmp_path):
    from romarr.app import ROMarr
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json")})
    service.scheduler.stop()
    assert service.save_sync_status()["enabled"] is False
    assert service.save_sync_run() == {"ok": False, "error": "Save sync is off on this device."}
    assert service.save_sync_configure({"saves_path": "relative/path"})["ok"] is False
    assert service.save_sync_configure({"share_folder": str(tmp_path / "missing")})["ok"] is False


def test_a_retroarch_installed_outside_romarr_is_found_on_each_system(tmp_path):
    from romarr.save_sync import retroarch_folders
    home = tmp_path / "home"
    assert retroarch_folders(home=home, env={}) == []
    flatpak = home / ".var" / "app" / "org.libretro.RetroArch" / "config" / "retroarch"
    (flatpak / "saves").mkdir(parents=True)
    assert retroarch_folders(home=home, env={}) == [
        {"saves": flatpak / "saves", "states": flatpak / "states"}], "Linux Flatpak"
    windows = tmp_path / "AppData" / "Roaming" / "RetroArch"
    (windows / "saves").mkdir(parents=True)
    assert retroarch_folders(home=home, env={"APPDATA": str(tmp_path / "AppData" / "Roaming")})[-1] == {
        "saves": windows / "saves", "states": windows / "states"}, "Windows"
    native = home / ".config" / "retroarch"
    (native / "saves").mkdir(parents=True)
    assert retroarch_folders(home=home, env={})[0]["saves"] == native / "saves", (
        "the Linux package comes before Flatpak")


def test_save_folders_fall_back_to_an_installed_retroarch(tmp_path, monkeypatch):
    from romarr.app import ROMarr
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    if os.name == "nt":
        appdata = home / "AppData" / "Roaming"
        monkeypatch.setenv("APPDATA", str(appdata))
        expected = appdata / "RetroArch" / "saves"
    else:
        expected = home / ".config" / "retroarch" / "saves"
    expected.mkdir(parents=True)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "data" / "romarr.json")})
    service.scheduler.stop()
    assert service.save_folders().roots["saves"] == expected
    service.save_sync_configure({"saves_path": str(tmp_path / "chosen")})
    assert service.save_folders().roots["saves"] == tmp_path / "chosen", "a chosen folder wins"


# -- what the review of the first version found -------------------------------------------

def test_a_save_still_being_written_is_not_overwritten_by_an_older_copy(tmp_path):
    device = _folders(tmp_path / "pc")
    share = tmp_path / "share"
    _write(share / "saves" / "x.srm", b"old copy on the share")
    _write(tmp_path / "pc" / "saves" / "x.srm", b"the emulator just wrote this", time.time())
    report = sync_once(device, FolderRemote(share), Ledger(tmp_path / "l.json"), settle=60)
    assert (report.uploaded, report.downloaded) == ([], [])
    assert (tmp_path / "pc" / "saves" / "x.srm").read_bytes() == b"the emulator just wrote this"
    assert (share / "saves" / "x.srm").read_bytes() == b"old copy on the share"


def test_the_same_name_in_two_core_folders_is_left_alone_on_both_sides(tmp_path):
    fake = _FakeRomm()
    device = _folders(tmp_path / "pc")
    _write(tmp_path / "pc" / "saves" / "core-a" / "Zelda (USA).srm", b"a")
    _write(tmp_path / "pc" / "saves" / "core-b" / "Zelda (USA).srm", b"b")
    report = sync_once(device, RommRemote("http://romm.test", lambda: "tok", session=fake),
                       Ledger(tmp_path / "l.json"), settle=0)
    assert (report.uploaded, report.downloaded) == ([], [])
    assert (tmp_path / "pc" / "saves" / "core-a" / "Zelda (USA).srm").read_bytes() == b"a"
    assert (tmp_path / "pc" / "saves" / "core-b" / "Zelda (USA).srm").read_bytes() == b"b"
    assert not fake.posts
    assert any("two of your save folders" in line for line in report.skipped)


def test_a_download_never_replaces_a_save_written_while_it_was_fetched(tmp_path):
    device = _folders(tmp_path / "pc")
    share = tmp_path / "share"
    ledger = Ledger(tmp_path / "l.json")
    mine = _write(tmp_path / "pc" / "saves" / "x.srm", b"A")
    _write(share / "saves" / "x.srm", b"A")
    sync_once(device, FolderRemote(share), ledger, settle=0)
    _write(share / "saves" / "x.srm", b"B", OLD + 10)

    remote = FolderRemote(share)
    real_fetch = remote.fetch

    def fetch_while_playing(entry):
        _write(mine, b"C played meanwhile", OLD + 20)
        return real_fetch(entry)

    remote.fetch = fetch_while_playing
    report = sync_once(device, remote, ledger, settle=0)
    assert mine.read_bytes() == b"C played meanwhile"
    assert report.downloaded == [] and any("changed here" in line for line in report.skipped)
    # The next pass sees both changes and treats them as the conflict they are.
    report = sync_once(device, FolderRemote(share), ledger, settle=0)
    assert [c["path"] for c in report.conflicts] == ["saves/x.srm"]


def test_a_shared_folder_save_that_appears_mid_pass_is_not_replaced(tmp_path):
    share = tmp_path / "share"
    (share / "saves").mkdir(parents=True)
    remote = FolderRemote(share)
    _write(share / "saves" / "x.srm", b"another device got here first")
    with pytest.raises(SaveConflict):
        remote.put("saves/x.srm", b"mine", OLD, None, "")
    assert (share / "saves" / "x.srm").read_bytes() == b"another device got here first"


def test_oversized_saves_from_the_other_side_are_refused(tmp_path):
    with pytest.raises(ValueError):
        save_sync.read_limited([b"x" * 10, b"y" * 10], limit=15)
    assert save_sync.read_limited([b"ab", b"cd"], limit=15) == b"abcd"

    class Huge(FolderRemote):
        def list(self):
            found = super().list()
            for entry in found.values():
                entry.size = save_sync.MAX_SAVE_BYTES + 1
            return found

    share = tmp_path / "share"
    _write(share / "saves" / "big.srm", b"pretend this is huge")
    device = _folders(tmp_path / "pc")
    report = sync_once(device, Huge(share), Ledger(tmp_path / "l.json"), settle=0)
    assert report.downloaded == [] and not (tmp_path / "pc" / "saves" / "big.srm").exists()
    assert any("larger than" in line for line in report.skipped)


def test_a_file_name_romm_has_for_two_games_is_not_synced(tmp_path):
    fake = _FakeRomm()
    fake.saves.append({"id": 8, "rom_id": 9, "file_name": "Zelda (USA).srm",
                       "emulator": "snes9x", "file_size_bytes": 5,
                       "updated_at": "2026-12-03T10:00:00Z", "_data": b"other"})
    device = _folders(tmp_path / "pc")
    _write(tmp_path / "pc" / "saves" / "Zelda (USA).srm", b"mine")
    report = sync_once(device, RommRemote("http://romm.test", lambda: "tok", session=fake),
                       Ledger(tmp_path / "l.json"), settle=0)
    assert (report.uploaded, report.downloaded) == ([], [])
    assert (tmp_path / "pc" / "saves" / "Zelda (USA).srm").read_bytes() == b"mine"
    assert any("more than one game" in line for line in report.skipped)


def test_romm_save_changed_after_listing_is_not_replaced(tmp_path):
    fake = _FakeRomm()
    romm = RommRemote("http://romm.test", lambda: "tok", session=fake)
    [listed] = romm.list().values()
    fake.saves[0]["updated_at"] = "2026-12-05T10:00:00Z"     # Argosy uploaded meanwhile
    fake.saves[0]["_data"] = b"newer"
    with pytest.raises(SaveConflict):
        romm.put("saves/snes9x/Zelda (USA).srm", b"pc", OLD, listed, "")
    assert not fake.posts
    with pytest.raises(SaveConflict):
        romm.put("saves/Zelda (USA).srm", b"pc", OLD, None, "")
    assert not fake.posts


def test_backups_say_when_which_version_and_which_side(tmp_path):
    device = _folders(tmp_path / "pc")
    device.backup("Server", "saves/x.srm", b"here", reason="conflict-here")
    device.backup("Server", "saves/x.srm", b"there", reason="conflict-there")
    rows = device.backups()
    assert {r["side"] for r in rows} == {"this device", "other side"}
    assert all(len(r["version"]) == 12 and r["kept"].endswith("Z") for r in rows)


def test_a_cut_off_upload_is_not_stored(pair):
    import socket
    from urllib.parse import urlparse
    borb, root = pair["borb"], pair["root"]
    borb.federation.peers[pair["borb_peer"].peer_id].share_saves = True
    _write(root / "server" / "my-saves" / "x.srm", b"whole save")
    target = urlparse(pair["b_url"])
    headers = pair["ant_peer"].headers()
    request = (f"PUT /api/v1/peer/saves?path=saves/x.srm HTTP/1.1\r\nHost: x\r\n"
               + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
               + f"X-Save-Expected: {save_sync.sha256_bytes(b'whole save')}\r\n"
               + "Content-Length: 50\r\nConnection: close\r\n\r\n").encode() + b"cut"
    with socket.create_connection((target.hostname, target.port), timeout=5) as sock:
        sock.sendall(request)
        sock.shutdown(socket.SHUT_WR)
        answer = sock.recv(4096)
    assert b" 400 " in answer.split(b"\r\n", 1)[0]
    assert (root / "server" / "my-saves" / "x.srm").read_bytes() == b"whole save"


def test_a_declared_upload_over_the_limit_is_refused(pair):
    import socket
    from urllib.parse import urlparse
    borb, root = pair["borb"], pair["root"]
    borb.federation.peers[pair["borb_peer"].peer_id].share_saves = True
    _write(root / "server" / "my-saves" / "x.srm", b"whole save")
    target = urlparse(pair["b_url"])
    headers = pair["ant_peer"].headers()
    # Only the size is declared; the 413 comes before any body is stored.
    request = (f"PUT /api/v1/peer/saves?path=saves/x.srm HTTP/1.1\r\nHost: x\r\n"
               + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
               + f"Content-Length: {save_sync.MAX_SAVE_BYTES + 1}\r\nConnection: close\r\n\r\n").encode() + b"big"
    with socket.create_connection((target.hostname, target.port), timeout=5) as sock:
        sock.sendall(request)
        sock.shutdown(socket.SHUT_WR)
        answer = sock.recv(4096)
    assert b" 413 " in answer.split(b"\r\n", 1)[0]
    assert (root / "server" / "my-saves" / "x.srm").read_bytes() == b"whole save"


def test_without_hard_links_a_save_is_still_never_replaced(tmp_path, monkeypatch):
    def no_links(*_args, **_kw):
        raise PermissionError("this storage has no hard links")

    monkeypatch.setattr(save_sync.os, "link", no_links)
    target = tmp_path / "game.srm"
    save_sync._atomic_create(target, b"from the other device", None)
    assert target.read_bytes() == b"from the other device"
    # The emulator wrote a save with that name first: it is kept, not replaced.
    taken = tmp_path / "taken.srm"
    taken.write_bytes(b"made on this device")
    with pytest.raises(save_sync.SaveConflict):
        save_sync._atomic_create(taken, b"from the other device", None)
    assert taken.read_bytes() == b"made on this device"
    assert not [p for p in tmp_path.iterdir() if p.name not in {"game.srm", "taken.srm"}]


def test_save_syncs_started_together_run_once(tmp_path, monkeypatch):
    from romarr.app import ROMarr
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json")})
    service.scheduler.stop()
    (tmp_path / "share").mkdir()
    service.save_sync_configure({"enabled": True, "saves_path": str(tmp_path / "s"),
                                 "share_folder": str(tmp_path / "share")})
    release = threading.Event()
    passes = []

    def slow(**kw):
        passes.append(kw)
        release.wait(5)
        service._save_sync_slot().release()
        return {"ok": True, "errors": []}

    monkeypatch.setattr(service, "save_sync_run", slow)
    answers = [service.save_sync_start() for _ in range(5)]
    try:
        assert [a["started"] for a in answers] == [True, False, False, False, False]
        assert service.save_sync_running()
    finally:
        release.set()
    deadline = time.time() + 5
    while service.save_sync_running() and time.time() < deadline:
        time.sleep(0.02)
    assert passes == [{"reserved": True}]
    assert not service.save_sync_running()
    assert service.save_sync_start()["started"] is True


def test_the_tasks_page_can_start_a_save_sync(tmp_path):
    from romarr.app import ROMarr
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json")})
    service.scheduler.stop()
    assert "off" in service.run_command("SaveSync")["error"]
    service.save_sync_configure({"enabled": True, "saves_path": str(tmp_path / "s")})
    # Nothing to sync with is said on the Tasks page, not lost in the background.
    assert "Choose" in service.run_command("SaveSync")["error"]
    assert "Choose" in service.save_sync_status()["failed"]["error"]
    (tmp_path / "share").mkdir()
    service.save_sync_configure({"share_folder": str(tmp_path / "share")})
    assert "message" in service.run_command("SaveSync")


def test_a_removed_romm_library_is_not_synced_with(tmp_path):
    from romarr.app import ROMarr
    from romarr.clients import Romm
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json")})
    service.scheduler.stop()
    service.game_libraries = []
    service.romm = Romm.__new__(Romm)
    assert service._save_sync_romm() is None


def test_the_peer_save_upload_is_in_the_api_description():
    from romarr.openapi import spec
    operations = spec()["paths"]["/api/v1/peer/saves"]
    assert {"get", "put"} <= set(operations)
    assert operations["get"]["operationId"] != operations["put"]["operationId"]
    put = operations["put"]
    assert put["security"] == [{"PeerId": [], "PeerToken": []}]
    named = {(p["in"], p["name"]): p for p in put["parameters"]}
    assert named[("query", "path")]["required"] is True
    assert {("query", "mtime"), ("header", "X-Save-Sha256"),
            ("header", "X-Save-Expected")} <= set(named)
    schemes = spec()["components"]["securitySchemes"]
    assert schemes["PeerId"]["name"] == "X-Peer-Id"
    assert schemes["PeerToken"]["name"] == "X-Peer-Token"


def test_a_save_the_emulator_writes_just_before_the_swap_is_kept(tmp_path, monkeypatch):
    device = _folders(tmp_path / "pc")
    live = _write(tmp_path / "pc" / "saves" / "x.srm", b"A")
    real_replace = os.replace

    def emulator_writes_first(src, dst):
        # The emulator saves C after ROMarr read A, just before the move aside.
        if Path(src) == live:
            live.write_bytes(b"C")
        return real_replace(src, dst)

    monkeypatch.setattr(save_sync.os, "replace", emulator_writes_first)
    with pytest.raises(SaveConflict):
        device.write("saves/x.srm", b"B", None, label="Server",
                     expect=save_sync.sha256_bytes(b"A"))
    assert live.read_bytes() == b"C"
    assert not list(live.parent.glob(".save-*"))


def test_a_save_the_emulator_writes_just_after_the_move_is_kept(tmp_path, monkeypatch):
    device = _folders(tmp_path / "pc")
    live = _write(tmp_path / "pc" / "saves" / "x.srm", b"A")
    real_replace = os.replace

    def emulator_writes_after(src, dst):
        result = real_replace(src, dst)
        if Path(src) == live:
            live.write_bytes(b"D")   # the emulator saves again into the empty name
        return result

    monkeypatch.setattr(save_sync.os, "replace", emulator_writes_after)
    with pytest.raises(SaveConflict):
        device.write("saves/x.srm", b"B", None, label="Server",
                     expect=save_sync.sha256_bytes(b"A"))
    assert live.read_bytes() == b"D"
    [backup] = device.backups()
    assert (device.backup_root / backup["id"]).read_bytes() == b"A"
    assert not list(live.parent.glob(".save-*"))


def test_a_replaced_copy_does_not_hide_a_conflict_copy_of_the_same_bytes(tmp_path):
    device = _folders(tmp_path / "pc")
    device.backup("Server", "saves/x.srm", b"A")
    device.backup("Server", "saves/x.srm", b"A", reason="conflict-here")
    device.backup("Server", "saves/x.srm", b"A", reason="conflict-here")
    rows = device.backups()
    assert sorted((r["reason"], r["side"]) for r in rows) == [
        ("conflict", "this device"), ("replaced", "")]


def test_a_stalled_home_address_falls_back_to_the_next_one(monkeypatch):
    from types import SimpleNamespace
    from romarr.app import ROMarr
    tried = []

    class Body:
        def __init__(self, base, chunks):
            self.base, self.chunks, self.ok, self.status_code = base, chunks, True, 200
            self.closed = False

        def iter_content(self, size):
            for chunk in self.chunks:
                if isinstance(chunk, Exception):
                    raise chunk
                yield chunk

        def close(self):
            self.closed = True

    def request(method, url, **kwargs):
        assert kwargs["stream"] is True
        base = url.split("/api/")[0]
        tried.append(base)
        stall = requests.exceptions.ConnectionError("read timed out")
        return Body(base, [b"par", stall] if base.startswith("http://192") else [b"whole"])

    monkeypatch.setattr(requests, "request", request)
    peer = SimpleNamespace(name="Server", lan_url="http://192.168.0.5:6868",
                           addresses=lambda: ["http://192.168.0.5:6868", "https://server.example"],
                           headers=lambda: {})
    remote = save_sync.PeerRemote(SimpleNamespace(peer_id="p", name="Server"),
                                  lambda *a, **k: ROMarr._peer_call(None, peer, *a, **k))
    assert remote.fetch(_entry("x")) == b"whole"
    assert tried == ["http://192.168.0.5:6868", "https://server.example"]


def test_a_background_sync_that_stops_is_reported(tmp_path, monkeypatch):
    from romarr.app import ROMarr
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json")})
    service.scheduler.stop()
    seen = []

    def broken():
        raise RuntimeError("disk full")

    def watched():
        # The pass is still running, so the old failure is still shown.
        seen.append(service.save_sync_status()["failed"].get("error"))
        return {"ok": True, "errors": []}

    monkeypatch.setattr(service, "_save_sync_pass", broken)
    service._save_sync_slot().acquire()
    service._save_sync_worker()
    assert "disk full" in service.save_sync_status()["failed"]["error"]
    assert not service.save_sync_running()
    monkeypatch.setattr(service, "_save_sync_pass", watched)
    service._save_sync_slot().acquire()
    service._save_sync_worker()
    assert "disk full" in seen[0]
    assert service.save_sync_status()["failed"] == {}


def test_a_pass_records_its_result_before_it_says_it_has_stopped(tmp_path, monkeypatch):
    from romarr.app import ROMarr
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json")})
    service.scheduler.stop()
    service.save_sync_configure({"enabled": True})
    running_when_recorded = []
    real = service._save_sync_record

    def record(result):
        running_when_recorded.append(service.save_sync_running())
        real(result)

    monkeypatch.setattr(service, "_save_sync_record", record)
    monkeypatch.setattr(service, "_save_sync_pass", lambda: {"ok": False, "error": "unreachable"})
    assert service.save_sync_run()["error"] == "unreachable"
    # The Friends page stops polling once a pass is not running; by then its
    # result is already in, and a later pass cannot be overwritten by it.
    assert running_when_recorded == [True]
    assert service.save_sync_status()["failed"]["error"] == "unreachable"


def test_a_save_stays_put_when_its_backup_cannot_be_written(tmp_path, monkeypatch):
    folders = save_sync.SaveFolders({"saves": tmp_path / "saves"}, tmp_path / "data")
    _write(tmp_path / "saves" / "game.srm", b"played here")

    def no_room(*_args, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(folders, "backup", no_room)
    with pytest.raises(OSError):
        folders.write("saves/game.srm", b"from the other device", None, label="Phone")
    assert (tmp_path / "saves" / "game.srm").read_bytes() == b"played here"
    assert sorted(p.name for p in (tmp_path / "saves").iterdir()) == ["game.srm"]


def test_a_moved_save_is_kept_when_it_cannot_go_back(tmp_path, monkeypatch):
    folders = save_sync.SaveFolders({"saves": tmp_path / "saves"}, tmp_path / "data")
    _write(tmp_path / "saves" / "game.srm", b"played here")

    def no_room(*_args, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(folders, "backup", no_room)
    monkeypatch.setattr(save_sync, "_put_back", lambda aside, target: False)
    with pytest.raises(OSError):
        folders.write("saves/game.srm", b"from the other device", None, label="Phone")
    kept = [p for p in (tmp_path / "saves").iterdir() if p.name.startswith(".save-aside-")]
    assert [p.read_bytes() for p in kept] == [b"played here"]


def test_a_shared_folder_file_still_being_written_is_held(tmp_path):
    share = tmp_path / "share"
    _write(share / "saves" / "old.srm", b"settled")
    old = time.time() - 60
    os.utime(share / "saves" / "old.srm", (old, old))
    _write(share / "saves" / "new.srm", b"", time.time())
    remote = save_sync.FolderRemote(share)
    found = remote.list()
    # The fresh file may be another device's copy whose bytes are not all in
    # yet; it is neither read nor written over until it settles.
    assert set(found) == {"saves/old.srm"}
    assert "saves/new.srm" in remote.held


def test_a_copy_being_filled_is_held_however_long_it_takes(tmp_path, monkeypatch):
    share = tmp_path / "share"
    target = share / "saves" / "game.srm"
    target.parent.mkdir(parents=True)
    remote = save_sync.FolderRemote(share, settle=0)
    seen = {}

    def no_links(*_args, **_kw):
        raise PermissionError("this storage has no hard links")

    real_fdopen = save_sync.os.fdopen

    def stalled_fdopen(fd, mode):
        handle = real_fdopen(fd, mode)
        if mode == "wb" and target.exists() and not target.read_bytes():
            # The writer stalls with the name made and no bytes in, for longer
            # than any marker is waited on; even with no settling time, a scan
            # still holds it instead of reading it.
            for marker in save_sync.writing_markers(target):
                old = time.time() - save_sync.ABANDONED_MARKER_SECONDS - 60
                os.utime(marker, (old, old))
            seen["found"] = set(remote.list())
            seen["held"] = set(remote.held)
            seen["why"] = remote.held.get("saves/game.srm", "")
        return handle

    monkeypatch.setattr(save_sync.os, "link", no_links)
    monkeypatch.setattr(save_sync.os, "fdopen", stalled_fdopen)
    save_sync._atomic_create(target, b"whole save", None)
    assert "still being written" in seen.pop("why")
    assert seen == {"found": set(), "held": {"saves/game.srm"}}
    assert target.read_bytes() == b"whole save"
    assert not save_sync.writing_markers(target)
    assert set(remote.list()) == {"saves/game.srm"}


def _no_links(monkeypatch):
    def refuse(*_args, **_kw):
        raise PermissionError("this storage has no hard links")
    monkeypatch.setattr(save_sync.os, "link", refuse)


def test_a_marker_left_by_a_stopped_sync_does_not_block_forever(tmp_path, monkeypatch):
    _no_links(monkeypatch)
    share = tmp_path / "share"
    target = share / "saves" / "game.srm"
    target.parent.mkdir(parents=True)
    remote = save_sync.FolderRemote(share, settle=0)
    # A sync stopped after making its marker and before making its copy.
    stale = save_sync.writing_marker(target, "stopped")
    stale.write_bytes(b"")
    save_sync._atomic_create(target, b"from the other device", None)
    assert target.read_bytes() == b"from the other device"
    assert stale.exists(), "another writer's marker is never removed"
    # Until it is old, that writer may yet wake, so the name stays held.
    assert not remote.list()
    assert "saves/game.srm" in remote.held
    old = time.time() - save_sync.ABANDONED_MARKER_SECONDS - 5
    os.utime(stale, (old, old))
    assert set(remote.list()) == {"saves/game.srm"}
    # A marker that names an earlier copy holds nothing either.
    stale.write_text("1", encoding="ascii")
    assert set(remote.list()) == {"saves/game.srm"}


def test_a_stalled_writer_never_frees_or_takes_another_writers_copy(tmp_path, monkeypatch):
    _no_links(monkeypatch)
    share = tmp_path / "share"
    target = share / "saves" / "game.srm"
    target.parent.mkdir(parents=True)
    remote = save_sync.FolderRemote(share, settle=0)
    # Writer A made its marker, then was paused for longer than any wait.
    paused = save_sync.writing_marker(target, "paused")
    paused.write_bytes(b"")
    old = time.time() - save_sync.ABANDONED_MARKER_SECONDS - 60
    os.utime(paused, (old, old))
    seen = {}
    real_fdopen = save_sync.os.fdopen

    def filling(fd, mode):
        handle = real_fdopen(fd, mode)
        if mode == "wb" and not seen and target.exists():
            seen["mine"] = [m for m in save_sync.writing_markers(target) if m != paused]
            # Writer A wakes while B is filling the name: it is refused...
            with pytest.raises(save_sync.SaveConflict):
                save_sync._atomic_create(target, b"from A", None)
            # ...and leaves B's marker alone, so the half-made copy stays held.
            seen["still_marked"] = all(m.exists() for m in seen["mine"])
            seen["found"] = set(remote.list())
            seen["held"] = set(remote.held)
        return handle

    monkeypatch.setattr(save_sync.os, "fdopen", filling)
    save_sync._atomic_create(target, b"from B", None)
    assert len(seen.pop("mine")) == 1
    assert seen == {"still_marked": True, "found": set(), "held": {"saves/game.srm"}}
    assert target.read_bytes() == b"from B"
    assert save_sync.writing_markers(target) == [paused]
    assert set(remote.list()) == {"saves/game.srm"}


def _replace_and_pause(target):
    """A writer on storage with no hard links: moves the save aside, makes its
    marker, makes the new name, and stops before any bytes are in."""
    os.rename(target, target.with_name(".aside-" + target.name))
    marker = save_sync.writing_marker(target, "w")
    marker.write_bytes(b"")
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    marker.write_text(str(os.fstat(fd).st_ino), encoding="ascii")
    os.close(fd)


@pytest.mark.parametrize("when", ["before_read", "after_read"])
def test_a_save_replaced_while_a_scan_reads_it_is_held(tmp_path, monkeypatch, when):
    share = tmp_path / "share"
    target = _write(share / "saves" / "game.srm", b"settled save")
    old = time.time() - 60
    os.utime(target, (old, old))
    remote = save_sync.FolderRemote(share, settle=0)
    done = []
    if when == "before_read":
        # The scan has looked at the file and its markers, then pauses.
        real = save_sync._marker_holding

        def checked_then_replaced(path, info, names, now):
            found = real(path, info, names, now)
            if not done:
                done.append(True)
                _replace_and_pause(target)
            return found

        monkeypatch.setattr(save_sync, "_marker_holding", checked_then_replaced)
    else:
        # The scan has read the old bytes whole; the name changes right after.
        real_sha = save_sync.SaveFolders._sha

        def read_then_replaced(self, path, info):
            value = real_sha(self, path, info)
            if not done:
                done.append(True)
                _replace_and_pause(target)
            return value

        monkeypatch.setattr(save_sync.SaveFolders, "_sha", read_then_replaced)
    found = remote.list()
    assert done
    assert "saves/game.srm" not in found
    assert "saves/game.srm" in remote.held


# -- the third review -----------------------------------------------------------------

def test_the_backup_just_made_is_kept_even_when_the_clock_went_back(tmp_path):
    device = _folders(tmp_path / "pc")
    folder = device.backup_root / "Server" / "saves" / "a.srm"
    folder.mkdir(parents=True)
    for n in range(save_sync.BACKUPS_PER_FILE):
        (folder / f"29990101T0000{n:02d}Z-{n:012x}-replaced.srm").write_bytes(b"later")
    made = device.backup("Server", "saves/a.srm", b"the save just replaced")
    assert made.read_bytes() == b"the save just replaced"
    assert len(list(folder.iterdir())) == save_sync.BACKUPS_PER_FILE


def test_a_write_through_a_handle_the_emulator_held_open_is_kept(tmp_path, monkeypatch):
    device = _folders(tmp_path / "pc")
    live = _write(tmp_path / "pc" / "saves" / "x.srm", b"A")
    real_create = save_sync._atomic_create

    def emulator_finishes_late(target, data, mtime):
        # The emulator had the file open before the move, so its next write
        # lands in the moved-aside file, under its new name.
        [aside] = live.parent.glob(".save-aside-*")
        aside.write_bytes(b"C")
        return real_create(target, data, mtime)

    monkeypatch.setattr(save_sync, "_atomic_create", emulator_finishes_late)
    device.write("saves/x.srm", b"B", None, label="Server", expect=save_sync.sha256_bytes(b"A"))
    assert live.read_bytes() == b"B"
    kept = sorted((device.backup_root / b["id"]).read_bytes() for b in device.backups())
    assert kept == [b"A", b"C"]
    assert not list(live.parent.glob(".save-*"))


def test_an_unfinished_copy_that_cannot_be_removed_keeps_its_marker(tmp_path, monkeypatch):
    _no_links(monkeypatch)
    target = tmp_path / "saves" / "game.srm"
    target.parent.mkdir(parents=True)
    real_fdopen, real_unlink = save_sync.os.fdopen, Path.unlink

    def disk_full(fd, mode):
        handle = real_fdopen(fd, mode)
        if mode == "wb" and target.exists():
            handle.close()
            target.write_bytes(b"half")
            raise OSError(28, "No space left on device")
        return handle

    def stuck(self, *args, **kw):
        if self == target:
            raise PermissionError("cannot remove")
        return real_unlink(self, *args, **kw)

    monkeypatch.setattr(save_sync.os, "fdopen", disk_full)
    monkeypatch.setattr(Path, "unlink", stuck)
    with pytest.raises(OSError):
        save_sync._atomic_create(target, b"whole save", None)
    monkeypatch.undo()
    assert target.read_bytes() == b"half"
    [marker] = save_sync.writing_markers(target)
    remote = FolderRemote(tmp_path, settle=0)
    assert not remote.list() and "saves/game.srm" in remote.held


def test_a_copy_that_fails_is_reported_as_an_error(tmp_path, monkeypatch):
    device = _folders(tmp_path / "pc")
    _write(tmp_path / "pc" / "saves" / "a.srm", b"mine")
    share = FolderRemote(tmp_path / "share", settle=0)
    (tmp_path / "share" / "saves").mkdir(parents=True)

    def disk_full(*_a, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(save_sync, "_atomic_create", disk_full)
    report = sync_once(device, share, Ledger(tmp_path / "l.json"), settle=0)
    assert report.failed and "No space left" in report.failed[0]
    assert not report.skipped
    summary = save_sync.merge_reports([report])
    assert any("saves/a.srm" in e and "No space left" in e for e in summary["errors"])


def test_downloads_past_the_memory_budget_are_fetched_again_when_needed(tmp_path, monkeypatch):
    monkeypatch.setattr(save_sync, "FETCH_KEEP_BYTES", 0)
    fake = _FakeRomm()
    reads = []
    real_get = fake.get

    def counting_get(url, **kw):
        if url.endswith("/content"):
            reads.append(url)
        return real_get(url, **kw)

    fake.get = counting_get
    romm = RommRemote("http://romm.test", lambda: "tok", session=fake)
    device = _folders(tmp_path / "pc")
    (tmp_path / "pc" / "saves" / "snes9x").mkdir(parents=True)
    report = sync_once(device, romm, Ledger(tmp_path / "l.json"), settle=0)
    assert report.downloaded == ["saves/snes9x/Zelda (USA).srm"]
    assert (tmp_path / "pc" / "saves" / "snes9x" / "Zelda (USA).srm").read_bytes() == b"argos"
    assert len(reads) == 2, "read once to hash it and, not kept, again to copy it"


def test_a_shared_folder_save_changed_after_the_check_is_not_replaced(tmp_path, monkeypatch):
    share = FolderRemote(tmp_path / "share", settle=0)
    live = _write(tmp_path / "share" / "saves" / "a.srm", b"A")
    seen = Entry("saves/a.srm", 1, OLD, save_sync.sha256_bytes(b"A"), "")
    real_replace = os.replace

    def other_device_saves_first(src, dst):
        if Path(src) == live:
            live.write_bytes(b"C")
        return real_replace(src, dst)

    monkeypatch.setattr(save_sync.os, "replace", other_device_saves_first)
    with pytest.raises(SaveConflict):
        share.put("saves/a.srm", b"B", OLD, seen, seen.sha256)
    assert live.read_bytes() == b"C"


def test_an_upload_counts_only_when_the_other_romarr_confirms_it(tmp_path):
    class _Peer:
        peer_id, name = "p1", "Server"

    answers = iter([_Response(302), _Response(200, {"ok": True}),
                    _Response(200, {"sha256": save_sync.sha256_bytes(b"B")})])
    remote = save_sync.PeerRemote(_Peer(), lambda *a, **k: next(answers))
    for _ in range(2):
        with pytest.raises(OSError):
            remote.put("saves/a.srm", b"B", OLD, None, "")
    assert remote.put("saves/a.srm", b"B", OLD, None, "").sha256 == save_sync.sha256_bytes(b"B")


def test_serve_put_checks_again_as_it_swaps(tmp_path, monkeypatch):
    device = _folders(tmp_path / "server")
    live = _write(tmp_path / "server" / "saves" / "a.srm", b"A")
    real_write = device.write

    def emulator_saves_between(*args, **kw):
        # After serve_put's own check and before the write reads the file.
        live.write_bytes(b"C")
        return real_write(*args, **kw)

    monkeypatch.setattr(device, "write", emulator_saves_between)
    with pytest.raises(SaveConflict):
        serve_put(device, "saves/a.srm", b"B", mtime=OLD, claimed_sha="",
                  expected_sha=save_sync.sha256_bytes(b"A"), label="PC")
    assert live.read_bytes() == b"C"


def test_each_romm_server_and_account_has_its_own_ledger():
    ids = {RommRemote(url, lambda: "t", session=_FakeRomm(), account=who).id
           for url, who in (("http://a.test", "wade"), ("http://b.test", "wade"),
                            ("http://a.test", "kid"))}
    assert len(ids) == 3 and "romm" not in ids
    assert RommRemote("http://A.test/", lambda: "t", session=_FakeRomm(), account="wade").id \
        == RommRemote("http://a.test", lambda: "t", session=_FakeRomm(), account="wade").id


def test_each_romm_api_token_is_its_own_account_and_never_kept(tmp_path):
    salt = save_sync.romm_ledger_salt(tmp_path)
    def ledger_id(url, **who):
        return RommRemote(url, lambda: "t", session=_FakeRomm(),
                          account=save_sync.romm_account(**who, salt=salt)).id
    # Two tokens, no user name: two accounts.
    assert ledger_id("http://a.test", api_token="first-secret") \
        != ledger_id("http://a.test", api_token="second-secret")
    # The token decides even when a user name is typed beside it.
    assert ledger_id("http://a.test", username="wade", api_token="first-secret") \
        != ledger_id("http://a.test", username="wade", api_token="second-secret")
    assert ledger_id("http://a.test", username="wade") \
        != ledger_id("http://a.test", username="wade", api_token="first-secret")
    assert "first-secret" not in save_sync.romm_account(api_token="first-secret", salt=salt)


def test_a_romm_token_ledger_name_is_randomly_salted_and_stable(tmp_path):
    import hashlib
    salt = save_sync.romm_ledger_salt(tmp_path)
    another = save_sync.romm_ledger_salt(tmp_path / "other")
    assert len(salt) == 32 and salt != another
    assert salt == save_sync.romm_ledger_salt(tmp_path)
    name = save_sync.romm_account(api_token="first-secret", salt=salt)
    assert name == "token-v1:" + hashlib.scrypt(b"first-secret", salt=salt,
                                                 n=2 ** 14, r=8, p=1, dklen=32).hex()
    assert name != save_sync.romm_account(api_token="first-secret", salt=another)
    old_id = RommRemote("https://romm.test", lambda: "t", session=_FakeRomm(), account="token:old").id
    new_id = RommRemote("https://romm.test", lambda: "t", session=_FakeRomm(), account=name).id
    ledger = Ledger(tmp_path / "ledger.json")
    ledger.for_remote(old_id)["saves/example.srm"] = {"sha256": "old-base"}
    ledger.save()
    migrated = Ledger(ledger.path)
    assert migrated.for_remote(new_id) == {}
    assert migrated.for_remote(old_id) == {"saves/example.srm": {"sha256": "old-base"}}


def test_broken_romm_ledger_salt_is_not_replaced(tmp_path):
    salt = tmp_path / "romm-ledger-salt-v1"
    salt.write_bytes(b"partial")
    with pytest.raises(ValueError, match="salt length"):
        save_sync.romm_ledger_salt(tmp_path)
    assert salt.read_bytes() == b"partial"
    assert save_sync.romm_account(username="wade") == "user:wade"


def test_romm_paths_that_differ_only_in_case_are_different_servers():
    def ledger_id(url):
        return RommRemote(url, lambda: "t", session=_FakeRomm(), account="user:wade").id
    assert ledger_id("http://host.test/RomM") != ledger_id("http://host.test/romm")
    assert ledger_id("HTTP://Host.Test/RomM/") == ledger_id("http://host.test/RomM")


def test_romarrs_own_retroarch_setup_is_synced_where_it_saves(tmp_path):
    from romarr.app import ROMarr
    data = tmp_path / "data"
    ra = data / "tools" / "retroarch"
    (ra / "saves").mkdir(parents=True)
    (ra / "romarr-retroarch.cfg").write_text(
        f'libretro_directory = "{ra / "cores"}"\n'
        f'savefile_directory = "{(ra / "saves").as_posix()}"\n'
        f'savestate_directory = "{(ra / "states").as_posix()}"\n', encoding="utf-8")
    service = ROMarr({"ROMARR_DATA": str(data / "romarr.json")})
    service.scheduler.stop()
    assert service.save_folders().roots == {"saves": ra / "saves", "states": ra / "states"}


def test_settings_that_cannot_be_saved_are_not_changed(tmp_path, monkeypatch):
    from romarr.app import ROMarr
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "data" / "romarr.json")})
    service.scheduler.stop()

    def full_disk(**_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(service.store, "save", full_disk)
    result = service.save_sync_configure({"enabled": True})
    assert result["ok"] is False and "could not be saved" in result["error"]
    assert "save_sync_enabled" not in service.store.settings


def test_a_refused_upload_does_not_wait_for_a_body_that_never_comes(pair, monkeypatch):
    import socket
    from urllib.parse import urlparse
    from romarr import app as app_module
    monkeypatch.setattr(app_module, "REFUSAL_DRAIN_SECONDS", 0.5)
    target = urlparse(pair["b_url"])
    # No peer headers, a declared body, and none of it sent.
    request = (b"PUT /api/v1/peer/saves?path=saves/x.srm HTTP/1.1\r\nHost: x\r\n"
               b"Content-Length: 1000\r\n\r\n")
    with socket.create_connection((target.hostname, target.port), timeout=5) as sock:
        sock.sendall(request)
        started = time.monotonic()
        answer = sock.recv(4096)
    assert b" 401 " in answer.split(b"\r\n", 1)[0]
    assert time.monotonic() - started < 4


def test_a_refused_upload_sent_a_byte_at_a_time_does_not_hold_the_worker(pair, monkeypatch):
    import socket
    from urllib.parse import urlparse
    from romarr import app as app_module
    monkeypatch.setattr(app_module, "REFUSAL_DRAIN_SECONDS", 0.5)
    target = urlparse(pair["b_url"])
    request = (b"PUT /api/v1/peer/saves?path=saves/x.srm HTTP/1.1\r\nHost: x\r\n"
               b"Content-Length: 1000\r\n\r\n")
    stop = threading.Event()
    with socket.create_connection((target.hostname, target.port), timeout=10) as sock:
        sock.sendall(request)

        def trickle():
            # One byte well inside each wait, for far longer than the deadline.
            end = time.monotonic() + 6
            while not stop.is_set() and time.monotonic() < end:
                try:
                    sock.sendall(b"x")
                except OSError:
                    return
                time.sleep(0.1)

        sender = threading.Thread(target=trickle, daemon=True)
        started = time.monotonic()
        sender.start()
        try:
            answer = sock.recv(4096)
            waited = time.monotonic() - started
        finally:
            stop.set()
            sender.join(5)
    assert b" 401 " in answer.split(b"\r\n", 1)[0]
    assert waited < 3
