"""Reading a DVD CHD's sectors without chdman, as PSP and PS2 DVD games are stored.

`fixtures/dvd_<codec>.chd` were made by `chdman createdvd -c <codec>` (MAME
0.289) from one 8-sector image whose sectors suit different codecs: text for
Huffman, a stereo wave for FLAC, repeated runs for LZMA and deflate. Each
fixture stores every hunk with its codec, and every one decodes to the image
whose SHA-1 chdman records as its data SHA-1. A real PSP CHD of a
real library (54,144 sectors in FLAC, LZMA, deflate, Huffman,
uncompressed and repeated hunks) decodes to exactly what `chdman extractdvd`
writes.
"""

import hashlib
from pathlib import Path

import pytest

from romarr import chd_reader as chd

FIXTURES = Path(__file__).parent / "fixtures"
#: Python 3.14 brought Zstandard into the standard library; without it a zstd hunk is refused.
NEEDS_ZSTD = pytest.mark.skipif(chd.zstd is None, reason="zstd needs compression.zstd (Python 3.14)")
CODECS = ("zlib", "lzma", "huff", "flac", pytest.param("zstd", marks=NEEDS_ZSTD))
#: The image's SHA-1, as chdman reports it for each fixture ("Data SHA1").
DATA_SHA1 = "6ce3057e4a3d041490e36dac849eac2bc470d64e"


def _open(path):
    return chd.open_chd(Path(path).open("rb"))


@pytest.mark.parametrize("codec", CODECS)
def test_each_codec_decodes_the_image_exactly(codec):
    disc = _open(FIXTURES / f"dvd_{codec}.chd")
    assert isinstance(disc, chd.ChdDvd) and disc.sectors == 8 and disc.hunk_bytes == 4096
    assert {disc.codecs[kind] for kind, *_ in disc.map} == {codec.encode()}, "the fixture covers its codec"
    data = b"".join(disc.sector(n) for n in range(disc.sectors))
    assert hashlib.sha1(data).hexdigest() == DATA_SHA1


def test_a_stream_reads_across_sectors_and_hunks():
    disc = _open(FIXTURES / "dvd_lzma.chd")
    stream = chd.DvdStream(disc)
    whole = b"".join(disc.sector(n) for n in range(8))
    stream.seek(3000)
    assert stream.read(6000) == whole[3000:9000]
    assert stream.seek(0, 2) == 8 * 2048 and stream.read(10) == b""


def test_a_cd_chd_still_opens_as_a_cd():
    assert isinstance(_open(FIXTURES / "psx_disc.chd"), chd.ChdCd)


def test_a_sector_past_the_end_is_refused():
    with pytest.raises(ValueError, match="outside"):
        _open(FIXTURES / "dvd_zlib.chd").sector(8)


def _copy(tmp_path, codec, change):
    data = bytearray((FIXTURES / f"dvd_{codec}.chd").read_bytes())
    change(data)
    path = tmp_path / "game.chd"
    path.write_bytes(bytes(data))
    return path


def _hunk_offset(codec, number=1):
    return _open(FIXTURES / f"dvd_{codec}.chd").map[number][2]


@pytest.mark.parametrize("codec", CODECS)
def test_a_damaged_hunk_is_refused(tmp_path, codec):
    at = _hunk_offset(codec) + 6

    def damage(data):
        data[at] ^= 0x5A

    with pytest.raises(ValueError):
        _open(_copy(tmp_path, codec, damage)).sector(2)


def test_a_dvd_chd_without_its_dvd_tag_is_not_read_as_one(tmp_path):
    disc = _open(FIXTURES / "dvd_zlib.chd")
    meta_at = disc.meta_at

    def untag(data):
        data[meta_at:meta_at + 4] = b"XXXX"

    with pytest.raises(ValueError, match="Not a DVD"):
        _open(_copy(tmp_path, "zlib", untag))


def test_an_unknown_codec_is_refused(tmp_path):
    def other(data):
        data[16:20] = b"avhu"

    with pytest.raises(ValueError, match="codec"):
        _open(_copy(tmp_path, "zlib", other)).sector(0)


def test_a_flac_hunk_names_its_byte_order():
    """chdman stores a byte for the samples' order before the frames; anything else is damage."""
    disc = _open(FIXTURES / "dvd_flac.chd")
    kind, length, offset, _ = disc.map[0]
    raw = disc._read(offset, length)
    assert raw[:1] in (b"L", b"B")
    with pytest.raises(ValueError):
        disc._decode(b"flac", b"X" + raw[1:])


def test_huffman_trees_are_read_as_mame_writes_them():
    """The `huff` codec's tree is itself Huffman-coded; a fixture hunk decodes to its CRC."""
    disc = _open(FIXTURES / "dvd_huff.chd")
    for number, (kind, length, offset, crc) in enumerate(disc.map):
        data = disc._decode(b"huff", disc._read(offset, length))
        assert len(data) == 4096 and chd._crc16(data) == crc, number


def _uncompressed_dvd(image):
    """A DVD CHD with no compression, as `chdman createdvd -c none` writes one, of 2048-byte sectors."""
    import struct
    hunk_bytes = 4096
    image = bytes(image) + bytes(-len(image) % 2048)
    hunks = -(-len(image) // hunk_bytes)
    meta_at = 124 + 4 * hunks
    metadata = b"DVD " + b"\x01" + (1).to_bytes(3, "big") + bytes(8) + b"\0"
    first = -(-(meta_at + len(metadata)) // hunk_bytes)
    header = (b"MComprHD" + struct.pack(">II", 124, 5) + bytes(16)
              + struct.pack(">QQQII", len(image), 124, meta_at, hunk_bytes, 2048) + bytes(60))
    table = b"".join((first + n).to_bytes(4, "big") for n in range(hunks))
    body = bytearray(header + table + metadata)
    body += bytes(first * hunk_bytes - len(body))
    body += image + bytes(hunks * hunk_bytes - len(image))
    return bytes(body)


def test_an_uncompressed_dvd_chd_reads_its_image(tmp_path):
    image = bytes(range(256)) * 8 * 5  # five sectors, three hunks with the last half empty
    path = tmp_path / "plain.chd"
    path.write_bytes(_uncompressed_dvd(image))
    disc = _open(path)
    assert isinstance(disc, chd.ChdDvd) and disc.sectors == 5
    assert b"".join(disc.sector(n) for n in range(5)) == image
    assert chd.media(path) == "dvd" and chd.media(FIXTURES / "psx_disc.chd") == "cd"
    assert chd.media(tmp_path / "missing.chd") == "" and chd.media(FIXTURES / "pce_vraw.chd") == "cd"
