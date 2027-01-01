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
import struct
from pathlib import Path

import pytest

from romarr import retroachievements as ra
from romarr import rvz_reader as rvz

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
