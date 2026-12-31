"""RetroAchievements' PC Engine CD (TurboGrafx-CD) hash, read from a CHD.

rcheevos (`rc_hash_pce_cd`) reads the boot header in sector 1 of the first
data track: the 22-byte title at its end, then the boot program's sectors it
points to. The fixtures were made by `chdman createcd` (MAME 0.289) from cue
sheets whose track 1 is 300 silent audio frames and whose track 2 is 40 data
sectors with a header naming 4 program sectors from sector 2:

* `pce_vraw.chd`: track 2 as MODE1/2352 with a 2-second pregap in its file
  (INDEX 00 to 01), stored in the CHD (PGTYPE VMODE1_RAW), as Redump's are.
* `pce_cooked.chd`: track 2 as MODE1/2048 sectors, without a pregap.
* `pce_pgraw.chd`: track 2 as MODE1/2352 with a `PREGAP 00:03:00` the file
  does not hold, so neither does the CHD (PGTYPE MODE1_RAW).
* `pce_gameexpress.chd`: track 2 is an ISO9660 volume holding BOOT.BIN, with
  no boot header, as a GameExpress disc is.

RAHasher 1.8.4 hashes the first two to `EXPECTED`, and gives the other two no
hash: the third only as a CHD (its cue sheet hashes), the fourth at all. So
ROMarr gives them none either; it agrees with RAChecker (RAHasher) on all 25
TurboGrafx-CD CHDs of a real library, two of them such CHDs.
"""

import hashlib
from pathlib import Path

import pytest

from romarr import retroachievements as ra
from test_chd_reader import _uncompressed

FIXTURES = Path(__file__).parent / "fixtures"
EXPECTED = "1ff2e8b4e67c8694cc9c2f8381282821"


def _copy(tmp_path, name):
    path = tmp_path / name
    path.write_bytes((FIXTURES / name).read_bytes())
    return path


@pytest.mark.parametrize("name", ["pce_vraw.chd", "pce_cooked.chd"])
def test_a_pc_engine_cd_hashes_its_title_and_boot_program(tmp_path, name):
    assert ra.rom_hash(_copy(tmp_path, name), "turbografx-cd", tmp_path) == EXPECTED


@pytest.mark.parametrize("name", ["pce_pgraw.chd", "pce_gameexpress.chd"])
def test_discs_rahasher_cannot_hash_have_no_hash(tmp_path, name):
    assert ra.rom_hash(_copy(tmp_path, name), "turbografx-cd", tmp_path) is None


def _bcd(n):
    return (n // 10) << 4 | n % 10


def _raw(user, sector):
    minute, second = divmod((sector + 150) // 75, 60)
    address = bytes([_bcd(minute), _bcd(second), _bcd((sector + 150) % 75), 1])
    return b"\x00" + b"\xff" * 10 + b"\x00" + address + user + bytes(288)


def _single_track(tmp_path, header):
    """A CHD whose only track is data, as `_uncompressed` writes one; returns it and its sectors."""
    sectors = [bytes([0x40 + n]) * 2048 for n in range(16)]
    sectors[1] = header
    path = tmp_path / "game.chd"
    path.write_bytes(_uncompressed([_raw(s, n) for n, s in enumerate(sectors)], "MODE1_RAW"))
    return path, sectors


def _header(program, count, title=b"ANOTHER TEST TITLE    "):
    head = bytearray(2048)
    head[0:3] = program.to_bytes(3, "big")
    head[3] = count
    head[32:55] = b"PC Engine CD-ROM SYSTEM"
    head[106:128] = title
    return bytes(head)


def test_the_header_says_where_the_boot_program_is_and_how_long(tmp_path):
    path, sectors = _single_track(tmp_path, _header(5, 3))
    digest = hashlib.md5(sectors[1][106:128] + b"".join(sectors[5:8])).hexdigest()
    assert ra.rom_hash(path, "turbografx-cd", tmp_path) == digest


def test_without_the_boot_header_there_is_no_hash(tmp_path):
    path, _ = _single_track(tmp_path, bytes(2048))
    assert ra.rom_hash(path, "turbografx-cd", tmp_path) is None


def test_a_boot_program_past_the_end_of_the_disc_has_no_hash(tmp_path):
    path, _ = _single_track(tmp_path, _header(14, 9))
    assert ra.rom_hash(path, "turbografx-cd", tmp_path) is None


def test_a_disc_of_audio_alone_has_no_hash(tmp_path):
    path = tmp_path / "audio.chd"
    path.write_bytes(_uncompressed([bytes(2352)] * 8, "AUDIO"))
    assert ra.rom_hash(path, "turbografx-cd", tmp_path) is None


def test_only_a_chd_is_hashed_for_turbografx_cd(tmp_path):
    sheet = tmp_path / "game.cue"
    sheet.write_text('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    (tmp_path / "game.bin").write_bytes(b"".join(_raw(bytes(2048), n) for n in range(4)))
    assert ra.rom_hash(sheet, "turbografx-cd", tmp_path) is None


# -- the pipeline -------------------------------------------------------------------

def test_turbografx_cd_is_a_checked_disc_platform():
    assert "turbografx-cd" in ra.DISCS and "turbografx-cd" in ra.CHECKED
    assert "turbografx-cd" not in ra.CARTRIDGES
    assert ra.SYSTEMS["turbografx-cd"] == ra.SYSTEMS["turbografx-16-slash-pc-engine-cd"] == 76
    assert "turbografx-16-slash-pc-engine-cd" in ra.DISCS
    assert ra.hashes_loose("turbografx-cd", "Ys Book I & II (USA).chd")
    for name in ("Ys Book I & II (USA).cue", "Ys Book I & II (USA).bin", "Ys Book I & II (USA).iso"):
        assert not ra.hashes_loose("turbografx-cd", name), name


def _repair(tmp_path):
    from romarr.app import ROMarr
    lib = tmp_path / "roms"
    (lib / "turbografx-cd").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    svc._rescan_library = lambda *a, **k: None
    old = lib / "turbografx-cd" / "Ys Book I & II (Japan).chd"
    old.write_bytes(b"MComprHD" + b"\0" * 4096)  # any other disc
    return svc, lib, old


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Ys Book I & II", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def _sweep(svc, drop):
    from romarr.app import QueueItem
    item = QueueItem(game="Ys Book I & II", platform="turbografx-cd", release="Ys Book I & II",
                     indexer="x", seeders=1, state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def test_a_verified_turbografx_cd_chd_replaces_the_old_one(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    drop = download / "Ys Book I & II (USA).chd"
    drop.write_bytes((FIXTURES / "pce_vraw.chd").read_bytes())
    code, out = svc.request_replacement("Ys Book I & II", "turbografx-cd", str(old), [EXPECTED])
    assert code == 200, out
    item, results = _sweep(svc, drop)
    assert item.state == "imported", results
    assert not old.exists() and (lib / "turbografx-cd" / "Ys Book I & II (USA).chd").is_file()


def test_a_chd_rahasher_cannot_hash_is_refused(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    drop = download / "Ys Book I & II (USA).chd"
    drop.write_bytes((FIXTURES / "pce_pgraw.chd").read_bytes())
    assert svc.request_replacement("Ys Book I & II", "turbografx-cd", str(old), [EXPECTED])[0] == 200
    item, results = _sweep(svc, drop)
    assert item.state == "import-failed", results
    assert old.exists() and not (lib / "turbografx-cd" / "Ys Book I & II (USA).chd").exists()
