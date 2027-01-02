"""Read a GameCube disc's bytes from a Dolphin RVZ file, without dolphin-tool.

RVZ (https://github.com/dolphin-emu/dolphin/blob/master/docs/WiaAndRvz.md)
stores a disc as groups of `chunk_size` bytes, each compressed (Zstandard,
LZMA, LZMA2, bzip2) or stored, and "packed": a disc's padding, which a
GameCube game's mastering filled from a lagged Fibonacci generator, is kept as
the generator's 68-byte seed. `RvzDisc` decodes only the groups a read needs,
so a hash that reads a few megabytes of a 1.4 GB disc reads only those.

GameCube discs only: a Wii disc's partitions are encrypted and hashed, which
this reader does not rebuild, and it refuses them, as it does WIA files.
RVZ keeps no checksum of a group's data; its headers' SHA-1s are checked.
"""
import bz2
import hashlib
import lzma
import struct

try:
    from compression import zstd
except ImportError:  # Python before 3.14
    zstd = None

MAGIC = b"RVZ\x01"
#: The newest RVZ version this reader follows; a file names the oldest reader it needs.
VERSION = 0x01000000
_HEAD = 0x48
_DISC = 0xDC
#: Compression methods by number; PURGE (1) is WIA's alone.
NONE, BZIP2, LZMA, LZMA2, ZSTD = 0, 2, 3, 4, 5
#: A block of junk starts its generator afresh at each multiple of this.
BLOCK = 0x8000
#: Chunks past this are refused rather than held in memory (Dolphin writes up to 2 MiB).
MAX_CHUNK = 32 << 20
#: Limits on what a header may ask for, checked before anything is read or
#: decompressed. A GameCube disc is 1,459,978,240 bytes; 108 real RVZs (January
#: 2027) had one raw entry, at most 11,139 groups, packed groups no larger than
#: their data and stored groups no larger than what they hold.
MAX_DISC = 2 << 30
MAX_RAWS = 64
MAX_GROUPS = -(-MAX_DISC // BLOCK) + MAX_RAWS


def _dictionary(size: int) -> int:
    """An LZMA dictionary no larger than anything one decompression yields (a group or a table).

    Each group and table is compressed on its own, so no match reaches back
    further than what it decodes to; a header asking for 4 GiB gets no more.
    """
    return max(4096, min(size, _slack(MAX_CHUNK)))


def _slack(size: int) -> int:
    """How far compressed or packed data may exceed `size` bytes and still be believed."""
    return size + (size >> 3) + 1024

_K, _J = 521, 32


def junk(seed: bytes, offset: int, size: int) -> bytes:
    """`size` bytes of GameCube padding from its 17-word seed, starting `offset` bytes into a block.

    Dolphin's lagged Fibonacci generator (f = xor, j = 32, k = 521): the seed
    fills the first 17 words and a recurrence the rest, the buffer is
    advanced four times, then each word gives four bytes, its second from a
    shift of 18 rather than 16. After every 521 words it advances again.
    """
    if len(seed) != 68:
        raise ValueError("RVZ junk seed is not 68 bytes")
    words = list(struct.unpack(">17I", seed)) + [0] * (_K - 17)
    for i in range(17, _K):
        words[i] = ((words[i - 17] << 23) ^ (words[i - 16] >> 9) ^ words[i - 1]) & 0xFFFFFFFF

    def advance():
        for i in range(_J):
            words[i] ^= words[i + _K - _J]
        for i in range(_J, _K):
            words[i] ^= words[i - _J]

    for _ in range(4):
        advance()
    out = bytearray()
    while len(out) < offset + size:
        # Each word's bytes are bits 31-24, 25-18, 15-8 and 7-0.
        out += struct.pack(f">{_K}I", *((w & 0xFF00FFFF) | ((w >> 2) & 0x00FF0000) for w in words))
        advance()
    return bytes(out[offset:offset + size])


class RvzDisc:
    """A GameCube disc in an RVZ file: `size` bytes, read with `read(offset, length)`."""

    def __init__(self, stream):
        self.stream = stream
        self.length = stream.seek(0, 2)
        head = self._read(0, _HEAD)
        if head[:4] != MAGIC:
            raise ValueError("Not an RVZ file")
        if hashlib.sha1(head[:0x34], usedforsecurity=False).digest() != head[0x34:_HEAD]:  # NOSONAR - RVZ stores its headers' SHA-1s
            raise ValueError("RVZ file header is damaged")
        compatible, disc_size = struct.unpack(">II", head[8:16])
        if compatible > VERSION:
            raise ValueError("RVZ version is newer than this reader")
        if disc_size < _DISC or disc_size > 4096:
            raise ValueError("RVZ disc header has an unexpected size")
        disc = self._read(_HEAD, disc_size)
        if hashlib.sha1(disc, usedforsecurity=False).digest() != head[16:36]:  # NOSONAR - RVZ stores its headers' SHA-1s
            raise ValueError("RVZ disc header is damaged")
        self.size = struct.unpack(">Q", head[36:44])[0]
        if self.size > MAX_DISC:
            raise ValueError("RVZ disc is larger than a GameCube disc")
        disc_type, self.compression, _level, self.chunk = struct.unpack(">IIiI", disc[:16])
        if disc_type != 1:
            raise ValueError("Not a GameCube RVZ")
        self.dhead = disc[16:0x90]
        parts, = struct.unpack(">I", disc[0x90:0x94])
        raws, raw_at, raw_size, groups, group_at, group_size = struct.unpack(">IQIIQI", disc[0xB4:0xD4])
        if parts:
            raise ValueError("A GameCube RVZ has no partitions")
        if self.compression not in (NONE, BZIP2, LZMA, LZMA2, ZSTD):
            raise ValueError(f"Unsupported RVZ compression {self.compression}")
        chunk = self.chunk
        if not (BLOCK <= chunk <= MAX_CHUNK and (chunk & (chunk - 1) == 0 or chunk % (2 << 20) == 0)):
            raise ValueError("RVZ chunk size is invalid")
        self._filters = self._lzma_filters(disc[0xD4], disc[0xD5:0xDC])
        if raws > MAX_RAWS or groups > MAX_GROUPS:
            raise ValueError("RVZ names more data entries than a GameCube disc has")
        if raw_size > _slack(raws * 24) or group_size > _slack(groups * 12):
            raise ValueError("RVZ table is larger than its entries")
        table = self._decompress(self._read(raw_at, raw_size), raws * 24)
        self.raw = []
        for n in range(raws):
            start, length, first, count = struct.unpack_from(">QQII", table, n * 24)
            # The first entry starts at 0x80, after the disc header kept in
            # the disc struct; its groups still hold the whole block.
            skipped = start % BLOCK
            self.raw.append((start - skipped, length + skipped, first, count))
        table = self._decompress(self._read(group_at, group_size), groups * 12)
        self.groups = [struct.unpack_from(">III", table, n * 12) for n in range(groups)]
        for _start, length, first, count in self.raw:
            if first + count > groups or count < -(-length // chunk):
                raise ValueError("RVZ data entry names missing groups")
        self._cached = (None, b"")

    def _read(self, offset, length):
        if offset < 0 or length < 0 or offset + length > self.length:
            raise ValueError("RVZ file is truncated")
        self.stream.seek(offset)
        data = self.stream.read(length)
        if len(data) != length:
            raise ValueError("RVZ file is truncated")
        return data

    def _lzma_filters(self, used, data):
        if self.compression == LZMA:
            if used < 5 or data[0] >= 9 * 5 * 5:
                raise ValueError("RVZ LZMA properties are invalid")
            d = data[0]
            return [{"id": lzma.FILTER_LZMA1, "lc": d % 9, "lp": d // 9 % 5, "pb": d // 45,
                     "dict_size": _dictionary(int.from_bytes(data[1:5], "little"))}]
        if self.compression == LZMA2:
            if used < 1 or data[0] > 40:
                raise ValueError("RVZ LZMA2 properties are invalid")
            prop = data[0]
            size = 0xFFFFFFFF if prop == 40 else (2 | (prop & 1)) << (prop // 2 + 11)
            return [{"id": lzma.FILTER_LZMA2, "dict_size": _dictionary(size)}]
        return None

    def _decompress(self, data, size):
        """`data` decompressed with the file's method, which must give exactly `size` bytes."""
        method = self.compression
        try:
            if method == NONE:
                out = data
            elif method == ZSTD:
                if zstd is None:
                    raise ValueError("Zstandard RVZ needs Python 3.14 or newer")
                out = zstd.ZstdDecompressor().decompress(data, size + 1)
            elif method == BZIP2:
                out = bz2.BZ2Decompressor().decompress(data, size + 1)
            else:
                out = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=self._filters).decompress(data, size + 1)
        except (OSError, EOFError, lzma.LZMAError, ValueError) as error:
            raise ValueError(f"RVZ data does not decompress: {error}") from None
        except Exception as error:  # ZstdError
            if zstd is not None and isinstance(error, zstd.ZstdError):
                raise ValueError(f"RVZ data does not decompress: {error}") from None
            raise
        if len(out) != size:
            raise ValueError("RVZ data decompresses to the wrong size")
        return out

    def _group(self, number, disc_offset, length):
        """Group `number`'s `length` bytes, which start `disc_offset` bytes into the disc."""
        key = (number, disc_offset, length)
        if self._cached[0] == key:
            return self._cached[1]
        at4, stored, packed = self.groups[number]
        compressed, stored = stored >> 31, stored & 0x7FFFFFFF
        if packed > _slack(length) or stored > _slack(max(packed, length)):
            raise ValueError("RVZ group is larger than the data it holds")
        if not stored:
            data = bytes(length)
        else:
            data = self._read(at4 * 4, stored)
            if packed:
                data = self._decompress(data, packed) if compressed else data[:packed]
                if len(data) != packed:
                    raise ValueError("RVZ packed group is truncated")
                data = _unpack(data, disc_offset, length)
            elif compressed:
                data = self._decompress(data, length)
            elif len(data) < length:
                raise ValueError("RVZ stored group is short")
            else:
                data = data[:length]
        self._cached = (key, data)
        return data

    def read(self, offset, length):
        """`length` bytes of the disc from `offset`."""
        if offset < 0 or length < 0 or offset + length > self.size:
            raise ValueError("Read outside the RVZ disc")
        out = bytearray()
        while length:
            if offset < 0x80:
                piece = self.dhead[offset:min(0x80, offset + length)]
            else:
                piece = self._from_raw(offset, length)
            if not piece:
                raise ValueError("RVZ data entries do not cover this part of the disc")
            out += piece
            offset += len(piece)
            length -= len(piece)
        return bytes(out)

    def _from_raw(self, offset, length):
        for start, size, first, _count in self.raw:
            if start <= offset < start + size:
                index = (offset - start) // self.chunk
                group_start = start + index * self.chunk
                group_length = min(self.chunk, start + size - group_start)
                data = self._group(first + index, group_start, group_length)
                at = offset - group_start
                return data[at:at + length]
        raise ValueError("RVZ file does not cover this part of the disc")


def _unpack(data, disc_offset, length):
    """Undo RVZ packing: runs of stored bytes, and runs of junk kept as their seed."""
    out = bytearray()
    at = 0
    while at < len(data):
        if at + 4 > len(data):
            raise ValueError("RVZ packed group is damaged")
        size, = struct.unpack_from(">I", data, at)
        at += 4
        if (size & 0x7FFFFFFF) > length - len(out):
            raise ValueError("RVZ packed group is too long")
        if size & 0x80000000:
            size &= 0x7FFFFFFF
            seed = data[at:at + 68]
            at += 68
            if len(seed) != 68:
                raise ValueError("RVZ junk seed is not 68 bytes")
            if size:  # an empty run makes nothing, so its generator is never started
                out += junk(seed, (disc_offset + len(out)) % BLOCK, size)
        else:
            if at + size > len(data):
                raise ValueError("RVZ packed group is damaged")
            out += data[at:at + size]
            at += size
    if len(out) != length:
        raise ValueError("RVZ packed group is too short")
    return bytes(out)


class RvzStream:
    """A file-like view of an `RvzDisc`, for readers that seek and read."""

    def __init__(self, disc):
        self.disc = disc
        self.position = 0

    def seek(self, offset, whence=0):
        self.position = {0: offset, 1: self.position + offset, 2: self.disc.size + offset}[whence]
        return self.position

    def tell(self):
        return self.position

    def read(self, length=-1):
        left = max(0, self.disc.size - self.position)
        length = left if length < 0 else min(length, left)
        data = self.disc.read(self.position, length)
        self.position += len(data)
        return data
