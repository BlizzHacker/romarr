"""Reading RetroAchievements' PlayStation hash straight from a CD CHD.

`fixtures/psx_disc.chd` was made by `chdman createcd` (MAME 0.289) from the
synthetic disc of `test_retroachievements._iso()`: track 1 is that disc as
MODE2/2352 sectors with valid EDC and ECC, track 2 is 40 frames of two sine
waves (`_audio()`), and track 3 is 56 silent frames. chdman stored the data
hunks as `cdlz` with every sector's ECC dropped for regeneration, the audio as
`cdfl`, and the silent hunks as references to the first. `psx_disc_cdzl.chd`
is track 1 alone, made with `-c cdzl`; `psx_disc_cdzs.chd` is the same track
made with `-c cdzs`, as the Zstandard sets of Redump CHDs are.
"""
import math
import struct
from pathlib import Path

import pytest

from romarr import chd_reader as chd
from romarr import flac_reader
from romarr import retroachievements as ra
from test_retroachievements import _iso

FIXTURES = Path(__file__).parent / "fixtures"
DISC, CDZL = FIXTURES / "psx_disc.chd", FIXTURES / "psx_disc_cdzl.chd"
CDZS = FIXTURES / "psx_disc_cdzs.chd"
#: Python 3.14 brought Zstandard into the standard library; without it a cdzs CHD has no hash.
NEEDS_ZSTD = pytest.mark.skipif(chd.zstd is None, reason="cdzs needs compression.zstd (Python 3.14)")


def _audio():
    """Track 2's samples, as the cue's little-endian 16-bit stereo."""
    return b"".join(struct.pack("<hh", int(900 * math.sin(n / 30.0)), int(700 * math.sin(n / 47.0)))
                    for n in range(40 * 588))


def _open(path):
    return chd.ChdCd(path.open("rb"))


@pytest.mark.parametrize("fixture", [DISC, CDZL, pytest.param(CDZS, marks=NEEDS_ZSTD)])
def test_a_chd_hashes_like_the_same_disc_as_an_iso(tmp_path, fixture):
    """Both fixtures hold `_iso()`'s disc, so they hash to its boot executable's hash."""
    image = tmp_path / fixture.name
    image.write_bytes(fixture.read_bytes())
    assert ra.rom_hash(image, "psx", tmp_path) == _iso()[1]


def test_the_fixtures_cover_every_codec_and_hunk_kind():
    """If chdman's choices change, these tests stop covering what they claim to."""
    disc, cdzl = _open(DISC), _open(CDZL)
    used = {disc.codecs[kind] if kind < 4 else kind for kind, *_ in disc.map}
    assert used == {b"cdlz", b"cdfl", 5}
    assert {cdzl.codecs[kind] for kind, *_ in cdzl.map} == {b"cdzl"}
    cdzs = _open(CDZS)
    assert {cdzs.codecs[kind] for kind, *_ in cdzs.map} == {b"cdzs"}
    assert [(t["type"], t["start"], t["frames"]) for t in disc.tracks] == [
        ("MODE2_RAW", 0, 32), ("AUDIO", 32, 40), ("AUDIO", 72, 56)]


def test_data_sectors_come_back_whole_with_their_ecc_regenerated():
    """chdman dropped the sync header and ECC of every data sector, and they are rebuilt exactly."""
    disc = _open(DISC)
    with DISC.open("rb") as stream:
        for number in range(4):
            kind, length, offset, _ = disc.map[number]
            stream.seek(offset)
            assert stream.read(1) == b"\xff", "every frame's ECC was left out for regeneration"
    blocks, _ = _iso()
    track = chd.TrackStream(disc, disc.tracks[0])
    for index, block in enumerate(blocks):
        sector = track.read(chd.SECTOR)
        assert sector[:12] == b"\0" + b"\xff" * 10 + b"\0"
        assert sector[24:2072] == block
        assert any(sector[2076:])  # the P and Q parity are back, and the hunk CRC agreed


def test_flac_audio_and_repeated_hunks_decode_exactly():
    """CHD keeps CD audio big-endian; repeated silent hunks are read from the first."""
    disc = _open(DISC)
    audio = chd.TrackStream(disc, disc.tracks[1]).read()
    source = _audio()
    assert audio == b"".join(source[i + 1:i + 2] + source[i:i + 1] for i in range(0, len(source), 2))
    assert chd.TrackStream(disc, disc.tracks[2]).read() == bytes(56 * chd.SECTOR)


def _copy(tmp_path, change):
    data = bytearray(DISC.read_bytes())
    change(data)
    path = tmp_path / "game.chd"
    path.write_bytes(bytes(data))
    return path


def _hunk_offset(number):
    return _open(DISC).map[number][2]


@pytest.mark.parametrize("change", [
    pytest.param(lambda data: data.__setitem__(slice(_hunk_offset(2) + 40, _hunk_offset(2) + 41),
                                               bytes((data[_hunk_offset(2) + 40] ^ 0x55,))), id="damaged-hunk"),
    pytest.param(lambda data: data.__delitem__(slice(_hunk_offset(2), None)), id="truncated"),
    pytest.param(lambda data: data.__setitem__(104, 1), id="parent"),
    pytest.param(lambda data: data.__setitem__(slice(12, 16), struct.pack(">I", 4)), id="version-4"),
    pytest.param(lambda data: data.__setitem__(slice(16, 20), b"zstd"), id="other-codec"),
    pytest.param(lambda data: data.__setitem__(0, ord("X")), id="not-a-chd"),
])
def test_a_damaged_or_unsupported_chd_has_no_hash(tmp_path, change):
    """A wrong hash would mark a good file for repair, so anything unreadable has none."""
    assert ra.rom_hash(_copy(tmp_path, change), "psx", tmp_path) is None


def test_a_damaged_hunk_is_caught_by_its_crc():
    disc = _open(DISC)
    kind, length, offset, crc = disc.map[2]
    disc.map[2] = (kind, length, offset, crc ^ 1)
    with pytest.raises(ValueError, match="CRC"):
        disc.hunk(2)


def _uncompressed(frames, track_type="MODE2_RAW"):
    """A version 5 CHD with no compression, as `chdman createcd -c none` writes one."""
    hunk_frames = 8
    hunk_bytes = hunk_frames * chd.FRAME
    hunks = -(-len(frames) // hunk_frames)
    meta = f"TRACK:1 TYPE:{track_type} SUBTYPE:NONE FRAMES:{len(frames)} PREGAP:0 PGTYPE:MODE1 PGSUB:RW POSTGAP:0\0"
    meta_at = 124 + 4 * hunks
    metadata = b"CHT2" + b"\x01" + len(meta).to_bytes(3, "big") + bytes(8) + meta.encode()
    first = -(-(meta_at + len(metadata)) // hunk_bytes)
    header = (b"MComprHD" + struct.pack(">II", 124, 5) + bytes(16)
              + struct.pack(">QQQII", hunks * hunk_bytes, 124, meta_at, hunk_bytes, chd.FRAME) + bytes(60))
    # Hunk 1 is left unwritten (offset 0): an uncompressed CHD reads it as zeros.
    table = b"".join((0 if n == 1 else first + n).to_bytes(4, "big") for n in range(hunks))
    body = bytearray(header + table + metadata)
    body += bytes(first * hunk_bytes - len(body))
    padded = frames + [bytes(chd.SECTOR)] * (hunks * hunk_frames - len(frames))
    for n in range(hunks):
        for frame in padded[n * hunk_frames:(n + 1) * hunk_frames]:
            body += frame + bytes(chd.SUBCODE)
    return bytes(body)


def test_an_uncompressed_chd_and_its_unwritten_hunks(tmp_path):
    blocks, expected = _iso()
    frames = [bytes(24) + bytes(block) + bytes(280) for block in blocks]
    for n in range(8, 16):
        frames[n] = bytes(chd.SECTOR)  # hunk 1 is all zeros
    path = tmp_path / "game.chd"
    path.write_bytes(_uncompressed(frames))
    assert ra.rom_hash(path, "psx", tmp_path) == expected


def test_an_audio_first_track_has_no_hash(tmp_path):
    blocks, _ = _iso()
    path = tmp_path / "game.chd"
    path.write_bytes(_uncompressed([bytes(chd.SECTOR)] * len(blocks), "AUDIO"))
    assert ra.rom_hash(path, "psx", tmp_path) is None


def test_flac_frames_are_checked():
    """A FLAC frame whose CRC-16 does not match is refused, not decoded into wrong bytes."""
    disc = _open(DISC)
    kind, length, offset, _ = disc.map[4]
    with DISC.open("rb") as stream:
        stream.seek(offset)
        data = bytearray(stream.read(length))
    samples = 8 * chd.SECTOR // 4
    pcm, used = flac_reader.decode_frames(bytes(data), samples, 2, big_endian=True)
    assert len(pcm) == 8 * chd.SECTOR and 0 < used <= len(data)
    data[used // 2] ^= 0x10
    with pytest.raises(ValueError):
        flac_reader.decode_frames(bytes(data), samples, 2, big_endian=True)


def test_bits_past_the_end_read_as_zero():
    bits = chd._Bits(b"\xa5")
    assert bits.read(4) == 0xA and bits.read(8) == 0x50 and bits.read(3) == 0
    assert bits.overflowed()


@NEEDS_ZSTD
def test_zstandard_hunks_decode_exactly_like_deflate_ones():
    cdzl, cdzs = _open(CDZL), _open(CDZS)
    assert [cdzs.hunk(n) for n in range(4)] == [cdzl.hunk(n) for n in range(4)]


def test_a_damaged_zstandard_hunk_has_no_hash(tmp_path):
    data = bytearray(CDZS.read_bytes())
    kind, length, offset, _ = _open(CDZS).map[2]  # sector 16, where the hash starts
    for at in range(offset + 4, offset + length):  # past the ECC flags and length
        data[at] ^= 0x5A
    path = tmp_path / "game.chd"
    path.write_bytes(bytes(data))
    with pytest.raises(ValueError):
        _open(path).hunk(2)
    assert ra.rom_hash(path, "psx", tmp_path) is None


def test_without_zstandard_a_cdzs_chd_has_no_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(chd, "zstd", None)
    image = tmp_path / CDZS.name
    image.write_bytes(CDZS.read_bytes())
    with pytest.raises(ValueError, match="cdzs"):
        _open(image).hunk(0)
    assert ra.rom_hash(image, "psx", tmp_path) is None


def test_an_oversubscribed_huffman_tree_is_refused():
    # Three codes of one bit each ("1, 1" escapes a length of 1): more than one bit tells apart.
    bits = chd._Bits(bytes([0x11, 0x11, 0x11]))
    with pytest.raises(ValueError, match="tree"):
        chd._Huffman(3, 8, bits)


def _map_at(data):
    return struct.unpack(">Q", bytes(data[40:48]))[0]


@pytest.mark.parametrize("field", [12, 13, 14], ids=["length-bits", "self-bits", "parent-bits"])
def test_a_map_whose_field_widths_are_out_of_range_has_no_hash(tmp_path, field):
    """MAME's map fields are 24 and 48 bits; a wider one is damage, not a reason to stop the scan."""
    path = _copy(tmp_path, lambda data: data.__setitem__(_map_at(data) + field, 255))
    with pytest.raises(ValueError, match="Invalid CHD map"):
        _open(path)
    assert ra.rom_hash(path, "psx", tmp_path) is None


def test_a_map_that_runs_out_before_its_hunks_do_is_refused(tmp_path):
    """A larger logical size asks for more hunks than the map describes; zeros past its end are not entries."""
    def grow(data):
        logical = struct.unpack(">Q", bytes(data[32:40]))[0]
        data[32:40] = struct.pack(">Q", logical * 50)
    path = _copy(tmp_path, grow)
    with pytest.raises(ValueError, match="Truncated CHD map"):
        _open(path)
    assert ra.rom_hash(path, "psx", tmp_path) is None


def test_more_hunks_than_a_dual_layer_dvd_holds_are_refused(tmp_path):
    def grow(data):
        hunk_bytes = struct.unpack(">I", bytes(data[56:60]))[0]
        data[32:40] = struct.pack(">Q", hunk_bytes * (chd._MAX_HUNKS + 1))
    with pytest.raises(ValueError, match="Invalid CHD size"):
        _open(_copy(tmp_path, grow))


def test_a_map_is_kept_in_flat_arrays():
    """Millions of hunks must not cost a tuple apiece."""
    disc = _open(DISC)
    assert isinstance(disc.map, chd._Map) and len(disc.map) == disc.hunks
    assert disc.map.offsets.itemsize == 8 and disc.map.lengths.itemsize >= 4


def test_bits_read_across_byte_boundaries():
    bits = chd._Bits(bytes([0b10110011, 0b01011100, 0xFF]))
    assert bits.peek(3) == 0b101 and bits.read(3) == 0b101
    assert bits.read(7) == 0b1001101 and bits.read(0) == 0
    assert bits.read(14) == 0b01110011111111 and bits.position == 24 and not bits.overflowed()
    assert bits.read(5) == 0 and bits.overflowed()
