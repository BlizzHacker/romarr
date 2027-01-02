"""RetroAchievements' PlayStation 2 hash: the boot executable's name, then its bytes.

rcheevos (`rc_hash_ps2`) reads SYSTEM.CNF's `BOOT2` line for the executable
and hashes its name and contents, an ELF or not. `_disc()` is a small ISO9660
volume holding both, as an ISO, as a cue sheet with a MODE2/2352 bin, as a CD
CHD, and as a DVD CHD. RAHasher 1.8.4 gives all four
the hash the tests expect, and ROMarr's hash equals RAChecker's (RAHasher)
for all 30 PS2 CHDs of a real library, 29 CD CHDs and a DVD one.
"""

import hashlib
import shutil
import struct
from pathlib import Path

import pytest

from format_support import FakeService
from romarr import retroachievements as ra
from test_chd_dvd import _uncompressed_dvd
from test_chd_reader import _uncompressed
from test_retroachievements import _record

#: The hash RAHasher 1.8.4 gives `_disc()` in each of its forms.
RAHASHER = "2f4cec91dda3b616e080d50686956f9d"
EXE = b"SLUS_209.99"


def _elf(size=5000):
    body = bytes((n * 13 + 7) % 251 for n in range(size))
    return b"\x7fELF" + body[4:]


def _image(cnf=b"BOOT2 = cdrom0:\\SLUS_209.99;1\r\nVER = 1.00\r\nVMODE = NTSC\r\n", exe=None,
           name=EXE + b";1"):
    """The volume's 2048-byte sectors: a PVD at 16, the root at 20, SYSTEM.CNF at 21, the ELF from 22."""
    exe = _elf() if exe is None else exe
    image = [bytearray(2048) for _ in range(22 + -(-len(exe) // 2048) + 2)]
    image[16][:7] = b"\x01CD001\x01"
    image[16][128:132] = b"\x00\x08\x08\x00"
    root = _record(b"\x00", 20, 2048, True)
    image[16][156:156 + len(root)] = root
    image[17][:7] = b"\xffCD001\x01"
    entries = root + _record(b"\x01", 20, 2048, True)
    entries += _record(b"SYSTEM.CNF;1", 21, len(cnf)) + _record(name, 22, len(exe))
    image[20][:len(entries)] = entries
    image[21][:len(cnf)] = cnf
    for i in range(0, len(exe), 2048):
        image[22 + i // 2048][:len(exe[i:i + 2048])] = exe[i:i + 2048]
    return [bytes(s) for s in image]


def _bcd(n):
    return (n // 10) << 4 | n % 10


def _mode2(user, sector):
    """A MODE2 form 1 sector: sync, address, mode 2, its subheader twice, the user bytes, EDC/ECC room."""
    minute, second = divmod((sector + 150) // 75, 60)
    address = bytes([_bcd(minute), _bcd(second), _bcd((sector + 150) % 75), 2])
    return b"\x00" + b"\xff" * 10 + b"\x00" + address + bytes(8) + user + bytes(280)


#: ROMarr refuses a PS2 import under 8 MiB, so a download in the pipeline is padded past it.
FULL_SIZE = 4200


def _disc(folder, kind="iso", pad=False, **image):
    sectors = _image(**image)
    if pad:
        sectors += [bytes(2048)] * (FULL_SIZE - len(sectors))
    if kind == "iso":
        path = folder / "game.iso"
        path.write_bytes(b"".join(sectors))
    elif kind == "dvd":
        path = folder / "game.chd"
        path.write_bytes(_uncompressed_dvd(b"".join(sectors)))
    elif kind == "chd":
        path = folder / "game.chd"
        path.write_bytes(_uncompressed([_mode2(s, n) for n, s in enumerate(sectors)], "MODE2_RAW"))
    else:
        (folder / "game.bin").write_bytes(b"".join(_mode2(s, n) for n, s in enumerate(sectors)))
        path = folder / "game.cue"
        path.write_text('FILE "game.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
    return path


@pytest.mark.parametrize("kind", ["iso", "cue", "chd", "dvd"])
def test_a_ps2_disc_hashes_its_boot_executable(tmp_path, kind):
    expected = hashlib.md5(EXE + _elf()).hexdigest()
    assert ra.rom_hash(_disc(tmp_path, kind), "ps2", tmp_path) == expected == RAHASHER


def test_the_boot_line_may_be_spaced_and_lowercase_free_of_the_device(tmp_path):
    path = _disc(tmp_path, cnf=b"VMODE = PAL\nBOOT2=SLUS_209.99;1\n")
    assert ra.rom_hash(path, "ps2", tmp_path) == RAHASHER


def test_the_boot_line_may_put_several_backslashes_after_the_device(tmp_path):
    """rcheevos skips them all; one left over would make an empty folder name and no hash."""
    path = _disc(tmp_path, cnf=b"BOOT2 = cdrom0:\\\\SLUS_209.99;1\r\n")
    assert ra.rom_hash(path, "ps2", tmp_path) == RAHASHER


@pytest.mark.parametrize("change", [
    pytest.param({"cnf": b"BOOT = cdrom:\\SLUS_209.99;1\r\n"}, id="a-playstation-boot-line"),
    pytest.param({"cnf": b"  BOOT2 = cdrom0:\\SLUS_209.99;1\r\n"}, id="not-at-a-line-start"),
    pytest.param({"name": b"SLUS_999.99;1"}, id="names-a-missing-file"),
])
def test_without_a_bootable_executable_there_is_no_hash(tmp_path, change):
    assert ra.rom_hash(_disc(tmp_path, **change), "ps2", tmp_path) is None


def test_an_executable_that_is_not_an_elf_is_hashed_as_rahasher_does(tmp_path):
    """rcheevos only warns; RAHasher 1.8.4 gives this disc f7548217..., its name and bytes."""
    exe = b"MZ" + bytes(4000)
    path = _disc(tmp_path, exe=exe)
    assert ra.rom_hash(path, "ps2", tmp_path) == hashlib.md5(EXE + exe).hexdigest()
    assert ra.rom_hash(path, "ps2", tmp_path) == "f7548217c7c8470904fcfbebb38da275"


def test_a_playstation_disc_is_not_a_ps2_disc(tmp_path):
    from test_retroachievements import _iso
    sectors, _ = _iso()
    path = tmp_path / "ps1.iso"
    path.write_bytes(b"".join(bytes(s) for s in sectors))
    assert ra.rom_hash(path, "ps2", tmp_path) is None


# -- the pipeline -------------------------------------------------------------------

def test_ps2_is_a_checked_disc_platform():
    assert "ps2" in ra.DISCS and "ps2" in ra.CHECKED and "ps2" not in ra.CARTRIDGES
    assert ra.SYSTEMS["ps2"] == 21
    for name in ("Okami (USA).chd", "Okami (USA).iso", "Okami (USA).cue"):
        assert ra.hashes_loose("ps2", name), name


class Chdman(FakeService):
    """The conversion stand-in: createcd and createdvd write a real CHD of the disc, restores give the ISO back."""

    def __init__(self, cd, dvd, **kwargs):
        super().__init__(**kwargs)
        self.chds = {"createcd": cd, "createdvd": dvd}
        self.made: dict[str, tuple[str, bytes]] = {}

    def _create(self, source, mode, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / (source.stem + ".chd")
        shutil.copy(self.chds[mode], out)
        self.made[str(out)] = (source.name, source.read_bytes())
        return out

    def _restore(self, container, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        name, data = self.made[str(container)]
        out = out_dir / name
        out.write_bytes(data)
        return out


def _repair(tmp_path, old_kind):
    from romarr.app import ROMarr
    lib = tmp_path / "roms"
    (lib / "ps2").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    svc._rescan_library = lambda *a, **k: None
    old = lib / "ps2" / "Okami (USA) (Beta).chd"
    other = tmp_path / "other"
    other.mkdir()
    shutil.copy(_disc(other, old_kind, exe=b"\x7fELF" + b"another game" * 300), old)
    chds = tmp_path / "made"
    chds.mkdir()
    for kind in ("chd", "dvd"):
        (chds / kind).mkdir()
        _disc(chds / kind, kind)
    svc._compressatorium_client = lambda: Chdman(chds / "chd" / "game.chd", chds / "dvd" / "game.chd")
    return svc, lib, old


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Okami", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def _sweep(svc, drop):
    from romarr.app import QueueItem
    item = QueueItem(game="Okami", platform="ps2", release="Okami", indexer="x", seeders=1,
                     state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


@pytest.mark.parametrize("old_kind, mode", [("dvd", "createdvd"), ("chd", "createcd")])
def test_an_iso_replacing_a_chd_becomes_a_chd_of_the_same_kind(tmp_path, old_kind, mode):
    from romarr import chd_reader
    svc, lib, old = _repair(tmp_path, old_kind)
    client = svc._compressatorium_client()
    svc._compressatorium_client = lambda: client
    download = tmp_path / "dl"
    download.mkdir()
    _disc(download, pad=True).rename(download / "Okami (USA).iso")
    assert svc.request_replacement("Okami", "ps2", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    filed = [p for p in (lib / "ps2").rglob("*") if p.is_file()]
    assert [p.name for p in filed] == ["Okami (USA).chd"], filed
    assert chd_reader.media(filed[0]) == ("dvd" if old_kind == "dvd" else "cd")
    assert ra.rom_hash(filed[0], "ps2", lib) == RAHASHER and not old.exists()
    calls = [c["mode"] for c in client.calls]
    assert calls[0] == mode, calls
    events = [(e["kind"], e["detail"]) for e in svc.store.history(50) if e["game"] == "Okami"]
    assert any(k == "convert" and "matches the ISO byte for byte" in d for k, d in events), events


def test_a_ps2_disc_of_another_game_is_refused(tmp_path):
    svc, lib, old = _repair(tmp_path, "dvd")
    download = tmp_path / "dl"
    download.mkdir()
    _disc(download, "dvd", pad=True).rename(download / "Okami (USA).chd")
    assert svc.request_replacement("Okami", "ps2", str(old), ["f" * 32])[0] == 200
    item, results = _sweep(svc, download)
    assert (item.state, item.release_fault) == ("import-failed", True), results
    assert RAHASHER in results[0]["reason"] and old.exists()


def test_an_iso_whose_chd_would_take_the_replaced_files_name_is_filed_as_an_iso(tmp_path):
    """`Okami (USA).chd` replaced by `Okami (USA).iso`: its CHD cannot be filed beside the old one."""
    svc, lib, old = _repair(tmp_path, "dvd")
    same = old.with_name("Okami (USA).chd")
    old.rename(same)
    client = svc._compressatorium_client()
    svc._compressatorium_client = lambda: client
    download = tmp_path / "dl"
    download.mkdir()
    _disc(download, pad=True).rename(download / "Okami (USA).iso")
    assert svc.request_replacement("Okami", "ps2", str(same), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    assert [p.name for p in (lib / "ps2").rglob("*") if p.is_file()] == ["Okami (USA).iso"]
    assert client.calls == [], "nothing was converted"
    events = [(e["kind"], e["detail"]) for e in svc.store.history(50) if e["game"] == "Okami"]
    assert any(k == "convert" and "kept as ISO" in d and "already in the library" in d for k, d in events), events


def test_the_chd_an_iso_became_is_indexed_by_its_own_sha1(tmp_path):
    """Later duplicate checks know the CHD that was filed, not the ISO that was delivered."""
    svc, lib, old = _repair(tmp_path, "dvd")
    download = tmp_path / "dl"
    download.mkdir()
    iso = _disc(download, pad=True).rename(download / "Okami (USA).iso")
    delivered = hashlib.sha1(iso.read_bytes(), usedforsecurity=False).hexdigest()
    assert svc.request_replacement("Okami", "ps2", str(old), [RAHASHER])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "imported", results
    [filed] = [p for p in (lib / "ps2").rglob("*") if p.is_file()]
    entry = svc.hashes.by_sha1(hashlib.sha1(filed.read_bytes(), usedforsecurity=False).hexdigest())
    assert entry is not None and entry.path == "ps2/Okami (USA).chd", entry
    assert svc.hashes.by_sha1(delivered) is None, "the ISO was never filed"
