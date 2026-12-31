"""Read sectors from a CD CHD without chdman.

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
whose CRC does not match the map's. Formats follow MAME's `chd.cpp`,
`huffman.cpp` and `cdrom.cpp`, and libchdr's `chd.c`.
"""

from __future__ import annotations

import binascii
import lzma
import struct
import zlib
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
_MAX_METADATA = 256
_MAX_HUNK = 1 << 20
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
    """An MSB-first bit reader; reading past the end yields zero bits, as MAME's does."""

    def __init__(self, data):
        self.total = len(data) * 8
        self.text = format(int.from_bytes(data, "big"), f"0{self.total}b") if data else ""
        self.position = 0

    def read(self, count):
        start = self.position
        self.position += count
        if not count:
            return 0
        chunk = self.text[start:start + count]
        return int(chunk.ljust(count, "0"), 2) if chunk else 0

    def peek(self, count):
        chunk = self.text[self.position:self.position + count]
        return int(chunk.ljust(count, "0"), 2) if chunk else 0

    def overflowed(self):
        return self.position > self.total


class _Huffman:
    """MAME's canonical Huffman decoder, with its RLE-coded tree."""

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


class ChdCd:
    """A read-only CD CHD: its tracks and the 2352-byte sector of any frame."""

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
        if not 0 < self.hunk_bytes <= _MAX_HUNK or self.hunk_bytes % FRAME or self.unit_bytes != FRAME:
            raise ValueError("Not a CD CHD")
        self.hunks = -(-self.logical // self.hunk_bytes)
        self.frames_per_hunk = self.hunk_bytes // FRAME
        if not self.hunks or self.hunks > (1 << 24):
            raise ValueError("Invalid CHD size")
        self.tracks = self._tracks()
        self.map = self._map()
        self._cache = OrderedDict()

    def _read(self, offset, size):
        self.stream.seek(offset)
        data = self.stream.read(size)
        if len(data) != size:
            raise ValueError("Truncated CHD")
        return data

    def _tracks(self):
        """CD track metadata, in order, as dicts with number, type, frames, and start frame."""
        rows, offset, seen = [], self.meta_at, set()
        self.gdrom = False
        while offset:
            if offset in seen or len(seen) >= _MAX_METADATA:
                raise ValueError("Invalid CHD metadata")
            seen.add(offset)
            entry = self._read(offset, 16)
            size = int.from_bytes(entry[5:8], "big")
            if entry[:4] in _TRACK_TAGS or entry[:4] == _GD_TAG:
                self.gdrom = self.gdrom or entry[:4] == _GD_TAG
                text = self._read(offset + 16, min(size, 1024)).split(b"\0", 1)[0].decode("ascii", "replace")
                fields = _track_fields(text)
                try:
                    rows.append({"number": int(fields["TRACK"]), "type": fields["TYPE"],
                                 "frames": int(fields["FRAMES"]), "pregap": int(fields.get("PREGAP", 0)),
                                 "pgtype": fields.get("PGTYPE", "")})
                except (KeyError, ValueError):
                    raise ValueError("Invalid CHD track metadata") from None
            offset = int.from_bytes(entry[8:16], "big")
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

    def _map(self):
        """Each hunk as (kind, length, offset, crc)."""
        if not any(self.codecs[0]):
            raw = self._read(self.map_at, self.hunks * 4)
            return [(_NONE, self.hunk_bytes, int.from_bytes(raw[i:i + 4], "big") * self.hunk_bytes, None)
                    for i in range(0, len(raw), 4)]
        head = self._read(self.map_at, 16)
        size = int.from_bytes(head[0:4], "big")
        first = int.from_bytes(head[4:10], "big")
        crc = int.from_bytes(head[10:12], "big")
        length_bits, self_bits, parent_bits = head[12], head[13], head[14]
        if size > 64 << 20:
            raise ValueError("Invalid CHD map")
        bits = _Bits(self._read(self.map_at + 16, size))
        tree = _Huffman(16, 8, bits)
        kinds, last, repeat = [], 0, 0
        for _ in range(self.hunks):
            if repeat:
                kinds.append(last)
                repeat -= 1
                continue
            value = tree.decode()
            if value == _RLE_SMALL:
                repeat = 2 + tree.decode()
            elif value == _RLE_LARGE:
                repeat = 2 + 16 + (tree.decode() << 4)
                repeat += tree.decode()
            else:
                last = value
            kinds.append(last)
        rows, raw, at, last_self, last_parent = [], bytearray(), first, 0, 0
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
            raw += bytes((kind,)) + length.to_bytes(3, "big") + offset.to_bytes(6, "big") + crc16.to_bytes(2, "big")
            rows.append((kind, length, offset, crc16))
        if _crc16(raw) != crc:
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
