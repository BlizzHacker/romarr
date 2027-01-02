"""Read sectors from a CD or DVD CHD without chdman.

RetroAchievements identifies a PlayStation disc by a few files on it, the
boot executable and the name it is booted by, not by the whole image. Those
files are a few hundred kilobytes of a disc that may be 700 MB, so ROMarr
reads them straight from the CHD: it decodes the hunk map, then only the
hunks that hold the sectors asked for. Nothing is extracted to disk and no
external tool is needed.

This covers what `chdman createcd` writes: CHD version 5, an uncompressed or
Huffman-coded map, and the `cdlz` (LZMA), `cdzl` (deflate), `cdzs` (Zstandard)
and `cdfl` (FLAC) codecs, plus uncompressed hunks and hunks that repeat an
earlier one. `cdzs` needs Python 3.14's `compression.zstd`. A CHD
with a parent, or another codec, is refused with ValueError, as is any hunk
whose CRC does not match the map's. `ChdDvd` reads what `chdman createdvd`
writes, 2048-byte sectors as an ISO holds them, with the `zlib`, `lzma`,
`zstd`, `huff` (Huffman) and `flac` codecs. Formats follow MAME's `chd.cpp`,
`chdcodec.cpp`, `huffman.cpp` and `cdrom.cpp`, and libchdr's `chd.c`.
"""

from __future__ import annotations

import binascii
import lzma
import struct
import zlib
from array import array
from collections import OrderedDict

try:
    from compression import zstd
except ImportError:  # Python before 3.14: a cdzs CHD has no hash
    zstd = None

from .flac_reader import decode_frames

MAGIC = b"MComprHD"
FRAME = 2448          # one CD frame in a CHD: 2352 bytes of sector, 96 of subcode
SECTOR = 2352
SUBCODE = 96
_HEADER = 124
_TRACK_TAGS = (b"CHT2", b"CHTR")
#: A GD-ROM's tracks (Dreamcast), as chdman writes them from a GDI or a cue sheet.
_GD_TAG = b"CHGD"
#: `chdman createdvd`'s metadata tag, and a DVD sector's size.
_DVD_TAG = b"DVD "
DVD_SECTOR = 2048
_MAX_METADATA = 256
_MAX_HUNK = 1 << 20
#: A dual-layer DVD in 2048-byte hunks, chdman's smallest, is 4,173,824 hunks.
_MAX_HUNKS = 1 << 22
_CACHE = 8

# Map entry kinds (MAME chd.h).
_TYPE_0, _TYPE_3, _NONE, _SELF, _PARENT = 0, 3, 4, 5, 6
_RLE_SMALL, _RLE_LARGE, _SELF_0, _SELF_1, _PARENT_SELF, _PARENT_0, _PARENT_1 = 7, 8, 9, 10, 11, 12, 13

#: Where a track's 2048 bytes of user data start in its 2352-byte frame.
DATA_OFFSET = {"MODE1": 0, "MODE1/2048": 0, "MODE1_RAW": 16, "MODE1/2352": 16,
               "MODE2": 8, "MODE2/2336": 8, "MODE2_FORM1": 0, "MODE2/2048": 0,
               "MODE2_FORM_MIX": 8, "MODE2_RAW": 24, "MODE2/2352": 24}


def _crc16(data) -> int:
    """MAME's CRC-16 (CCITT, initial value 0xFFFF)."""
    return binascii.crc_hqx(data, 0xFFFF)


def _track_fields(text):
    """chdman's track metadata ("TRACK:1 TYPE:MODE2_RAW FRAMES:32 ..."), as a dict of its fields."""
    fields = {}
    for word in text.split():
        key, colon, value = word.partition(":")
        if colon and value and key.isalpha() and key.isupper():
            fields[key] = value
    return fields


class _Bits:
    """An MSB-first bit reader; reading past the end yields zero bits, as MAME's does.

    It reads the bytes themselves, so a map costs its own size in memory.
    """

    def __init__(self, data):
        self.data = bytes(data)
        self.total = len(self.data) * 8
        self.position = 0

    def peek(self, count):
        if not count:
            return 0
        start = self.position
        first, last = start >> 3, (start + count + 7) >> 3
        chunk = self.data[first:last]
        value = int.from_bytes(chunk, "big") << 8 * (last - first - len(chunk))
        return (value >> ((last << 3) - start - count)) & ((1 << count) - 1)

    def read(self, count):
        value = self.peek(count)
        self.position += count
        return value

    def overflowed(self):
        return self.position > self.total


class _Huffman:
    """MAME's canonical Huffman decoder, with its RLE-coded tree (`import_tree_rle`)."""

    def __init__(self, codes, maxbits, bits):
        width = 5 if maxbits >= 16 else 4 if maxbits >= 8 else 3
        lengths = []
        while len(lengths) < codes:
            value = bits.read(width)
            if value != 1:
                lengths.append(value)
                continue
            value = bits.read(width)
            if value == 1:
                lengths.append(1)
                continue
            repeat = bits.read(width) + 3
            if len(lengths) + repeat > codes:
                raise ValueError("Invalid CHD map tree")
            lengths.extend([value] * repeat)
        self._build(lengths, maxbits, bits)

    @classmethod
    def coded(cls, codes, maxbits, bits):
        """A decoder whose tree is itself Huffman-coded, as MAME's `import_tree_huffman` reads it."""
        small = cls.__new__(cls)
        lengths = [bits.read(3)]
        start, count = bits.read(3) + 1, 0
        for index in range(1, 24):
            if index < start or count == 7:
                lengths.append(0)
            else:
                count = bits.read(3)
                lengths.append(0 if count == 7 else count)
        small._build(lengths, 6, bits)
        full = 0
        temp = codes - 9
        while temp:
            temp >>= 1
            full += 1
        lengths, last = [], 0
        while len(lengths) < codes:
            value = small.decode()
            if value:
                last = value - 1
                lengths.append(last)
                continue
            repeat = bits.read(3) + 2
            if repeat == 9:
                repeat += bits.read(full)
            lengths.extend([last] * min(repeat, codes - len(lengths)))
        tree = cls.__new__(cls)
        tree._build(lengths, maxbits, bits)
        return tree

    def _build(self, lengths, maxbits, bits):
        """Assign canonical codes to `lengths` and build the lookup table (MAME's `assign_canonical_codes`)."""
        if bits.overflowed() or any(length > maxbits for length in lengths):
            raise ValueError("Invalid CHD map tree")
        histogram = [0] * 33
        for length in lengths:
            histogram[length] += 1
        start = 0
        for length in range(32, 0, -1):
            following = (start + histogram[length]) >> 1
            if length != 1 and following * 2 != start + histogram[length]:
                raise ValueError("Invalid CHD map tree")
            histogram[length], start = start, following
        self.maxbits = maxbits
        self.table = [None] * (1 << maxbits)
        for symbol, length in enumerate(lengths):
            if not length:
                continue
            code = histogram[length]
            histogram[length] += 1
            shift = maxbits - length
            if (code + 1) << shift > len(self.table):
                # More codes of this length than its bits can tell apart.
                raise ValueError("Invalid CHD map tree")
            for index in range(code << shift, (code + 1) << shift):
                self.table[index] = (symbol, length)
        self.bits = bits

    def decode(self):
        entry = self.table[self.bits.peek(self.maxbits)]
        if entry is None:
            raise ValueError("Invalid CHD map code")
        self.bits.position += entry[1]
        return entry[0]


def _zeros(code, count):
    table = array(code)
    table.frombytes(bytes(table.itemsize * count))
    return table


class _Map:
    """Each hunk's (kind, length, offset, crc) in flat arrays, about 15 bytes a hunk.

    A DVD CHD has millions of hunks; a tuple apiece would cost over 100 bytes each.
    """

    def __init__(self, hunks):
        self.kinds = bytearray(hunks)
        self.lengths, self.offsets, self.crcs = _zeros("I", hunks), _zeros("Q", hunks), _zeros("H", hunks)

    def __len__(self):
        return len(self.kinds)

    def __getitem__(self, number):
        return self.kinds[number], self.lengths[number], self.offsets[number], self.crcs[number]

    def __setitem__(self, number, row):
        self.kinds[number], self.lengths[number], self.offsets[number], self.crcs[number] = row

    def __iter__(self):
        return (self[number] for number in range(len(self)))


class _RawMap:
    """An uncompressed CHD's map: each hunk's place in the file, four bytes apiece, read on demand."""

    def __init__(self, raw, hunk_bytes):
        self.raw, self.hunk_bytes, self.changed = raw, hunk_bytes, {}

    def __len__(self):
        return len(self.raw) // 4

    def __getitem__(self, number):
        if not 0 <= number < len(self):
            raise IndexError(number)
        if number in self.changed:
            return self.changed[number]
        at = number * 4
        return _NONE, self.hunk_bytes, int.from_bytes(self.raw[at:at + 4], "big") * self.hunk_bytes, None

    def __setitem__(self, number, row):
        self.changed[number] = row

    def __iter__(self):
        return (self[number] for number in range(len(self)))


def _ecc_tables():
    low = [((i << 1) ^ (0x11D if i & 0x80 else 0)) & 0xFF for i in range(256)]
    high = [0] * 256
    for i in range(256):
        high[low[i] ^ i] = i
    return bytes(low), bytes(high)


_ECC_LOW, _ECC_HIGH = _ecc_tables()
# The bytes each P and Q parity pair covers, from the header on (ECMA-130 annex A).
_P_ROWS = [tuple(byte + 86 * row for row in range(24)) for byte in range(86)]
_Q_ROWS = [tuple(2 * ((44 * row + 43 * (byte // 2)) % 1118) + (byte & 1) for row in range(43))
           for byte in range(52)]
_SYNC = b"\0" + b"\xff" * 10 + b"\0"


def _regenerate(hunk, at):
    """Restore the sync header and P/Q ECC of the sector at `at`, as MAME's ecc_generate does."""
    hunk[at:at + 12] = _SYNC
    source = bytearray(hunk[at + 12:at + 12 + 2236])
    if hunk[at + 15] == 2:
        source[0:4] = b"\0\0\0\0"
    low, high = _ECC_LOW, _ECC_HIGH
    for rows, parity, count in ((_P_ROWS, 2076, 86), (_Q_ROWS, 2248, 52)):
        for byte, row in enumerate(rows):
            first = second = 0
            for offset in row:
                value = source[offset]
                first = low[first ^ value]
                second ^= value
            first = high[low[first] ^ second]
            second ^= first
            hunk[at + parity + byte] = first
            hunk[at + parity + count + byte] = second
            if parity == 2076:  # Q covers P
                source[2064 + byte] = first
                source[2150 + byte] = second


def _lzma_dictionary(size):
    """The dictionary LZMA's encoder settles on at level 9 for one hunk (LzmaEncProps_Normalize)."""
    for shift in range(11, 31):
        if size <= 2 << shift:
            return 2 << shift
        if size <= 3 << shift:
            return 3 << shift
    return 1 << 26


class _Chd:
    """A read-only version 5 CHD: its header, its hunk map, and any hunk decompressed."""

    def __init__(self, stream):
        self.stream = stream
        header = self._read(0, _HEADER)
        if header[:8] != MAGIC:
            raise ValueError("Not a CHD")
        length, version = struct.unpack(">II", header[8:16])
        if version != 5 or length != _HEADER:
            raise ValueError("Only CHD version 5 is supported")
        self.codecs = [header[16 + 4 * i:20 + 4 * i] for i in range(4)]
        (self.logical, self.map_at, self.meta_at, self.hunk_bytes,
         self.unit_bytes) = struct.unpack(">QQQII", header[32:64])
        if any(header[104:124]):
            raise ValueError("CHDs with a parent are unsupported")
        if not 0 < self.hunk_bytes <= _MAX_HUNK:
            raise ValueError("Invalid CHD hunk size")
        self.hunks = -(-self.logical // self.hunk_bytes)
        if not self.hunks or self.hunks > _MAX_HUNKS:
            raise ValueError("Invalid CHD size")
        self._layout()
        self.map = self._map()
        self._cache = OrderedDict()

    def _layout(self):
        """Check the CHD holds this kind of media, and read what describes it."""
        raise NotImplementedError

    def _decode(self, codec, data):
        raise NotImplementedError

    def _metadata(self):
        """Each metadata entry as (tag, offset of its data, its size)."""
        rows, offset, seen = [], self.meta_at, set()
        while offset:
            if offset in seen or len(seen) >= _MAX_METADATA:
                raise ValueError("Invalid CHD metadata")
            seen.add(offset)
            entry = self._read(offset, 16)
            rows.append((entry[:4], offset + 16, int.from_bytes(entry[5:8], "big")))
            offset = int.from_bytes(entry[8:16], "big")
        return rows

    def _read(self, offset, size):
        self.stream.seek(offset)
        data = self.stream.read(size)
        if len(data) != size:
            raise ValueError("Truncated CHD")
        return data

    def _map(self):
        """Each hunk as (kind, length, offset, crc), in a `_Map` or `_RawMap`."""
        if not any(self.codecs[0]):
            return _RawMap(self._read(self.map_at, self.hunks * 4), self.hunk_bytes)
        head = self._read(self.map_at, 16)
        size = int.from_bytes(head[0:4], "big")
        first = int.from_bytes(head[4:10], "big")
        crc = int.from_bytes(head[10:12], "big")
        length_bits, self_bits, parent_bits = head[12], head[13], head[14]
        # MAME's map entry holds a length in 24 bits and an offset in 48; an entry
        # takes at most 7 bytes of the compressed map, a kind code included.
        if (size > 7 * self.hunks + 1024 or length_bits > 24 or self_bits > 48
                or parent_bits > 48):
            raise ValueError("Invalid CHD map")
        bits = _Bits(self._read(self.map_at + 16, size))
        tree = _Huffman(16, 8, bits)
        kinds, last, repeat = bytearray(self.hunks), 0, 0
        for number in range(self.hunks):
            if repeat:
                repeat -= 1
            else:
                if bits.position > bits.total:
                    raise ValueError("Truncated CHD map")
                value = tree.decode()
                if value == _RLE_SMALL:
                    repeat = 2 + tree.decode()
                elif value == _RLE_LARGE:
                    repeat = 2 + 16 + (tree.decode() << 4)
                    repeat += tree.decode()
                else:
                    last = value
            kinds[number] = last
        rows, raw, checked, at, last_self, last_parent = _Map(self.hunks), bytearray(), 0xFFFF, first, 0, 0
        for number, kind in enumerate(kinds):
            length = crc16 = 0
            offset = at
            if _TYPE_0 <= kind <= _TYPE_3:
                length = bits.read(length_bits)
                at += length
                crc16 = bits.read(16)
            elif kind == _NONE:
                length = self.hunk_bytes
                at += length
                crc16 = bits.read(16)
            elif kind == _SELF:
                offset = last_self = bits.read(self_bits)
            elif kind == _PARENT:
                offset = last_parent = bits.read(parent_bits)
            elif kind in (_SELF_0, _SELF_1):
                last_self += kind == _SELF_1
                kind, offset = _SELF, last_self
            elif kind == _PARENT_SELF:
                kind = _PARENT
                offset = last_parent = number * self.hunk_bytes // self.unit_bytes
            elif kind in (_PARENT_0, _PARENT_1):
                if kind == _PARENT_1:
                    last_parent += self.hunk_bytes // self.unit_bytes
                kind, offset = _PARENT, last_parent
            else:
                raise ValueError("Invalid CHD map entry")
            if bits.position > bits.total or offset >> 48:
                raise ValueError("Truncated CHD map" if bits.position > bits.total else "Invalid CHD map entry")
            raw += bytes((kind,)) + length.to_bytes(3, "big") + offset.to_bytes(6, "big") + crc16.to_bytes(2, "big")
            if len(raw) >= 1 << 16:
                checked, raw = binascii.crc_hqx(raw, checked), bytearray()
            rows[number] = (kind, length, offset, crc16)
        if binascii.crc_hqx(raw, checked) != crc:
            raise ValueError("CHD map CRC mismatch")
        return rows

    def hunk(self, number, depth=0):
        """The decompressed bytes of one hunk."""
        if not 0 <= number < self.hunks:
            raise ValueError("Read past the end of the CHD")
        cached = self._cache.get(number)
        if cached is not None:
            self._cache.move_to_end(number)
            return cached
        kind, length, offset, crc = self.map[number]
        if kind == _SELF:
            if offset >= number or depth > 4:
                raise ValueError("Invalid CHD hunk reference")
            data = self.hunk(offset, depth + 1)
        elif kind == _PARENT:
            raise ValueError("CHDs with a parent are unsupported")
        elif kind == _NONE and crc is None and not offset:
            data = bytes(self.hunk_bytes)  # an uncompressed CHD's unwritten hunk
        elif kind == _NONE:
            data = self._read(offset, self.hunk_bytes)
        else:
            data = self._decode(self.codecs[kind], self._read(offset, length))
        if crc is not None and kind != _SELF and _crc16(data) != crc:
            raise ValueError("CHD hunk CRC mismatch")
        self._cache[number] = data
        if len(self._cache) > _CACHE:
            self._cache.popitem(last=False)
        return data


class ChdCd(_Chd):
    """A read-only CD CHD: its tracks and the 2352-byte sector of any frame."""

    def _layout(self):
        if self.hunk_bytes % FRAME or self.unit_bytes != FRAME:
            raise ValueError("Not a CD CHD")
        self.frames_per_hunk = self.hunk_bytes // FRAME
        self.tracks = self._tracks()

    def _tracks(self):
        """CD track metadata, in order, as dicts with number, type, frames, and start frame."""
        rows = []
        self.gdrom = False
        for tag, at, size in self._metadata():
            if tag in _TRACK_TAGS or tag == _GD_TAG:
                self.gdrom = self.gdrom or tag == _GD_TAG
                text = self._read(at, min(size, 1024)).split(b"\0", 1)[0].decode("ascii", "replace")
                fields = _track_fields(text)
                try:
                    rows.append({"number": int(fields["TRACK"]), "type": fields["TYPE"],
                                 "frames": int(fields["FRAMES"]), "pregap": int(fields.get("PREGAP", 0)),
                                 "pgtype": fields.get("PGTYPE", "")})
                except (KeyError, ValueError):
                    raise ValueError("Invalid CHD track metadata") from None
        rows.sort(key=lambda row: row["number"])
        if not rows or [row["number"] for row in rows] != list(range(1, len(rows) + 1)):
            raise ValueError("No CD tracks in this CHD")
        start = lba = 0
        for row in rows:
            row["start"] = start
            # Where the track is on the disc. chdman pads every track in the
            # CHD to a multiple of four frames, but not on the disc; a GD-ROM
            # track's own padding (PAD) is already counted in its FRAMES, so the
            # high-density area's first track starts at sector 45000.
            row["lba"] = lba
            start += row["frames"] + (-row["frames"] % 4)
            lba += row["frames"]
        if start > self.hunks * self.frames_per_hunk:
            raise ValueError("Invalid CHD track layout")
        return rows

    def _decode(self, codec, data):
        frames = self.frames_per_hunk
        sectors = frames * SECTOR
        if codec == b"cdfl":
            base, used = decode_frames(data, sectors // 4, 2, big_endian=True)
            subcode = _inflate(data[used:], frames * SUBCODE)
            return _interleave(base, subcode, frames)
        if codec not in (b"cdlz", b"cdzl", b"cdzs"):
            raise ValueError(f"Unsupported CHD codec {codec.decode('latin-1')!r}")
        ecc = (frames + 7) // 8
        wide = 3 if self.hunk_bytes >= 65536 else 2
        if len(data) < ecc + wide:
            raise ValueError("Truncated CHD hunk")
        split = ecc + wide + int.from_bytes(data[ecc:ecc + wide], "big")
        if split > len(data):
            raise ValueError("Truncated CHD hunk")
        body = data[ecc + wide:split]
        if codec == b"cdlz":
            base = _unlzma(body, sectors, _lzma_dictionary(self.hunk_bytes))
        elif codec == b"cdzs":
            base = _unzstd(body, sectors)
        else:
            base = _inflate(body, sectors)
        # cdzs compresses the subcode with Zstandard too; cdlz and cdzl with deflate.
        if codec == b"cdzs":
            subcode = _unzstd(data[split:], frames * SUBCODE)
        else:
            subcode = _inflate(data[split:], frames * SUBCODE)
        hunk = bytearray(_interleave(base, subcode, frames))
        for frame in range(frames):
            if data[frame // 8] & (1 << (frame % 8)):
                # chdman drops a sector's sync header and ECC when they can
                # be regenerated; the hunk's CRC covers them as regenerated.
                _regenerate(hunk, frame * FRAME)
        return bytes(hunk)

    def frame(self, index):
        """The 2352-byte sector of one frame, counted from the start of the disc."""
        hunk, within = divmod(index, self.frames_per_hunk)
        data = self.hunk(hunk)
        return data[within * FRAME:within * FRAME + SECTOR]


class ChdDvd(_Chd):
    """A read-only DVD CHD, as `chdman createdvd` writes one: 2048-byte sectors, as an ISO holds them."""

    def _layout(self):
        if self.unit_bytes != DVD_SECTOR or self.hunk_bytes % DVD_SECTOR or self.logical % DVD_SECTOR:
            raise ValueError("Not a DVD CHD")
        if not any(tag == _DVD_TAG for tag, _, _ in self._metadata()):
            raise ValueError("Not a DVD CHD")
        self.sectors = self.logical // DVD_SECTOR

    def _decode(self, codec, data):
        size = self.hunk_bytes
        if codec == b"zlib":
            return _inflate(data, size)
        if codec == b"lzma":
            return _unlzma(data, size, _lzma_dictionary(size))
        if codec == b"zstd":
            return _unzstd(data, size)
        if codec == b"huff":
            return _unhuff(data, size)
        if codec == b"flac":
            # A byte saying which order the 16-bit samples were in, then
            # FLAC frames of two channels (chd_flac_decompressor).
            if not data or data[0] not in b"LB":
                raise ValueError("Damaged CHD hunk")
            out, _ = decode_frames(data[1:], size // 4, 2, big_endian=data[0] == ord("B"))
            if len(out) != size:
                raise ValueError("Damaged CHD hunk")
            return out
        raise ValueError(f"Unsupported CHD codec {codec.decode('latin-1')!r}")

    def sector(self, number):
        """One 2048-byte sector, counted from the start of the disc."""
        if not 0 <= number < self.sectors:
            raise ValueError("Sector outside the disc")
        hunk, within = divmod(number * DVD_SECTOR, self.hunk_bytes)
        return self.hunk(hunk)[within:within + DVD_SECTOR]


class DvdStream:
    """A DVD CHD as a file of 2048-byte sectors, for ROMarr's ISO9660 reader."""

    def __init__(self, chd):
        self.chd = chd
        self.size = chd.sectors * DVD_SECTOR
        self.position = 0

    def seek(self, offset, whence=0):
        self.position = offset if whence == 0 else self.position + offset if whence == 1 else self.size + offset
        return self.position

    def tell(self):
        return self.position

    def read(self, size=-1):
        end = self.size if size < 0 else min(self.size, self.position + size)
        out = bytearray()
        while self.position < end:
            number, within = divmod(self.position, DVD_SECTOR)
            take = min(DVD_SECTOR - within, end - self.position)
            out += self.chd.sector(number)[within:within + take]
            self.position += take
        return bytes(out)


def media(path):
    """"cd" or "dvd" for a CHD file by its header's unit size; "" for anything else or unreadable."""
    try:
        with open(path, "rb") as stream:
            head = stream.read(_HEADER)
    except OSError:
        return ""
    if len(head) != _HEADER or head[:8] != MAGIC:
        return ""
    unit = int.from_bytes(head[60:64], "big")
    return "dvd" if unit == DVD_SECTOR else "cd" if unit == FRAME else ""


def open_chd(stream):
    """A CD or a DVD CHD, whichever `stream` holds; ValueError if neither."""
    head = stream.read(_HEADER)
    stream.seek(0)
    if len(head) == _HEADER and head[:8] == MAGIC and int.from_bytes(head[60:64], "big") == DVD_SECTOR:
        return ChdDvd(stream)
    return ChdCd(stream)


def _unhuff(data, size):
    """MAME's `huff` codec: a Huffman-coded tree of byte codes, then every byte of the hunk."""
    bits = _Bits(data)
    tree = _Huffman.coded(256, 16, bits)
    out = bytes(tree.decode() for _ in range(size))
    if bits.overflowed():
        raise ValueError("Damaged CHD hunk")
    return out


def _interleave(base, subcode, frames):
    out = bytearray()
    for frame in range(frames):
        out += base[frame * SECTOR:(frame + 1) * SECTOR]
        out += subcode[frame * SUBCODE:(frame + 1) * SUBCODE]
    return bytes(out)


def _inflate(data, size):
    decoder = zlib.decompressobj(-15)
    try:
        out = decoder.decompress(data, size)
    except zlib.error:
        raise ValueError("Damaged CHD hunk") from None
    if len(out) != size:
        raise ValueError("Damaged CHD hunk")
    return out


def _unzstd(data, size):
    if zstd is None:
        raise ValueError("Unsupported CHD codec 'cdzs': this Python has no Zstandard")
    decoder = zstd.ZstdDecompressor()
    try:
        out = decoder.decompress(data, size + 1)  # room to read the frame's end
    except zstd.ZstdError:
        raise ValueError("Damaged CHD hunk") from None
    if len(out) != size or not decoder.eof:
        raise ValueError("Damaged CHD hunk")
    return out


def _unlzma(data, size, dictionary):
    decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[
        {"id": lzma.FILTER_LZMA1, "dict_size": dictionary, "lc": 3, "lp": 0, "pb": 2}])
    try:
        out = decoder.decompress(data, size)
    except lzma.LZMAError:
        raise ValueError("Damaged CHD hunk") from None
    if len(out) != size:
        raise ValueError("Damaged CHD hunk")
    return out


class TrackStream:
    """One data track of a CD CHD as a file of 2352-byte sectors, for ROMarr's ISO9660 reader."""

    def __init__(self, chd, track):
        self.chd = chd
        first = track["start"]
        if track["pgtype"].upper().startswith("V"):
            first += track["pregap"]
        self.first = first
        self.size = (track["start"] + track["frames"] - first) * SECTOR
        self.position = 0

    def seek(self, offset, whence=0):
        self.position = offset if whence == 0 else self.position + offset if whence == 1 else self.size + offset
        return self.position

    def tell(self):
        return self.position

    def read(self, size=-1):
        end = self.size if size < 0 else min(self.size, self.position + size)
        out = bytearray()
        while self.position < end:
            frame, within = divmod(self.position, SECTOR)
            take = min(SECTOR - within, end - self.position)
            out += self.chd.frame(self.first + frame)[within:within + take]
            self.position += take
        return bytes(out)


class SectorStream:
    """A CD or GD-ROM CHD's data tracks as one file of 2048-byte sectors, by disc sector number.

    A GD-ROM's file system addresses sectors from the start of the disc
    (its high-density area starts at 45000) and a file may lie in a later
    track than the one holding the volume descriptor, so reads are not
    confined to one track. A sector in an audio track, or past the last
    track, is refused with ValueError.
    """

    def __init__(self, chd):
        self.chd = chd
        self.size = sum(track["frames"] for track in chd.tracks) * 2048
        self.position = 0

    def seek(self, offset, whence=0):
        self.position = offset if whence == 0 else self.position + offset if whence == 1 else self.size + offset
        return self.position

    def tell(self):
        return self.position

    def _sector(self, number):
        for track in self.chd.tracks:
            if track["lba"] <= number < track["lba"] + track["frames"]:
                offset = DATA_OFFSET.get(track["type"].upper())
                if offset is None:
                    raise ValueError("Not a data sector")
                return self.chd.frame(track["start"] + number - track["lba"])[offset:offset + 2048]
        raise ValueError("Sector outside the disc")

    def read(self, size=-1):
        end = self.size if size < 0 else min(self.size, self.position + size)
        out = bytearray()
        while self.position < end:
            number, within = divmod(self.position, 2048)
            take = min(2048 - within, end - self.position)
            out += self._sector(number)[within:within + take]
            self.position += take
        return bytes(out)
