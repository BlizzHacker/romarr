"""PlayStation discs through ROMarr's RetroAchievements check, import gate and repairs."""

import os
import shutil
from pathlib import Path

import pytest

from romarr import retroachievements as ra
from romarr.app import QueueItem, ROMarr
from romarr.libraries import FolderConfig, FolderLibrary, Game
from test_retroachievements import _cue, _iso

CHD = Path(__file__).parent / "fixtures" / "psx_disc.chd"
DISC_HASH = _iso()[1]


def test_discs_are_checked_but_never_hashed_from_memory_or_patched():
    assert ra.DISCS <= ra.CHECKED and ra.CARTRIDGES <= ra.CHECKED
    for name in ("Game.chd", "Game.cue", "Game.iso", "Game.bin"):
        assert ra.hashes_loose("psx", name) and ra.hashes_file("psx", name)
        assert ra.content_hash(b"\0" * 4096, "psx", name) is None, "a disc's hash is never its bytes' MD5"
    assert not ra.hashes_file("psx", "Game.zip") and not ra.hashes_loose("psx", "Game.m3u")
    assert ra.rom_bytes(CHD, "psx", 1 << 20) is None, "discs are never patched"


def test_a_set_folder_is_hashed_through_its_one_image(tmp_path):
    cue, expected = _cue(tmp_path)
    assert ra.set_image(tmp_path, "psx") == cue
    assert ra.rom_hash(ra.set_image(tmp_path, "psx"), "psx", tmp_path) == expected
    assert ra.set_image(tmp_path, "snes") is None
    (tmp_path / "Disc 2.cue").write_text(cue.read_text())
    assert ra.set_image(tmp_path, "psx") is None, "two discs have no single hash"
    only = tmp_path / "chd"
    only.mkdir()
    shutil.copy(CHD, only / "Game.chd")
    assert ra.set_image(only, "psx") == only / "Game.chd"
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    _cue(mixed)
    shutil.copy(CHD, mixed / "Disc 2.chd")
    assert ra.set_image(mixed, "psx") is None, "a cue/bin disc and a CHD are two discs"


def test_a_cue_sheets_cache_stamp_changes_with_its_tracks(tmp_path):
    cue, _expected = _cue(tmp_path)
    before = ra.cache_stamp(cue)
    track = tmp_path / "Game Disc.bin"
    data = bytearray(track.read_bytes())
    data[-1] ^= 1
    track.write_bytes(bytes(data))
    os.utime(track, ns=(before[1] + 10**9, before[1] + 10**9))
    assert ra.cache_stamp(cue) != before, "a changed track is a changed disc"
    assert ra.cache_stamp(track) == (track.stat().st_size, track.stat().st_mtime_ns)


def test_a_cue_sheets_cache_stamp_changes_when_a_track_is_replaced_with_older_times(tmp_path):
    """A tool that keeps a file's times can swap a bin for a same-size one dated earlier than the cue."""
    cue, _expected = _cue(tmp_path)
    track = tmp_path / "Game Disc.bin"
    late = cue.stat().st_mtime_ns + 10 * 10**9
    os.utime(cue, ns=(late, late))
    os.utime(track, ns=(late - 9 * 10**9, late - 9 * 10**9))
    before = ra.cache_stamp(cue)
    data = bytearray(track.read_bytes())
    data[-1] ^= 1
    track.write_bytes(bytes(data))
    os.utime(track, ns=(late - 8 * 10**9, late - 8 * 10**9))
    assert ra.cache_stamp(cue) != before
    assert all(isinstance(field, int) and field >= 0 for field in ra.cache_stamp(cue)), "the cache stores ints"


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Dino Crisis", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


@pytest.fixture
def service(tmp_path):
    lib = tmp_path / "roms"
    lib.mkdir()
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    return svc, lib, tmp_path


def _sweep(svc, drop):
    item = QueueItem(game="Dino Crisis", platform="psx", release="Dino Crisis", indexer="x",
                     seeders=1, state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def _download(tmp_path, kind):
    folder = tmp_path / f"dl-{kind}"
    folder.mkdir()
    if kind == "chd":
        drop = folder / "Dino Crisis (USA).chd"
        shutil.copy(CHD, drop)
        return drop
    cue, _ = _cue(folder)
    cue.rename(folder / "Dino Crisis (USA).cue")
    return folder


@pytest.mark.parametrize("kind", ["chd", "cue"])
def test_a_required_hash_admits_only_that_disc(service, kind):
    """A CHD, or a cue with its track, is judged by RetroAchievements' disc hash."""
    svc, lib, tmp = service
    svc.store.want("Dino Crisis", "psx")
    assert svc.store.set_required_hashes("Dino Crisis", "psx", ["f" * 32])
    item, results = _sweep(svc, _download(tmp, kind))
    assert (item.state, item.release_fault) == ("import-failed", True), results
    assert DISC_HASH in results[0]["reason"]
    assert not [p for p in lib.rglob("*") if p.is_file()], "nothing was filed"
    assert svc.store.set_required_hashes("Dino Crisis", "psx", [DISC_HASH])
    item, results = _sweep(svc, _download_again(tmp, kind))
    assert item.state == "imported", results
    filed = sorted(p.suffix for p in (lib / "psx").rglob("*") if p.is_file())
    assert filed == ([".chd"] if kind == "chd" else [".bin", ".cue"]), filed


def _download_again(tmp_path, kind):
    again = tmp_path / "again"
    again.mkdir(exist_ok=True)
    return _download(again, kind)


def test_the_rule_now_covers_playstation(service, monkeypatch):
    svc, lib, tmp = service
    svc._ra_key = "ra-key"
    svc.store.update_settings({"import_require_retroachievements": True})
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, platform, key, digest: {"status": "no_match"})
    item, results = _sweep(svc, _download(tmp, "chd"))
    assert (item.state, item.release_fault) == ("import-failed", True)
    assert "not a supported release" in results[0]["reason"]


@pytest.mark.parametrize("names, offered", [
    (["Dino Crisis (USA)"], ["Dino Crisis (USA)"]),
    (["Dino Crisis (Japan) (Disc 1)", "Dino Crisis (Japan) (Disc 2)", "Dino Crisis (USA)"], ["Dino Crisis (USA)"]),
    (["Dino Crisis (Japan) (Disc 1)", "Dino Crisis (Japan) (Disc 2)"], []),
])
def test_a_playstation_chd_in_the_library_becomes_a_repair_case(tmp_path, monkeypatch, names, offered):
    """One disc is never replaced with one disc of several, which would leave the game incomplete."""
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    root = tmp_path / "roms"
    (root / "psx").mkdir(parents=True)
    owned = root / "psx" / "Dino Crisis (USA) (Rev 1).chd"
    shutil.copy(CHD, owned)
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "k",
                  "ROMARR_RETROACHIEVEMENTS_API_KEY": "never-return-this-key"})
    svc.store.update_settings({"retroachievements_compatibility": True})
    config = {"id": "folder1", "name": "ROMs", "path": str(root)}
    svc.game_libraries = [(config, FolderLibrary(FolderConfig(root=str(root))))]
    svc._library_cache = ([Game(str(owned), owned.stem, platform="psx", library_id="folder1", source="ROMs",
                                local_path=str(owned), file_name=owned.name)], 0, "")
    seen = []
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, p, k, d: seen.append((p, d)) or {"status": "no_match"})
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: (
        {"status": "available", "games": [{"game_id": 11305, "title": "Dino Crisis"}]}
        if name.startswith("Dino Crisis") else {"status": "no_match"}))
    monkeypatch.setattr(ra.Catalogue, "title", lambda _s, p, k, gid: "Dino Crisis")
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _s, p, k, gid: {
        "status": "available", "game_id": gid, "title": "Dino Crisis",
        "releases": [{"name": name, "hash": f"{n:032x}", "labels": [], "patch_url": "",
                      "english": True} for n, name in enumerate(names, 1)]})
    cases = svc.repair_cases()["cases"]
    assert ("psx", DISC_HASH) in seen, "the CHD was hashed as a disc"
    # Still a case when every release is one disc of several: the card says why none is offered.
    assert [(c["platform"], c["current_name"]) for c in cases] == [("psx", owned.name)], cases
    assert [c["name"] for case in cases for c in case["candidates"]] == offered
    assert [(case["hidden"], case["multi_disc"]) for case in cases] == [(0, len(names) - len(offered))], \
        "a disc of several is not a release the criteria hid"


def test_a_verified_disc_replaces_the_old_one(service):
    """The repair a case's button starts: the supported CHD files, then the old CHD goes."""
    svc, lib, tmp = service
    (lib / "psx").mkdir()
    old = lib / "psx" / "Dino Crisis (USA) (Rev 1).chd"
    old.write_bytes(b"MComprHD" + b"\0" * 4096)  # any other disc
    svc._rescan_library = lambda *a, **k: None
    code, out = svc.request_replacement("Dino Crisis", "psx", str(old), [DISC_HASH])
    assert code == 200 and out["replaces"] == str(old.resolve()), out
    item, results = _sweep(svc, _download(tmp, "chd"))
    assert item.state == "imported", results
    assert not old.exists() and (lib / "psx" / "Dino Crisis (USA).chd").is_file()
    events = [(e["kind"], e["detail"]) for e in svc.store.history(50) if e["game"] == "Dino Crisis"]
    assert any(kind == "replaced" and str(old.resolve()) in detail for kind, detail in events), events


def test_a_set_title_keeps_a_version_number_that_looks_like_a_suffix():
    """"Colin McRae Rally 2.0" is a title, not a file named "Colin McRae Rally 2" with suffix ".0"."""
    assert ra._title_key("Colin McRae Rally 2.0") == ra._title_key(
        "Colin McRae Rally 2.0 (Europe) (En,Fr,De,Es,It) (Rev 2).chd") == "colin mcrae rally 2 0"
    assert ra._title_key("Alien 3 (USA).zip") == ra._title_key("Alien 3 (USA).sfc") == "alien 3"
    assert ra._title_key("Dr. Mario (USA).nes") == "dr mario"


def test_multi_disc_releases_are_kept_for_cartridges_names_only_on_discs():
    rows = [{"name": "Game (Disc 1)"}, {"name": "Game (USA)"}]
    assert ra.single_discs("psx", rows) == [{"name": "Game (USA)"}]
    assert ra.single_discs("snes", rows) == rows


def test_a_cue_naming_a_track_with_a_nul_gets_a_stamp_not_an_error(tmp_path):
    """One corrupt sheet must not stop the Repairs scan that stamps every file."""
    cue = tmp_path / "Game.cue"
    cue.write_bytes(b'FILE "Game\x00(Track 1).bin" BINARY\n  TRACK 01 MODE2/2352\n')
    size, _ = ra.cache_stamp(cue)
    assert size == cue.stat().st_size
