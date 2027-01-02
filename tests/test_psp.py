"""RetroAchievements' PSP hash: PSP_GAME/PARAM.SFO, then PSP_GAME/SYSDIR/EBOOT.BIN.

rcheevos (`rc_hash_psp`) hashes both files' bytes in that order. `_disc()` is
a small ISO9660 volume laid out as a UMD is, as an ISO and as a DVD CHD.
RAHasher 1.8.4 gives both the hash the tests expect, and ROMarr's hash equals
RAChecker's (RAHasher) for all 120 PSP CHDs of a real library.
"""

import hashlib
from pathlib import Path

import pytest

from romarr import retroachievements as ra
from test_chd_dvd import _uncompressed_dvd
from test_retroachievements import _record

#: The hash RAHasher 1.8.4 gives `_disc()`, as an ISO or a DVD CHD.
RAHASHER = "b071cc0699797ecb8f2f6c3ce2e41510"
SFO = b"\x00PSF\x01\x01\x00\x00" + bytes(range(200))
EBOOT = b"~PSP" + bytes((n * 31 + 5) % 253 for n in range(6000))


def _image(sfo=SFO, eboot=EBOOT, sfo_name=b"PARAM.SFO;1", eboot_name=b"EBOOT.BIN;1"):
    """A UMD's volume: root at 20, PSP_GAME at 21, SYSDIR at 22, PARAM.SFO at 23, EBOOT.BIN from 24."""
    image = [bytearray(2048) for _ in range(24 + -(-len(eboot) // 2048) + 2)]
    image[16][:7] = b"\x01CD001\x01"
    image[16][128:132] = b"\x00\x08\x08\x00"
    root = _record(b"\x00", 20, 2048, True)
    image[16][156:156 + len(root)] = root
    image[17][:7] = b"\xffCD001\x01"
    entries = root + _record(b"\x01", 20, 2048, True) + _record(b"PSP_GAME", 21, 2048, True)
    image[20][:len(entries)] = entries
    game = (_record(b"\x00", 21, 2048, True) + _record(b"\x01", 20, 2048, True)
            + _record(sfo_name, 23, len(sfo)) + _record(b"SYSDIR", 22, 2048, True))
    image[21][:len(game)] = game
    sysdir = (_record(b"\x00", 22, 2048, True) + _record(b"\x01", 21, 2048, True)
              + _record(eboot_name, 24, len(eboot)))
    image[22][:len(sysdir)] = sysdir
    image[23][:len(sfo)] = sfo
    for i in range(0, len(eboot), 2048):
        image[24 + i // 2048][:len(eboot[i:i + 2048])] = eboot[i:i + 2048]
    return b"".join(bytes(s) for s in image)


def _disc(folder, kind="iso", name="game", **image):
    data = _image(**image)
    if kind == "iso":
        path = folder / f"{name}.iso"
        path.write_bytes(data)
    else:
        path = folder / f"{name}.chd"
        path.write_bytes(_uncompressed_dvd(data))
    return path


@pytest.mark.parametrize("kind", ["iso", "chd"])
def test_a_umd_hashes_its_param_sfo_and_eboot(tmp_path, kind):
    expected = hashlib.md5(SFO + EBOOT).hexdigest()
    assert ra.rom_hash(_disc(tmp_path, kind), "psp", tmp_path) == expected == RAHASHER


@pytest.mark.parametrize("change", [
    pytest.param({"sfo_name": b"PARAM.BAK;1"}, id="without-param-sfo"),
    pytest.param({"eboot_name": b"BOOT.BIN;1"}, id="without-eboot"),
])
def test_without_either_file_there_is_no_hash(tmp_path, change):
    assert ra.rom_hash(_disc(tmp_path, **change), "psp", tmp_path) is None


def test_a_cso_is_not_hashed(tmp_path):
    path = tmp_path / "game.cso"
    path.write_bytes(b"CISO" + bytes(60))
    assert ra.rom_hash(path, "psp", tmp_path) is None


# -- the pipeline -------------------------------------------------------------------

def test_psp_is_a_checked_disc_platform():
    assert "psp" in ra.DISCS and "psp" in ra.CHECKED and "psp" not in ra.CARTRIDGES
    assert ra.SYSTEMS["psp"] == 41
    assert ra.hashes_loose("psp", "Patapon (USA).chd") and ra.hashes_loose("psp", "Patapon (USA).iso")
    assert not ra.hashes_loose("psp", "Patapon (USA).cso")


def _repair(tmp_path):
    from romarr.app import ROMarr
    lib = tmp_path / "roms"
    (lib / "psp").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    svc._rescan_library = lambda *a, **k: None
    other = tmp_path / "other"
    other.mkdir()
    old = lib / "psp" / "Patapon (USA) (Demo).chd"
    old.write_bytes(_disc(other, "chd", eboot=b"~PSP another game" * 300).read_bytes())
    return svc, lib, old


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Patapon", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def _sweep(svc, drop):
    from romarr.app import QueueItem
    item = QueueItem(game="Patapon", platform="psp", release="Patapon", indexer="x", seeders=1,
                     state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def test_a_verified_psp_chd_replaces_the_old_one(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    _disc(download, "chd", name="Patapon (USA)")
    assert svc.request_replacement("Patapon", "psp", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    assert not old.exists() and (lib / "psp" / "Patapon (USA).chd").is_file()


def test_an_iso_replacing_a_chd_is_filed_as_an_iso_while_ppsspp_is_recorded_as_reading_cso(tmp_path):
    """The format table records PPSSPP as reading CSO, so the planner will not make a DVD CHD for it."""
    from format_support import FakeService
    svc, lib, old = _repair(tmp_path)
    service = FakeService()
    svc._compressatorium_client = lambda: service
    download = tmp_path / "dl"
    download.mkdir()
    _disc(download, name="Patapon (USA)")
    assert svc.request_replacement("Patapon", "psp", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    assert [p.name for p in (lib / "psp").iterdir()] == ["Patapon (USA).iso"] and not service.calls
    events = [(e["kind"], e["detail"]) for e in svc.store.history(50) if e["game"] == "Patapon"]
    assert any(k == "convert" and "kept as ISO" in d and "chd-dvd" in d for k, d in events), events


def test_a_psp_disc_of_another_game_is_refused(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    _disc(download, "chd", name="Patapon (USA)")
    assert svc.request_replacement("Patapon", "psp", str(old), ["f" * 32])[0] == 200
    item, results = _sweep(svc, download)
    assert (item.state, item.release_fault) == ("import-failed", True), results
    assert RAHASHER in results[0]["reason"] and old.exists()


def test_a_multi_disc_psp_game_is_not_repaired_as_a_set_yet(tmp_path):
    """Its discs would have to be held as CHDs, which PPSSPP is not recorded as reading."""
    from romarr.app import ROMarr
    lib = tmp_path / "roms"
    folder = lib / "psp" / "Game"
    folder.mkdir(parents=True)
    for n in (1, 2):
        (folder / f"Game (Disc {n}).iso").write_bytes(b"\0" * 4096)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    code, out = svc.request_disc_set("Game", "psp", str(folder), {
        "name": "Game (Europe)", "discs": [{"disc": n, "name": f"Game (Europe) (Disc {n})", "hash": c * 32}
                                           for n, c in ((1, "a"), (2, "b"))]})
    assert code == 400 and "cannot be repaired as a set yet" in out["error"], out
    assert not svc.store.wants("Game", "psp")
