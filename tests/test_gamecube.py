"""RetroAchievements' GameCube hash: the disc and apploader headers, then main.dol's segments.

rcheevos (`rc_hash_gamecube`) hashes the disc's first 0x2440 bytes with the
apploader after them (at most 1 MiB), then each of main.dol's 18 segments at
the offset its header gives. The fixtures are the image `test_rvz_reader`
describes, whose segments cross a group boundary. RAHasher 1.8.4 hashes that
image as an ISO to `RAHASHER`; it cannot open RVZ. ROMarr's hash equals
RAChecker's (which turns an RVZ back into an ISO for RAHasher) for all 108
GameCube RVZs of a real library.
"""

import hashlib
import shutil
import struct
from pathlib import Path

import pytest

from romarr import retroachievements as ra
from romarr import rvz_reader as rvz
from format_support import FakeService

FIXTURES = Path(__file__).parent / "fixtures"
RAHASHER = "8b1c5a44aaad33e4139c139d2d09326f"


def _image():
    with (FIXTURES / "gc_lzma.rvz").open("rb") as stream:
        disc = rvz.RvzDisc(stream)
        return disc.read(0, disc.size)


def _iso(folder, image=None, name="game.iso"):
    path = folder / name
    path.write_bytes(_image() if image is None else image)
    return path


@pytest.mark.parametrize("method", ["none", pytest.param("zstd", marks=pytest.mark.skipif(
    rvz.zstd is None, reason="Zstandard needs compression.zstd (Python 3.14)")), "bzip2", "lzma", "lzma2"])
def test_an_rvz_hashes_as_rahasher_hashes_its_iso(tmp_path, method):
    path = tmp_path / "game.rvz"
    path.write_bytes((FIXTURES / f"gc_{method}.rvz").read_bytes())
    assert ra.rom_hash(path, "ngc", tmp_path) == RAHASHER


@pytest.mark.parametrize("name", ["game.iso", "game.gcm"])
def test_an_iso_hashes_as_rahasher_hashes_it(tmp_path, name):
    assert ra.rom_hash(_iso(tmp_path, name=name), "ngc", tmp_path) == RAHASHER


def test_a_disc_without_the_gamecube_magic_word_has_no_hash(tmp_path):
    image = bytearray(_image())
    image[0x1C:0x20] = bytes(4)
    assert ra.rom_hash(_iso(tmp_path, bytes(image)), "ngc", tmp_path) is None


def test_a_segment_past_the_end_of_the_disc_has_no_hash(tmp_path):
    image = bytearray(_image())
    struct.pack_into(">I", image, 0x10000 + 0x90, len(image))  # text 0's size
    assert ra.rom_hash(_iso(tmp_path, bytes(image)), "ngc", tmp_path) is None


def test_the_header_hashed_is_at_most_a_mebibyte(tmp_path):
    """An apploader claiming more than fits is cut at 1 MiB, as rcheevos cuts it."""
    image = bytearray(_image()) + bytes(2 << 20)
    struct.pack_into(">I", image, 0x2454, 8 << 20)
    expected = hashlib.md5(bytes(image[:1 << 20]))
    expected.update(bytes(image[0x12000:0x15000]) + bytes(image[0x17800:0x18800]))
    assert ra.rom_hash(_iso(tmp_path, bytes(image)), "ngc", tmp_path) == expected.hexdigest()


def test_a_damaged_rvz_has_no_hash(tmp_path):
    path = tmp_path / "game.rvz"
    data = bytearray((FIXTURES / "gc_lzma.rvz").read_bytes())
    data[0x60] ^= 1
    path.write_bytes(bytes(data))
    assert ra.rom_hash(path, "ngc", tmp_path) is None


def test_gamecube_is_a_checked_disc_platform():
    assert "ngc" in ra.DISCS and "ngc" in ra.CHECKED and "ngc" not in ra.CARTRIDGES
    assert ra.SYSTEMS["ngc"] == 16
    for name in ("Pikmin (USA).rvz", "Pikmin (USA).iso", "Pikmin (USA).gcm"):
        assert ra.hashes_loose("ngc", name), name
    for name in ("Pikmin (USA).nkit.rvz.wia", "Pikmin (USA).gcz", "Pikmin (USA).wia"):
        assert not ra.hashes_loose("ngc", name), name


# -- the pipeline -------------------------------------------------------------------

#: ROMarr refuses a GameCube import under 8 MiB; bytes after an RVZ's groups, or
#: after the disc's last segment, change neither its image nor its hash.
FULL_SIZE = 8 << 20


def _padded(data):
    return data + bytes(FULL_SIZE - len(data))


class Dolphin(FakeService):
    """The conversion stand-in: dolphin_rvz writes the real RVZ of the disc, a restore gives the ISO back."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.made: dict[str, tuple[str, bytes]] = {}

    def _create(self, source, mode, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / (source.stem + ".rvz")
        shutil.copy(FIXTURES / "gc_lzma.rvz", out)
        self.made[str(out)] = (source.name, source.read_bytes())
        return out

    def _restore(self, container, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        name, data = self.made[str(container)]
        out = out_dir / name
        out.write_bytes(data)
        return out


def _repair(tmp_path):
    from romarr.app import ROMarr
    lib = tmp_path / "roms"
    (lib / "ngc").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    svc._rescan_library = lambda *a, **k: None
    old = lib / "ngc" / "Pikmin (USA) (Demo).rvz"
    old.write_bytes(b"RVZ\x01" + bytes(4096))  # any other disc
    return svc, lib, old


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Pikmin", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def _sweep(svc, drop):
    from romarr.app import QueueItem
    item = QueueItem(game="Pikmin", platform="ngc", release="Pikmin", indexer="x", seeders=1,
                     state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def _events(svc):
    return [(e["kind"], e["detail"]) for e in svc.store.history(50) if e["game"] == "Pikmin"]


def test_a_verified_rvz_replaces_the_old_one(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    (download / "Pikmin (USA).rvz").write_bytes(_padded((FIXTURES / "gc_lzma.rvz").read_bytes()))
    assert svc.request_replacement("Pikmin", "ngc", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    assert [p.name for p in (lib / "ngc").iterdir()] == ["Pikmin (USA).rvz"]


def test_an_iso_replacing_an_rvz_becomes_an_rvz(tmp_path):
    svc, lib, old = _repair(tmp_path)
    service = Dolphin()
    svc._compressatorium_client = lambda: service
    download = tmp_path / "dl"
    download.mkdir()
    (download / "Pikmin (USA).iso").write_bytes(_padded(_image()))
    assert svc.request_replacement("Pikmin", "ngc", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    filed = [p for p in (lib / "ngc").rglob("*") if p.is_file()]
    assert [p.name for p in filed] == ["Pikmin (USA).rvz"], filed
    assert ra.rom_hash(filed[0], "ngc", lib) == RAHASHER and not old.exists()
    assert [c["mode"] for c in service.calls][0] == "dolphin_rvz"
    assert any(k == "convert" and "converted to RVZ by dolphin-tool" in d
               and "matches the ISO byte for byte" in d for k, d in _events(svc)), _events(svc)


def test_without_a_converter_the_iso_is_filed_as_delivered(tmp_path):
    svc, lib, old = _repair(tmp_path)
    svc._compressatorium_client = lambda: None
    download = tmp_path / "dl"
    download.mkdir()
    (download / "Pikmin (USA).iso").write_bytes(_padded(_image()))
    assert svc.request_replacement("Pikmin", "ngc", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    assert [p.name for p in (lib / "ngc").iterdir()] == ["Pikmin (USA).iso"]
    assert any(k == "convert" and "kept as ISO, not converted to RVZ" in d for k, d in _events(svc))



def test_an_iso_whose_rvz_would_take_the_replaced_files_name_is_filed_as_an_iso(tmp_path):
    svc, lib, old = _repair(tmp_path)
    same = old.with_name("Pikmin (USA).rvz")
    old.rename(same)
    service = Dolphin()
    svc._compressatorium_client = lambda: service
    download = tmp_path / "dl"
    download.mkdir()
    (download / "Pikmin (USA).iso").write_bytes(_padded(_image()))
    assert svc.request_replacement("Pikmin", "ngc", str(same), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    assert [p.name for p in (lib / "ngc").iterdir()] == ["Pikmin (USA).iso"] and service.calls == []
    assert any(k == "convert" and "kept as ISO, not converted to RVZ" in d and "already in the library" in d
               for k, d in _events(svc)), _events(svc)


def test_a_gamecube_disc_of_another_game_is_refused(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    (download / "Pikmin (USA).rvz").write_bytes(_padded((FIXTURES / "gc_lzma.rvz").read_bytes()))
    assert svc.request_replacement("Pikmin", "ngc", str(old), ["f" * 32])[0] == 200
    item, results = _sweep(svc, download)
    assert (item.state, item.release_fault) == ("import-failed", True), results
    assert RAHASHER in results[0]["reason"] and old.exists()


def test_a_replacement_keeps_an_rvz_library_rvz_and_a_chd_library_chd():
    from romarr import disc_convert, replacement
    assert disc_convert.kept_format("ngc", "/roms/ngc/Pikmin (USA).rvz", ra.DISCS) == "rvz"
    assert disc_convert.kept_format("ngc", "/roms/ngc/Pikmin (USA).iso", ra.DISCS) == ""
    assert disc_convert.kept_format("psx", "/roms/psx/Game (USA).rvz", ra.DISCS) == ""
    assert disc_convert.kept_format("psx", "/roms/psx/Game (USA).chd", ra.DISCS) == "chd"
    assert replacement.is_format_release("rvz", "Pikmin (USA) [RVZ]")
    assert replacement.is_format_release("rvz", "GameCube collection", "Pikmin (USA).rvz")
    assert not replacement.is_format_release("rvz", "Pikmin (USA)")


def test_a_gcm_replacing_an_rvz_is_filed_as_delivered_and_history_says_why(tmp_path):
    """Compressatorium converts GameCube images from an .iso, so a .gcm stays one, with a reason."""
    svc, lib, old = _repair(tmp_path)
    service = Dolphin()
    svc._compressatorium_client = lambda: service
    download = tmp_path / "dl"
    download.mkdir()
    (download / "Pikmin (USA).gcm").write_bytes(_padded(_image()))
    assert svc.request_replacement("Pikmin", "ngc", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    assert [p.name for p in (lib / "ngc").iterdir()] == ["Pikmin (USA).gcm"] and service.calls == []
    assert any(k == "convert" and "kept as GCM, not converted to RVZ" in d and "takes an .iso" in d
               for k, d in _events(svc)), _events(svc)


def test_an_rvz_delivered_for_an_rvz_records_no_conversion(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    (download / "Pikmin (USA).rvz").write_bytes(_padded((FIXTURES / "gc_lzma.rvz").read_bytes()))
    assert svc.request_replacement("Pikmin", "ngc", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    assert not [d for k, d in _events(svc) if k == "convert"], _events(svc)


def test_a_multi_disc_gamecube_game_is_not_repaired_as_a_set_yet(tmp_path):
    """Its discs would have to be held as CHDs, and GameCube has no CHD hash."""
    svc, lib, old = _repair(tmp_path)
    folder = lib / "ngc" / "Tales of Symphonia (USA)"
    folder.mkdir()
    for n in (1, 2):
        (folder / f"Tales of Symphonia (USA) (Disc {n}).rvz").write_bytes(b"RVZ\x01" + bytes(4096))
    code, out = svc.request_disc_set("Tales of Symphonia", "ngc", str(folder), {
        "name": "Tales of Symphonia (Europe)",
        "discs": [{"disc": n, "name": f"Tales of Symphonia (Europe) (Disc {n})", "hash": c * 32}
                  for n, c in ((1, "a"), (2, "b"))]})
    assert code == 400 and "cannot be repaired as a set yet" in out["error"], out
