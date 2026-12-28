"""NES, Game Boy, Game Boy Color, Master System, Game Gear and Genesis, hashed as rcheevos does."""

import hashlib
import zipfile

import pytest

from romarr import retroachievements as ra

ROM = bytes(range(256)) * 32 + b"\x5a" * 512          # 8 KiB + 512: no SNES-style skip elsewhere
INES = b"NES\x1a" + bytes([2, 1, 1, 0]) + bytes(8)


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _zip(path, members):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in members:
            bundle.writestr(name, data)
    return path


WHOLE = [("gb", 4, "Game.gb"), ("gbc", 6, "Game.gbc"), ("gb", 4, "Dual.gbc"), ("gbc", 6, "Mono.gb"),
         ("sms", 11, "Game.sms"), ("gamegear", 15, "Game.gg"),
         ("genesis-slash-megadrive", 1, "Game.md"), ("genesis-slash-megadrive", 1, "Game.gen"),
         ("genesis-slash-megadrive", 1, "Game.bin")]


@pytest.mark.parametrize("slug,console,name", WHOLE)
def test_these_cartridges_are_hashed_whole_loose_zipped_and_in_memory(tmp_path, slug, console, name):
    loose = tmp_path / name
    loose.write_bytes(ROM)
    bundle = _zip(tmp_path / "Game.zip", [(name, ROM), ("readme.txt", b"hi")])
    assert ra.SYSTEMS[slug] == console and slug in ra.CARTRIDGES
    assert ra.rom_hash(loose, slug, tmp_path) == md5(ROM)
    assert ra.rom_hash(bundle, slug, tmp_path) == md5(ROM)
    assert ra.content_hash(ROM, slug, name) == md5(ROM)
    assert ra.hashes_file(slug, name) and ra.hashes_file(slug, "Game.zip")


def test_nes_skips_the_ines_header_loose_zipped_and_in_memory(tmp_path):
    headed = INES + ROM
    loose = tmp_path / "Game (USA).nes"
    loose.write_bytes(headed)
    bundle = _zip(tmp_path / "Game (USA).zip", [("Game (USA).nes", headed)])
    assert ra.SYSTEMS["nes"] == 7
    assert ra.rom_hash(loose, "nes", tmp_path) == md5(ROM)
    assert ra.rom_hash(bundle, "nes", tmp_path) == md5(ROM)
    assert ra.content_hash(headed, "nes", loose.name) == md5(ROM)


def test_a_headerless_nes_rom_is_hashed_whole(tmp_path):
    loose = tmp_path / "Game.nes"
    loose.write_bytes(ROM)
    assert ra.rom_hash(loose, "nes", tmp_path) == md5(ROM)
    assert ra.rom_hash(_zip(tmp_path / "Game.zip", [("Game.nes", ROM)]), "nes", tmp_path) == md5(ROM)


def test_a_header_with_no_rom_has_no_hash(tmp_path):
    loose = tmp_path / "Empty.nes"
    loose.write_bytes(INES)
    assert ra.rom_hash(loose, "nes", tmp_path) is None
    assert ra.content_hash(INES, "nes", "Empty.nes") is None
    assert ra.rom_hash(_zip(tmp_path / "Empty.zip", [("Empty.nes", INES)]), "nes", tmp_path) is None


def test_small_roms_hash_through_the_first_bytes(tmp_path):
    tiny = b"\x01\x02\x03"
    bundle = _zip(tmp_path / "Tiny.zip", [("Tiny.sms", tiny)])
    assert ra.rom_hash(bundle, "sms", tmp_path) == md5(tiny)
    headed_tiny = INES + tiny
    assert ra.rom_hash(_zip(tmp_path / "T.zip", [("T.nes", headed_tiny)]), "nes", tmp_path) == md5(tiny)


@pytest.mark.parametrize("slug,name", [
    ("genesis-slash-megadrive", "Game.smd"), ("nes", "Game.fds"), ("nes", "Game.sfc"),
    ("sms", "Game.gg"), ("gamegear", "Game.sms"), ("gb", "Game.gba"),
])
def test_other_formats_are_not_hashed(tmp_path, slug, name):
    path = tmp_path / name
    path.write_bytes(ROM)
    assert ra.rom_hash(path, slug, tmp_path) is None and not ra.hashes_loose(slug, name)


def test_snes_and_gba_are_unchanged(tmp_path):
    sfc, gba = tmp_path / "Game.sfc", tmp_path / "Game.gba"
    sfc.write_bytes(b"x" * 512 + ROM[:8192])
    gba.write_bytes(ROM)
    assert ra.rom_hash(sfc, "snes", tmp_path) == md5(ROM[:8192]), "the copier header is still skipped"
    assert ra.rom_hash(gba, "gba", tmp_path) == md5(ROM)
    headed = b"\0" * 512 + ROM[:8192]
    assert ra.rom_hash(_zip(tmp_path / "S.zip", [("S.smc", headed)]), "snes", tmp_path) == md5(ROM[:8192])


def test_romms_name_for_genesis_is_hashed_the_same(tmp_path):
    bundle = _zip(tmp_path / "Aero the Acro-Bat 2 (USA).zip", [("Aero the Acro-Bat 2 (USA).md", ROM)])
    assert "genesis" in ra.CARTRIDGES and ra.SYSTEMS["genesis"] == 1
    assert ra.rom_hash(bundle, "genesis", tmp_path) == ra.rom_hash(bundle, "genesis-slash-megadrive", tmp_path) == md5(ROM)
    assert ra.hashes_file("genesis", "Game.zip") and ra.content_hash(ROM, "genesis", "Game.md") == md5(ROM)
