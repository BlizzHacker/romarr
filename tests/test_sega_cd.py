"""RetroAchievements' Sega CD hash: the first 512 bytes of the disc.

rcheevos (`rc_hash_sega_cd`) hashes the volume and ROM headers at the start
of track 1's first sector, after checking the system ID they open with. The
discs here are one MODE1 data track, written as a CHD (as `chdman createcd
-c none` writes one), a cue sheet with a 2352-byte bin, a 2048-byte ISO, and
a bare bin. RAHasher 1.8.4 gives `_disc()` the hash the tests expect, and
ROMarr's hash equals RAChecker's (RAHasher) for all 25 Sega CD CHDs of a
real library.
"""

import hashlib

import pytest

from romarr import chd_reader as chd
from romarr import retroachievements as ra
from test_chd_reader import _uncompressed

#: The hash RAHasher 1.8.4 gives `_disc()`, as a CHD, a cue/bin, an ISO, or a bin.
RAHASHER = "56c39e4b7330a2a2208318ec10f1576f"


def _head(system=b"SEGADISCSYSTEM  "):
    head = bytearray(b" " * 512)
    head[:16] = system
    head[16:32] = b"ROMARR-TEST     "
    head[0x100:0x110] = b"SEGA MEGA DRIVE "
    head[0x150:0x170] = b"ROMARR SEGA CD TEST DISC".ljust(32)
    return bytes(head)


def _sectors(head, count=24):
    """The disc's 2048-byte user sectors: the headers first, then filler that is not hashed."""
    first = head + bytes(range(256)) * 6
    return [first] + [bytes([n]) * 2048 for n in range(1, count)]


def _bcd(n):
    return (n // 10) << 4 | n % 10


def _raw(user, sector):
    """A MODE1/2352 sector: sync, its address and mode, the user bytes, and room for EDC/ECC.

    RAHasher reads no data from a sector whose header says mode 0, so the
    address and mode are a real disc's.
    """
    minute, second = divmod((sector + 150) // 75, 60)
    address = bytes([_bcd(minute), _bcd(second), _bcd((sector + 150) % 75), 1])
    return b"\x00" + b"\xff" * 10 + b"\x00" + address + user + bytes(288)


def _disc(tmp_path, kind="chd", head=None, name="game"):
    sectors = _sectors(head or _head())
    if kind == "chd":
        path = tmp_path / f"{name}.chd"
        path.write_bytes(_uncompressed([_raw(s, n) for n, s in enumerate(sectors)], "MODE1_RAW"))
    elif kind == "iso":
        path = tmp_path / f"{name}.iso"
        path.write_bytes(b"".join(sectors))
    else:
        tmp_path.joinpath(f"{name}.bin").write_bytes(b"".join(_raw(s, n) for n, s in enumerate(sectors)))
        path = tmp_path / f"{name}.bin"
        if kind == "cue":
            path = tmp_path / f"{name}.cue"
            path.write_text(f'FILE "{name}.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    return path


@pytest.mark.parametrize("kind", ["chd", "cue", "iso", "bin"])
def test_a_sega_cd_hashes_its_first_512_bytes(tmp_path, kind):
    path = _disc(tmp_path, kind)
    assert ra.rom_hash(path, "segacd", tmp_path) == hashlib.md5(_head()).hexdigest() == RAHASHER


def test_a_saturn_system_id_is_accepted_as_rcheevos_does(tmp_path):
    head = _head(b"SEGA SEGASATURN ")
    assert ra.rom_hash(_disc(tmp_path, head=head), "segacd", tmp_path) == hashlib.md5(head).hexdigest()


@pytest.mark.parametrize("kind", ["chd", "cue", "iso", "bin"])
def test_without_the_system_id_there_is_no_hash(tmp_path, kind):
    head = _head(b"NOT A SEGA DISC ")
    assert ra.rom_hash(_disc(tmp_path, kind, head=head), "segacd", tmp_path) is None


def test_an_audio_first_track_has_no_hash(tmp_path):
    path = tmp_path / "audio.chd"
    path.write_bytes(_uncompressed([_raw(s, n) for n, s in enumerate(_sectors(_head()))], "AUDIO"))
    assert ra.rom_hash(path, "segacd", tmp_path) is None


def test_a_cue_naming_a_bin_outside_the_library_has_no_hash(tmp_path):
    inside = tmp_path / "lib"
    inside.mkdir()
    _disc(tmp_path, "bin", name="outside")
    sheet = inside / "game.cue"
    sheet.write_text('FILE "../outside.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    assert ra.rom_hash(sheet, "segacd", inside) is None


def test_the_chd_reads_the_same_sector_as_the_bin(tmp_path):
    with _disc(tmp_path).open("rb") as stream:
        disc = chd.ChdCd(stream)
        assert disc.tracks[0]["type"] == "MODE1_RAW"
        assert disc.frame(0)[16:16 + 512] == _head()


# -- the pipeline -------------------------------------------------------------------

def test_sega_cd_is_a_checked_disc_platform():
    assert "segacd" in ra.DISCS and "segacd" in ra.CHECKED and "segacd" not in ra.CARTRIDGES
    assert ra.SYSTEMS["segacd"] == 9
    for name in ("Sonic CD (USA).chd", "Sonic CD (USA).cue", "Sonic CD (USA).iso"):
        assert ra.hashes_loose("segacd", name), name


def _repair(tmp_path):
    from romarr.app import ROMarr
    lib = tmp_path / "roms"
    (lib / "segacd").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    svc._rescan_library = lambda *a, **k: None
    old = lib / "segacd" / "Lunar - The Silver Star (USA).chd"
    old.write_bytes(b"MComprHD" + b"\0" * 4096)  # any other disc
    return svc, lib, old


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Lunar", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def _sweep(svc, drop):
    from romarr.app import QueueItem
    item = QueueItem(game="Lunar: The Silver Star", platform="segacd", release="Lunar", indexer="x",
                     seeders=1, state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def test_a_verified_sega_cd_chd_replaces_the_old_one(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    drop = _disc(download, name="Lunar - The Silver Star (Europe)")
    code, out = svc.request_replacement("Lunar: The Silver Star", "segacd", str(old), [RAHASHER])
    assert code == 200, out
    item, results = _sweep(svc, drop)
    assert item.state == "imported", results
    assert not old.exists() and (lib / "segacd" / "Lunar - The Silver Star (Europe).chd").is_file()


def test_a_sega_cd_of_another_disc_is_refused(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    drop = _disc(download, name="Lunar - The Silver Star (Europe)")
    assert svc.request_replacement("Lunar: The Silver Star", "segacd", str(old), ["f" * 32])[0] == 200
    item, results = _sweep(svc, drop)
    assert (item.state, item.release_fault) == ("import-failed", True), results
    assert RAHASHER in results[0]["reason"] and old.exists()
