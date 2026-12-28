"""Game Boy Advance: RetroAchievements hashes the whole ROM, loose or in a one-ROM zip."""

import hashlib
import io
import json
import zipfile
from urllib.parse import parse_qs, urlsplit

import pytest

from romarr import retroachievements as ra
from tests.test_repairs_single_action import _Client, _service, history, md5  # noqa: F401
from romarr.app import QueueItem

# 8 KiB + 512 bytes: an SNES file this size would lose 512 bytes as a copier header.
ROM = bytes(range(256)) * 32 + b"\xaa" * 512


def _zip(path, members):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in members:
            bundle.writestr(name, data)
    return path


def test_a_gba_rom_is_hashed_whole_with_no_header_skipped(tmp_path):
    rom = tmp_path / "Game (Europe) (En,Fr,De).gba"
    rom.write_bytes(ROM)
    assert ra.rom_hash(rom, "gba", tmp_path) == md5(ROM), "the whole file, header-sized tail or not"
    assert ra.content_hash(ROM, "gba", rom.name) == md5(ROM), "bytes in memory hash like the file"


def test_a_zip_holding_one_gba_rom_hashes_like_the_loose_file(tmp_path):
    bundle = _zip(tmp_path / "Game (USA).zip", [("Game (USA).GBA", ROM), ("readme.txt", b"hello")])
    assert ra.rom_hash(bundle, "gba", tmp_path) == md5(ROM)


@pytest.mark.parametrize("members", [
    [("Game.gba", ROM), ("Game (Rev 1).gba", ROM[::-1])],
    [("Game.sfc", ROM)],
], ids=["two roms", "no gba rom"])
def test_an_ambiguous_gba_zip_has_no_hash(tmp_path, members):
    assert ra.rom_hash(_zip(tmp_path / "Game.zip", members), "gba", tmp_path) is None


def test_formats_stay_with_their_platform(tmp_path):
    sfc, gba = tmp_path / "Game.sfc", tmp_path / "Game.gba"
    sfc.write_bytes(ROM)
    gba.write_bytes(ROM)
    assert ra.rom_hash(sfc, "gba", tmp_path) is None and ra.rom_hash(gba, "snes", tmp_path) is None
    assert ra.content_hash(ROM, "gba", "Game.sfc") is None and ra.content_hash(ROM, "snes", "Game.gba") is None
    assert ra.rom_hash(sfc, "snes", tmp_path) == md5(ROM[512:]), "SNES still skips its copier header"


def test_gba_is_a_cartridge_platform_with_its_console_id():
    assert "gba" in ra.CARTRIDGES and ra.SYSTEMS["gba"] == 5
    assert ra.hashes_loose("gba", "Game.gba") and ra.hashes_file("gba", "Game.zip")
    assert not ra.hashes_loose("gba", "Game.zip") and not ra.hashes_file("gba", "Game.7z")
    assert not ra.hashes_file("gb", "Game.gb"), "Game Boy is not hashed yet"


def test_the_gba_catalogue_is_console_5(monkeypatch):
    calls = []
    digest = "c" * 32

    class Response(io.BytesIO):
        status = 200
        read1 = io.BytesIO.read

    class Connection:
        def __init__(self, host, timeout):
            pass

        def request(self, method, target, **kwargs):
            calls.append(target)

        def getresponse(self):
            return Response(json.dumps([{"ID": 765, "ConsoleID": 5, "NumAchievements": 85,
                                         "Hashes": [digest]}]).encode())

        def close(self):
            pass

    monkeypatch.setattr(ra.http.client, "HTTPSConnection", Connection)
    assert ra.Catalogue().check("gba", "operator-key", digest) == {
        "status": "available", "game_id": 765, "achievements": 85}
    assert parse_qs(urlsplit(calls[0]).query)["i"] == ["5"]


def _sweep_gba(svc, tmp_path, name, data):
    folder = tmp_path / "dl"
    folder.mkdir(exist_ok=True)
    drop = folder / name
    drop.write_bytes(data)
    item = QueueItem(game="Final Fantasy VI Advance", platform="gba", release=name, indexer="x", seeders=1,
                     state="grabbed", download_id="abc", download_client="fake-1")
    client = _Client(drop)
    client._rows[0]["name"] = name
    svc.queue = [item]
    svc.clients = [client]
    svc._import_finished()
    return item


@pytest.fixture
def gba_replacement(tmp_path):
    svc, lib = _service(tmp_path)
    (lib / "gba").mkdir()
    old = lib / "gba" / "Final Fantasy VI Advance (USA).zip"
    _zip(old, [("Final Fantasy VI Advance (USA).gba", b"usa" * 4096)])
    code, out = svc.request_replacement("Final Fantasy VI Advance", "gba", str(old), [md5(ROM)])
    assert code == 200, out
    return svc, lib, old, tmp_path


def test_a_gba_replacement_imports_only_the_required_hash(gba_replacement):
    svc, lib, old, tmp = gba_replacement
    item = _sweep_gba(svc, tmp, "Final Fantasy VI Advance (Europe) (En,Fr,De,Es,It).zip",
                      _zip(tmp / "src.zip", [("Final Fantasy VI Advance (Europe) (En,Fr,De,Es,It).gba", ROM)])
                      .read_bytes())
    assert item.state == "imported", history(svc, "failed")
    filed = list((lib / "gba").glob("Final Fantasy VI Advance (Europe)*"))
    assert len(filed) == 1 and hashlib.md5(filed[0].read_bytes(), usedforsecurity=False).hexdigest() == md5(ROM)
    assert not old.exists(), "the USA file is retired after the verified import"


def test_a_gba_download_with_another_hash_is_refused(gba_replacement):
    svc, lib, old, tmp = gba_replacement
    item = _sweep_gba(svc, tmp, "Final Fantasy VI Advance (USA).gba", b"other" * 4096)
    assert item.state == "import-failed" and item.refused_hash == md5(b"other" * 4096)
    assert old.exists() and any("is not one this request requires" in e["detail"] for e in history(svc, "failed"))


def test_a_replacement_download_the_library_already_holds_is_the_releases_fault(tmp_path):
    svc, lib = _service(tmp_path)
    (lib / "gba").mkdir()
    old = lib / "gba" / "Final Fantasy VI Advance (USA).gba"
    old.write_bytes(b"usa" * 4096)
    assert svc.request_replacement("Final Fantasy VI Advance", "gba", str(old), [md5(ROM)])[0] == 200
    item = _sweep_gba(svc, tmp_path, old.name, ROM)
    assert item.state == "import-failed" and item.release_fault, history(svc, "failed")
    assert any(e["detail"].startswith("already in the library") for e in history(svc, "failed"))
    assert old.read_bytes() == b"usa" * 4096


def test_an_ordinary_download_already_held_is_not_blamed(tmp_path):
    svc, lib = _service(tmp_path)
    (lib / "gba").mkdir()
    (lib / "gba" / "Final Fantasy VI Advance (USA).gba").write_bytes(b"usa" * 4096)
    svc.store.want("Final Fantasy VI Advance", "gba")
    item = _sweep_gba(svc, tmp_path, "Final Fantasy VI Advance (USA).gba", ROM)
    assert item.state in ("import-failed", "import-review") and not item.release_fault, item
