"""Reading a GameCube disc from a Dolphin RVZ file without dolphin-tool.

`fixtures/gc_<method>.rvz` were made by `dolphin-tool convert -f rvz -b 32768
-c <method> -l 5` (Dolphin 2503, Debian) from one synthetic 282 KiB GameCube image,
and `dolphin-tool verify` gives each the image's SHA-1. The image holds a disc
header, an apploader, an FST naming one file, main.dol's header and program
text, zeros, and padding as a mastering tool writes it (Dolphin's lagged
Fibonacci generator, a fresh seed per 32 KiB block). Its 9 groups come out
compressed, stored, empty, and packed (padding kept as its seed). A real disc
of a real library, Animal Crossing (USA), 1.46 GB in a 20 MB RVZ,
decodes to exactly the SHA-1 `dolphin-tool verify` gives, 10,929 of its 11,139
groups packed; so do two more whose groups are also compressed and packed
together, with padding that starts inside a block.
"""

import hashlib
import io
import struct
from pathlib import Path

import pytest

from romarr import rvz_reader as rvz

FIXTURES = Path(__file__).parent / "fixtures"
#: Python 3.14 brought Zstandard into the standard library; without it a Zstandard RVZ is refused.
NEEDS_ZSTD = pytest.mark.skipif(rvz.zstd is None, reason="Zstandard needs compression.zstd (Python 3.14)")
ZSTD = pytest.param("zstd", marks=NEEDS_ZSTD)
METHODS = ("none", ZSTD, "bzip2", "lzma", "lzma2")
#: The image's SHA-1, as `dolphin-tool verify` reports it for each fixture.
DATA_SHA1 = "9b9a2408d0a5b7f96af3bcb3553b90aac0520a01"
SIZE = 0x46800


def _open(method):
    return rvz.RvzDisc(io.BytesIO((FIXTURES / f"gc_{method}.rvz").read_bytes()))


@pytest.mark.parametrize("method", METHODS)
def test_each_method_decodes_the_disc_exactly(method):
    disc = _open(method)
    assert disc.size == SIZE and disc.chunk == 32768 and len(disc.groups) == 9
    assert hashlib.sha1(disc.read(0, disc.size)).hexdigest() == DATA_SHA1


@pytest.mark.parametrize("method", METHODS)
def test_the_fixtures_cover_every_kind_of_group(method):
    kinds = set()
    for _at, stored, packed in _open(method).groups:
        kinds.add("empty" if not stored & 0x7FFFFFFF else "packed" if packed
                  else "compressed" if stored >> 31 else "stored")
    assert kinds == ({"stored", "empty", "packed"} if method == "none"
                     else {"compressed", "empty", "packed"})


def test_reads_cross_groups_and_the_disc_header_kept_apart():
    disc = _open("lzma")
    whole = disc.read(0, SIZE)
    assert disc.read(0x70, 0x20) == whole[0x70:0x90]  # 0x80 bytes live in the disc struct
    assert disc.read(0x7F00, 0x10300) == whole[0x7F00:0x18200]
    stream = rvz.RvzStream(disc)
    stream.seek(0x17800)
    assert stream.read(0x1000) == whole[0x17800:0x18800]
    assert stream.seek(0, 2) == SIZE and stream.read(4) == b""


def test_a_read_past_the_end_is_refused():
    with pytest.raises(ValueError, match="outside"):
        _open("none").read(SIZE - 4, 8)


def test_padding_can_start_inside_a_block():
    seed = bytes(range(68))
    block = rvz.junk(seed, 0, rvz.BLOCK)
    assert rvz.junk(seed, 0x2345, 0x100) == block[0x2345:0x2445]
    with pytest.raises(ValueError):
        rvz.junk(seed[:67], 0, 16)


# -- damage and what the reader refuses ----------------------------------------------

def _rewrite(method, change, *, rehash=True):
    """The fixture with its disc struct changed by `change`, its SHA-1s made good again."""
    data = bytearray((FIXTURES / f"gc_{method}.rvz").read_bytes())
    change(data)
    if rehash:
        disc_size, = struct.unpack_from(">I", data, 12)
        data[16:36] = hashlib.sha1(data[0x48:0x48 + disc_size]).digest()
        data[0x34:0x48] = hashlib.sha1(data[:0x34]).digest()
    return io.BytesIO(bytes(data))


def test_a_damaged_header_is_refused():
    def damage(data):
        data[0x48 + 0x30] ^= 1  # inside the disc header copy
    with pytest.raises(ValueError, match="damaged"):
        rvz.RvzDisc(_rewrite("zstd", damage, rehash=False))


@pytest.mark.parametrize("change, message", [
    pytest.param(lambda d: d.__setitem__(slice(0, 4), b"WIA\x01"), "Not an RVZ", id="a-wia-file"),
    pytest.param(lambda d: struct.pack_into(">I", d, 0x48, 2), "Not a GameCube", id="a-wii-disc"),
    pytest.param(lambda d: struct.pack_into(">I", d, 0x48 + 4, 1), "compression", id="purge"),
    pytest.param(lambda d: struct.pack_into(">I", d, 0x48 + 12, 40000), "chunk", id="odd-chunk"),
    pytest.param(lambda d: struct.pack_into(">I", d, 8, 0x02000000), "newer", id="a-newer-version"),
])
def test_what_the_reader_does_not_read_is_refused(change, message):
    with pytest.raises(ValueError, match=message):
        rvz.RvzDisc(_rewrite("zstd", change))


@pytest.mark.parametrize("method", [ZSTD, "bzip2", "lzma", "lzma2"])
def test_a_damaged_compressed_group_is_refused(method):
    at4 = _open(method).groups[2][0]

    def damage(data):
        data[at4 * 4 + 20] ^= 0x5A
    with pytest.raises(ValueError, match="decompress"):
        rvz.RvzDisc(_rewrite(method, damage, rehash=False)).read(2 * 0x8000, 16)


def test_a_damaged_packed_group_is_refused():
    at4 = _open("none").groups[1][0]

    def damage(data):
        data[at4 * 4 + 3] ^= 0x10  # the padding run's length
    with pytest.raises(ValueError, match="packed"):
        rvz.RvzDisc(_rewrite("none", damage, rehash=False)).read(0x8000, 16)


def test_a_padding_run_longer_than_its_group_is_refused_before_it_is_made():
    with pytest.raises(ValueError, match="too long"):
        rvz._unpack(struct.pack(">I", 0x80000000 | 0x7FFFFFFF) + bytes(68), 0, 0x8000)


def test_a_truncated_file_is_refused():
    data = (FIXTURES / "gc_zstd.rvz").read_bytes()
    with pytest.raises(ValueError):
        rvz.RvzDisc(io.BytesIO(data[:len(data) - 4096])).read(0, SIZE)


def test_zstandard_needs_python_3_14(monkeypatch):
    monkeypatch.setattr(rvz, "zstd", None)
    with pytest.raises(ValueError, match="Python 3.14"):
        _open("zstd")
    assert hashlib.sha1(_open("lzma").read(0, SIZE)).hexdigest() == DATA_SHA1


# -- a header asks for more than a GameCube disc holds: refused before anything is made --

@pytest.mark.parametrize("field, value, message", [
    pytest.param(0xB4, ">I", "more data entries", id="raw-entries"),
    pytest.param(0xC4, ">I", "more data entries", id="groups"),
    pytest.param(0xC0, ">I", "table is larger", id="raw-table-bytes"),
    pytest.param(0xD0, ">I", "table is larger", id="group-table-bytes"),
])
def test_table_sizes_past_a_gamecube_discs_are_refused(field, value, message):
    def inflate(data):
        struct.pack_into(value, data, 0x48 + field, 0x7FFFFFF0)
    with pytest.raises(ValueError, match=message):
        rvz.RvzDisc(_rewrite("none", inflate))


def test_a_disc_larger_than_a_gamecube_disc_is_refused():
    def inflate(data):
        struct.pack_into(">Q", data, 36, 8 << 30)
    with pytest.raises(ValueError, match="larger than a GameCube disc"):
        rvz.RvzDisc(_rewrite("none", inflate))


def test_a_group_claiming_more_packed_bytes_than_it_holds_is_refused_before_decoding():
    disc = _open("none")
    group_at = struct.unpack_from(">Q", (FIXTURES / "gc_none.rvz").read_bytes(), 0x48 + 0xC8)[0]
    packed = next(n for n, g in enumerate(disc.groups) if g[2])

    def inflate(data):
        struct.pack_into(">I", data, group_at + packed * 12 + 8, 16 << 20)
    with pytest.raises(ValueError, match="larger than the data it holds"):
        rvz.RvzDisc(_rewrite("none", inflate, rehash=False)).read(packed * 0x8000, 16)


def test_one_group_read_for_two_lengths_is_decoded_for_each_and_never_loops():
    """Two data entries naming one group with different lengths: no stale cache, no endless read."""
    import threading

    disc = _open("none")
    # Group 2 is stored whole: read first as a 0x100-byte tail, then as a full group.
    disc.raw = [(0, 0x10100, 0, 3), (0x20000, 0x8000, 2, 1)]
    done = []

    def reads():
        try:
            disc.read(0x10000, 16)
            disc.read(0x20200, 16)
            done.append("read")
        except ValueError:
            done.append("refused")
    worker = threading.Thread(target=reads, daemon=True)
    worker.start()
    worker.join(5)
    assert done, "the read made no progress"


@pytest.mark.parametrize("method, prop", [("lzma2", lambda d: d.__setitem__(0x48 + 0xD5, 40)),
                                          ("lzma", lambda d: d.__setitem__(slice(0x48 + 0xD6, 0x48 + 0xDA),
                                                                           b"\xff\xff\xff\xff"))])
def test_an_lzma_dictionary_is_bounded_whatever_the_header_asks(method, prop):
    """A header asking for a 4 GiB dictionary gets one no larger than a group, and still decodes."""
    disc = rvz.RvzDisc(_rewrite(method, prop))
    assert disc._filters[0]["dict_size"] <= rvz._slack(rvz.MAX_CHUNK)
    assert hashlib.sha1(disc.read(0, SIZE)).hexdigest() == DATA_SHA1


def test_empty_padding_runs_start_no_generator(monkeypatch):
    """A group of many zero-length junk runs costs nothing per run, and still decodes its data."""
    calls = []
    real = rvz.junk
    monkeypatch.setattr(rvz, "junk", lambda *a: calls.append(a) or real(*a))
    empty = struct.pack(">I", 0x80000000) + bytes(68)
    data = empty * 1000 + struct.pack(">I", 4) + b"GAME"
    assert rvz._unpack(data, 0, 4) == b"GAME"
    assert calls == []
    with pytest.raises(ValueError, match="68 bytes"):
        rvz._unpack(struct.pack(">I", 0x80000000) + bytes(10), 0, 0)
