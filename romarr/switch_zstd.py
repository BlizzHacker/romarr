"""Pure-Python zstd decoder and AES-128, the last-resort backends for Switch tools.

ROMarr's Switch converters normally use what the host already has: Python
3.14's `compression.zstd`, the `zstandard` package or the system libzstd, and
OpenSSL's libcrypto or the `cryptography` package. The Android app's embedded
Python 3.13 has no zstd at all, and a minimal Linux install may have neither.
These fallbacks keep every conversion working there; they are much slower,
so `switch_nsz` only picks them when nothing native passes its self-test.

Fresh code written from RFC 8878 (Zstandard) and FIPS-197 (AES). Only
decoding is implemented: `compress` emits stored (raw) blocks, which is a
valid zstd frame and is all the self-test and the tests need. Dictionaries
are refused, as no Switch format uses them. Content checksums are skipped;
every Switch converter checks each rebuilt NCA's SHA-256 instead.
"""

from __future__ import annotations

import io

__all__ = ["Aes128", "Ctr", "Reader", "ZstdError", "decompress", "frames", "store"]

FRAME_MAGIC = 0xFD2FB528
MAX_BLOCK = 128 * 1024


class ZstdError(ValueError):
    """The zstd data is corrupt, truncated or uses a feature not supported here."""


# ----------------------------------------------------------------- bit streams

class _ForwardBits:
    """Little-endian bits read forward from a byte position (FSE table headers)."""

    def __init__(self, data: bytes, pos: int):
        self.data = data
        self.bit = pos * 8

    def read(self, n: int) -> int:
        if not n:
            return 0
        i = self.bit >> 3
        if (self.bit + n + 7) >> 3 > len(self.data):
            raise ZstdError("zstd data is truncated")
        value = int.from_bytes(self.data[i:i + 5], "little") >> (self.bit & 7)
        self.bit += n
        return value & ((1 << n) - 1)

    def rewind(self, n: int) -> None:
        self.bit -= n

    def end(self) -> int:
        """The byte position after the last bit read."""
        return (self.bit + 7) >> 3


_PAD = 8  # zero bytes below a backward stream: reads may run up to 64 bits past its start


class _BackBits:
    """Bits read backward from the end of a stream, as FSE and Huffman streams are."""

    def __init__(self, data: bytes):
        if not data or not data[-1]:
            raise ZstdError("zstd bit stream has no end marker")
        self.buf = bytes(_PAD) + bytes(data) + bytes(8)
        self.off = _PAD * 8 + len(data) * 8 - (9 - data[-1].bit_length())

    def read(self, n: int) -> int:
        if not n:
            return 0
        self.off -= n
        off = self.off
        if off < 0:
            raise ZstdError("zstd bit stream overran")
        i = off >> 3
        return (int.from_bytes(self.buf[i:i + 8], "little") >> (off & 7)) & ((1 << n) - 1)

    @property
    def left(self) -> int:
        """Bits not yet read; negative once reads ran past the stream's start."""
        return self.off - _PAD * 8


# ------------------------------------------------------------------ FSE tables

class _Fse:
    __slots__ = ("base", "bits", "log", "symbols")

    def __init__(self, log: int, symbols: list[int], bits: list[int], base: list[int]):
        self.log, self.symbols, self.bits, self.base = log, symbols, bits, base


def _fse_table(counts: list[int], log: int) -> _Fse:
    size = 1 << log
    symbols = [0] * size
    state_next = [0] * len(counts)
    high = size
    for s, count in enumerate(counts):
        if count == -1:
            high -= 1
            symbols[high] = s
            state_next[s] = 1
    step = (size >> 1) + (size >> 3) + 3
    mask = size - 1
    pos = 0
    for s, count in enumerate(counts):
        if count <= 0:
            continue
        state_next[s] = count
        for _ in range(count):
            symbols[pos] = s
            pos = (pos + step) & mask
            while pos >= high:
                pos = (pos + step) & mask
    if pos:
        raise ZstdError("zstd FSE table is corrupt")
    bits = [0] * size
    base = [0] * size
    for i in range(size):
        nxt = state_next[symbols[i]]
        state_next[symbols[i]] += 1
        bits[i] = log - (nxt.bit_length() - 1)
        base[i] = (nxt << bits[i]) - size
    return _Fse(log, symbols, bits, base)


def _read_fse(data: bytes, pos: int, max_log: int, max_symbols: int) -> tuple[_Fse, int]:
    """An FSE table description at `pos`: the table and the position after it."""
    stream = _ForwardBits(data, pos)
    log = stream.read(4) + 5
    if log > max_log:
        raise ZstdError("zstd FSE accuracy is too high")
    remaining = 1 << log
    counts: list[int] = []
    while remaining > 0 and len(counts) < max_symbols:
        nbits = (remaining + 1).bit_length()
        value = stream.read(nbits)
        lower = (1 << (nbits - 1)) - 1
        threshold = (1 << nbits) - 1 - (remaining + 1)
        if (value & lower) < threshold:
            stream.rewind(1)
            value &= lower
        elif value > lower:
            value -= threshold
        count = value - 1
        remaining -= -count if count < 0 else count
        counts.append(count)
        if count == 0:
            repeat = stream.read(2)
            while True:
                counts.extend([0] * repeat)
                if repeat != 3:
                    break
                repeat = stream.read(2)
    if remaining != 0 or len(counts) > max_symbols:
        raise ZstdError("zstd FSE table is corrupt")
    return _fse_table(counts, log), stream.end()


def _rle_table(symbol: int) -> _Fse:
    return _Fse(0, [symbol], [0], [0])


# Predefined distributions (RFC 8878 3.1.1.3.2.2).
_LL_DEFAULT = _fse_table([4, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2,
                          2, 3, 2, 1, 1, 1, 1, 1, -1, -1, -1, -1], 6)
_ML_DEFAULT = _fse_table([1, 4, 3, 2, 2, 2, 2, 2, 2] + [1] * 37 + [-1] * 7, 6)
_OF_DEFAULT = _fse_table([1, 1, 1, 1, 1, 1, 2, 2, 2] + [1] * 15 + [-1] * 5, 5)

_LL_BASE = list(range(16)) + [16, 18, 20, 22, 24, 28, 32, 40, 48, 64, 128, 256, 512, 1024,
                              2048, 4096, 8192, 16384, 32768, 65536]
_LL_BITS = [0] * 16 + [1, 1, 1, 1, 2, 2, 3, 3, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
_ML_BASE = [c + 3 for c in range(32)] + [35, 37, 39, 41, 43, 47, 51, 59, 67, 83, 99, 131, 259,
                                         515, 1027, 2051, 4099, 8195, 16387, 32771, 65539]
_ML_BITS = [0] * 32 + [1, 1, 1, 1, 2, 2, 3, 3, 4, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]


# ------------------------------------------------------------------- Huffman

class _Huffman:
    __slots__ = ("bits", "max_bits", "symbols")

    def __init__(self, max_bits: int, symbols: bytes, bits: bytes):
        self.max_bits, self.symbols, self.bits = max_bits, symbols, bits


def _huffman_from_weights(weights: list[int]) -> _Huffman:
    if len(weights) > 255:
        raise ZstdError("zstd Huffman table is corrupt")
    total = sum(1 << (w - 1) for w in weights if w)
    if not total or any(w > 11 for w in weights):
        raise ZstdError("zstd Huffman table is corrupt")
    max_bits = total.bit_length()
    left = (1 << max_bits) - total
    if left & (left - 1):
        raise ZstdError("zstd Huffman table is corrupt")
    weights = weights + [left.bit_length()]
    lengths = [max_bits + 1 - w if w else 0 for w in weights]
    if max_bits > 11:
        raise ZstdError("zstd Huffman table is too deep")
    rank_count = [0] * (max_bits + 1)
    for n in lengths:
        rank_count[n] += 1
    size = 1 << max_bits
    rank_start = [0] * (max_bits + 2)
    bits = bytearray(size)
    for n in range(max_bits, 0, -1):
        rank_start[n - 1] = rank_start[n] + rank_count[n] * (1 << (max_bits - n))
        bits[rank_start[n]:rank_start[n - 1]] = bytes([n]) * (rank_start[n - 1] - rank_start[n])
    if rank_start[0] != size:
        raise ZstdError("zstd Huffman table is corrupt")
    symbols = bytearray(size)
    for symbol, n in enumerate(lengths):
        if n:
            span = 1 << (max_bits - n)
            code = rank_start[n]
            symbols[code:code + span] = bytes([symbol]) * span
            rank_start[n] += span
    return _Huffman(max_bits, bytes(symbols), bytes(bits))


def _read_huffman(data: bytes, pos: int) -> tuple[_Huffman, int]:
    if pos >= len(data):
        raise ZstdError("zstd data is truncated")
    header = data[pos]
    pos += 1
    if header >= 128:
        count = header - 127
        packed = data[pos:pos + (count + 1) // 2]
        if len(packed) < (count + 1) // 2:
            raise ZstdError("zstd data is truncated")
        weights = []
        for byte in packed:
            weights += [byte >> 4, byte & 15]
        return _huffman_from_weights(weights[:count]), pos + (count + 1) // 2
    end = pos + header
    if end > len(data):
        raise ZstdError("zstd data is truncated")
    table, start = _read_fse(data[:end], pos, 6, 256)
    stream = _BackBits(data[start:end])
    state1, state2 = stream.read(table.log), stream.read(table.log)
    weights: list[int] = []
    symbols, bits, base = table.symbols, table.bits, table.base
    while True:
        if len(weights) > 254:
            raise ZstdError("zstd Huffman table is corrupt")
        weights.append(symbols[state1])
        state1 = base[state1] + stream.read(bits[state1])
        if stream.left < 0:
            weights.append(symbols[state2])
            break
        weights.append(symbols[state2])
        state2 = base[state2] + stream.read(bits[state2])
        if stream.left < 0:
            weights.append(symbols[state1])
            break
    return _huffman_from_weights(weights), end


def _huffman_stream(table: _Huffman, data: bytes, count: int) -> bytes:
    """Decode `count` symbols from one backward Huffman stream."""
    if not data or not data[-1]:
        raise ZstdError("zstd Huffman stream has no end marker")
    max_bits = table.max_bits
    buf = bytes(_PAD) + data + bytes(4)
    off = _PAD * 8 + len(data) * 8 - (9 - data[-1].bit_length()) - max_bits
    mask = (1 << max_bits) - 1
    symbols, bits = table.symbols, table.bits
    out = bytearray(count)
    from_bytes = int.from_bytes
    for k in range(count):
        if off < 0:
            raise ZstdError("zstd Huffman stream overran")
        i = off >> 3
        state = (from_bytes(buf[i:i + 3], "little") >> (off & 7)) & mask
        out[k] = symbols[state]
        off -= bits[state]
    if off != _PAD * 8 - max_bits:
        raise ZstdError("zstd Huffman stream is corrupt")
    return bytes(out)


# --------------------------------------------------------------------- frames

class _Frame:
    """State that lasts across the blocks of one frame."""

    def __init__(self, window: int):
        self.window = window
        self.huffman: _Huffman | None = None
        self.tables: list[_Fse | None] = [None, None, None]  # LL, OF, ML
        self.reps = [1, 4, 8]


def _literals(frame: _Frame, block: bytes) -> tuple[bytes, int]:
    b0 = block[0]
    kind, size_format = b0 & 3, (b0 >> 2) & 3
    if kind in (0, 1):
        if size_format in (0, 2):
            regen, pos = b0 >> 3, 1
        elif size_format == 1:
            regen, pos = (b0 >> 4) + (block[1] << 4), 2
        else:
            regen, pos = (b0 >> 4) + (block[1] << 4) + (block[2] << 12), 3
        if regen > MAX_BLOCK:
            raise ZstdError("zstd literals are too long")
        if kind == 0:
            if pos + regen > len(block):
                raise ZstdError("zstd data is truncated")
            return block[pos:pos + regen], pos + regen
        if pos >= len(block):
            raise ZstdError("zstd data is truncated")
        return bytes([block[pos]]) * regen, pos + 1
    header, width = {0: (3, 10), 1: (3, 10), 2: (4, 14), 3: (5, 18)}[size_format]
    if header > len(block):
        raise ZstdError("zstd data is truncated")
    value = int.from_bytes(block[:header], "little")
    regen = (value >> 4) & ((1 << width) - 1)
    size = (value >> (4 + width)) & ((1 << width) - 1)
    end = header + size
    if end > len(block) or regen > MAX_BLOCK:
        raise ZstdError("zstd literals are corrupt")
    pos = header
    if kind == 2:
        frame.huffman, pos = _read_huffman(block[:end], pos)
    if frame.huffman is None:
        raise ZstdError("zstd literals reuse a Huffman table that was never sent")
    if size_format == 0:
        return _huffman_stream(frame.huffman, block[pos:end], regen), end
    if pos + 6 > end:
        raise ZstdError("zstd literals are corrupt")
    s1, s2, s3 = (int.from_bytes(block[pos + i:pos + i + 2], "little") for i in (0, 2, 4))
    pos += 6
    s4 = end - pos - s1 - s2 - s3
    if s4 < 1:
        raise ZstdError("zstd literals are corrupt")
    part = (regen + 3) // 4
    if 3 * part > regen:
        raise ZstdError("zstd literals are corrupt")
    out = []
    for size_i, count in ((s1, part), (s2, part), (s3, part), (s4, regen - 3 * part)):
        out.append(_huffman_stream(frame.huffman, block[pos:pos + size_i], count))
        pos += size_i
    return b"".join(out), end


def _sequence_table(frame: _Frame, which: int, mode: int, block: bytes, pos: int) -> int:
    default, max_log, max_symbols = ((_LL_DEFAULT, 9, 36), (_OF_DEFAULT, 8, 32),
                                     (_ML_DEFAULT, 9, 53))[which]
    if mode == 0:
        frame.tables[which] = default
    elif mode == 1:
        if pos >= len(block):
            raise ZstdError("zstd data is truncated")
        frame.tables[which] = _rle_table(block[pos])
        pos += 1
    elif mode == 2:
        frame.tables[which], pos = _read_fse(block, pos, max_log, max_symbols)
    elif frame.tables[which] is None:
        raise ZstdError("zstd sequences reuse a table that was never sent")
    return pos


def _block(frame: _Frame, block: bytes, out: bytearray) -> None:
    literals, pos = _literals(frame, block)
    if pos >= len(block):
        raise ZstdError("zstd data is truncated")
    count = block[pos]
    if count == 0:
        out += literals
        return
    if count < 128:
        pos += 1
    elif count < 255:
        if pos + 1 >= len(block):
            raise ZstdError("zstd data is truncated")
        count = ((count - 128) << 8) + block[pos + 1]
        pos += 2
    else:
        if pos + 2 >= len(block):
            raise ZstdError("zstd data is truncated")
        count = block[pos + 1] + (block[pos + 2] << 8) + 0x7F00
        pos += 3
    if pos >= len(block):
        raise ZstdError("zstd data is truncated")
    modes = block[pos]
    if modes & 3:
        raise ZstdError("zstd sequence header is corrupt")
    pos += 1
    pos = _sequence_table(frame, 0, modes >> 6, block, pos)
    pos = _sequence_table(frame, 1, (modes >> 4) & 3, block, pos)
    pos = _sequence_table(frame, 2, (modes >> 2) & 3, block, pos)
    ll_t, of_t, ml_t = frame.tables
    stream = _BackBits(block[pos:])
    read = stream.read
    ll = read(ll_t.log)
    of = read(of_t.log)
    ml = read(ml_t.log)
    reps = frame.reps
    lit = 0
    window = frame.window
    for n in range(count):
        of_code = of_t.symbols[of]
        ll_code = ll_t.symbols[ll]
        ml_code = ml_t.symbols[ml]
        if ll_code > 35 or ml_code > 52 or of_code > 31:
            raise ZstdError("zstd sequence is corrupt")
        value = (1 << of_code) + read(of_code)
        match = _ML_BASE[ml_code] + read(_ML_BITS[ml_code])
        length = _LL_BASE[ll_code] + read(_LL_BITS[ll_code])
        if n != count - 1:
            ll = ll_t.base[ll] + read(ll_t.bits[ll])
            ml = ml_t.base[ml] + read(ml_t.bits[ml])
            of = of_t.base[of] + read(of_t.bits[of])
        if value > 3:
            offset = value - 3
            reps[2], reps[1], reps[0] = reps[1], reps[0], offset
        else:
            index = value - 1 + (length == 0)
            if index == 0:
                offset = reps[0]
            else:
                offset = reps[index] if index < 3 else reps[0] - 1
                if index > 1:
                    reps[2] = reps[1]
                reps[1], reps[0] = reps[0], offset
        if lit + length > len(literals):
            raise ZstdError("zstd sequence uses more literals than the block has")
        out += literals[lit:lit + length]
        lit += length
        start = len(out) - offset
        if offset < 1 or start < 0 or offset > window:
            raise ZstdError("zstd match reaches outside the window")
        if offset >= match:
            out += out[start:start + match]
        else:
            chunk = bytes(out[start:])
            out += (chunk * (match // offset + 1))[:match]
    if stream.left != 0:
        raise ZstdError("zstd sequence stream is corrupt")
    out += literals[lit:]


def _read_exact(raw, n: int) -> bytes:
    data = raw.read(n)
    while data is not None and len(data) < n:
        more = raw.read(n - len(data))
        if not more:
            break
        data += more
    if data is None or len(data) < n:
        raise ZstdError("zstd data is truncated")
    return data


def frames(raw, *, window_log_max: int = 31):
    """Yield decompressed chunks from every frame in the binary stream `raw`."""
    while True:
        magic_bytes = raw.read(4)
        if not magic_bytes:
            return
        if len(magic_bytes) < 4:
            raise ZstdError("zstd data is truncated")
        magic = int.from_bytes(magic_bytes, "little")
        if magic & 0xFFFFFFF0 == 0x184D2A50:
            skip = int.from_bytes(_read_exact(raw, 4), "little")
            while skip:
                got = len(raw.read(min(skip, 1 << 20)) or b"")
                if not got:
                    raise ZstdError("zstd data is truncated")
                skip -= got
            continue
        if magic != FRAME_MAGIC:
            raise ZstdError("not zstd data")
        yield from _frame(raw, window_log_max)


def _frame(raw, window_log_max: int):
    fhd = _read_exact(raw, 1)[0]
    if fhd & 0x08:
        raise ZstdError("zstd frame header is corrupt")
    single = bool(fhd & 0x20)
    fcs_size = (0, 2, 4, 8)[fhd >> 6] or (1 if single else 0)
    did_size = (0, 1, 2, 4)[fhd & 3]
    checksum = bool(fhd & 4)
    window = 0
    if not single:
        wd = _read_exact(raw, 1)[0]
        log = 10 + (wd >> 3)
        if log > window_log_max:
            raise ZstdError("zstd window is larger than allowed")
        window = (1 << log) + ((1 << log) >> 3) * (wd & 7)
    if did_size and int.from_bytes(_read_exact(raw, did_size), "little"):
        raise ZstdError("zstd dictionaries are not supported")
    content = None
    if fcs_size:
        content = int.from_bytes(_read_exact(raw, fcs_size), "little")
        if fcs_size == 2:
            content += 256
    if single:
        window = content or 0
    frame = _Frame(max(window, 1))
    history = bytearray()
    produced = 0
    while True:
        header = int.from_bytes(_read_exact(raw, 3), "little")
        last, kind, size = header & 1, (header >> 1) & 3, header >> 3
        if kind == 3:
            raise ZstdError("zstd block type is reserved")
        if size > MAX_BLOCK:
            raise ZstdError("zstd block is too large")
        mark = len(history)
        if kind == 0:
            history += _read_exact(raw, size)
        elif kind == 1:
            history += _read_exact(raw, 1) * size
        else:
            _block(frame, _read_exact(raw, size), history)
        if len(history) - mark > MAX_BLOCK:
            raise ZstdError("zstd block decoded to more than a block")
        produced += len(history) - mark
        if content is not None and produced > content:
            raise ZstdError("zstd frame is larger than it says")
        if len(history) > mark:
            yield bytes(history[mark:])
        keep = min(frame.window, len(history))
        if len(history) > 2 * keep + MAX_BLOCK:
            del history[:len(history) - keep]
        if last:
            break
    if content is not None and produced != content:
        raise ZstdError("zstd frame is shorter than it says")
    if checksum:
        _read_exact(raw, 4)


def decompress(data: bytes, limit: int | None = None) -> bytes:
    """Every frame in `data`, decompressed; refuses output past `limit` bytes."""
    out = bytearray()
    for chunk in frames(io.BytesIO(data)):
        out += chunk
        if limit is not None and len(out) > limit:
            raise ZstdError("zstd data is larger than expected")
    return bytes(out)


def store(data: bytes) -> bytes:
    """`data` as one zstd frame of stored blocks (no compression)."""
    parts = [FRAME_MAGIC.to_bytes(4, "little"), b"\xe0", len(data).to_bytes(8, "little")]
    view = memoryview(data)
    pos = 0
    while True:
        chunk = view[pos:pos + MAX_BLOCK]
        pos += len(chunk)
        last = pos >= len(data)
        parts.append(((len(chunk) << 3) | int(last)).to_bytes(3, "little"))
        parts.append(bytes(chunk))
        if last:
            return b"".join(parts)


class Reader(io.RawIOBase):
    """A binary stream of the decompressed frames in `raw`; read(n) never returns more than n."""

    def __init__(self, raw, *, window_log_max: int = 31):
        super().__init__()
        self._chunks = frames(raw, window_log_max=window_log_max)
        self._buffer = b""
        self._pos = 0

    def readable(self):
        return True

    def read(self, n=-1):
        if n is None or n < 0:
            n = 1 << 20
        while self._pos >= len(self._buffer):
            try:
                self._buffer, self._pos = next(self._chunks), 0
            except StopIteration:
                return b""
        part = self._buffer[self._pos:self._pos + n]
        self._pos += len(part)
        return part


# ------------------------------------------------------------------------ AES

def _xtime(a: int) -> int:
    a <<= 1
    return a ^ 0x11B if a & 0x100 else a


def _aes_tables():
    sbox = [0] * 256
    p = q = 1
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ (q << 1 | q >> 7) ^ (q << 2 | q >> 6) ^ (q << 3 | q >> 5) ^ (q << 4 | q >> 4)
        sbox[p] = (x ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    inv = [0] * 256
    for i, s in enumerate(sbox):
        inv[s] = i

    def mul(a, b):
        r = 0
        while b:
            if b & 1:
                r ^= a
            a = _xtime(a)
            b >>= 1
        return r

    te = [(mul(s, 2) << 24) | (s << 16) | (s << 8) | mul(s, 3) for s in sbox]
    td = [(mul(s, 14) << 24) | (mul(s, 9) << 16) | (mul(s, 13) << 8) | mul(s, 11) for s in inv]
    rot = lambda t, n: [((v >> n) | (v << (32 - n))) & 0xFFFFFFFF for v in t]
    return sbox, inv, [te, rot(te, 8), rot(te, 16), rot(te, 24)], [td, rot(td, 8), rot(td, 16), rot(td, 24)]


_SBOX, _INV_SBOX, _TE, _TD = _aes_tables()


class Aes128:
    """AES-128 single-block encrypt and decrypt (FIPS-197), table driven."""

    def __init__(self, key: bytes):
        if len(key) != 16:
            raise ValueError("AES-128 needs a 16-byte key")
        words = [int.from_bytes(key[i:i + 4], "big") for i in range(0, 16, 4)]
        rcon = 1
        for i in range(4, 44):
            t = words[i - 1]
            if i % 4 == 0:
                t = ((t << 8) | (t >> 24)) & 0xFFFFFFFF
                t = (_SBOX[t >> 24] << 24) | (_SBOX[(t >> 16) & 255] << 16) | \
                    (_SBOX[(t >> 8) & 255] << 8) | _SBOX[t & 255]
                t ^= rcon << 24
                rcon = _xtime(rcon)
            words.append(words[i - 4] ^ t)
        self._enc = words
        dec = words[40:44]
        for r in range(9, 0, -1):
            for w in words[4 * r:4 * r + 4]:
                dec.append(_TD[0][_SBOX[w >> 24]] ^ _TD[1][_SBOX[(w >> 16) & 255]]
                           ^ _TD[2][_SBOX[(w >> 8) & 255]] ^ _TD[3][_SBOX[w & 255]])
        dec += words[0:4]
        self._dec = dec

    @staticmethod
    def _rounds(block: bytes, keys: list[int], t: list[list[int]], box: list[int], inverse: bool) -> bytes:
        t0, t1, t2, t3 = t
        s0, s1, s2, s3 = (int.from_bytes(block[i:i + 4], "big") ^ keys[i // 4] for i in (0, 4, 8, 12))
        k = 4
        for _ in range(9):
            if inverse:
                s0, s1, s2, s3 = (
                    t0[s0 >> 24] ^ t1[(s3 >> 16) & 255] ^ t2[(s2 >> 8) & 255] ^ t3[s1 & 255] ^ keys[k],
                    t0[s1 >> 24] ^ t1[(s0 >> 16) & 255] ^ t2[(s3 >> 8) & 255] ^ t3[s2 & 255] ^ keys[k + 1],
                    t0[s2 >> 24] ^ t1[(s1 >> 16) & 255] ^ t2[(s0 >> 8) & 255] ^ t3[s3 & 255] ^ keys[k + 2],
                    t0[s3 >> 24] ^ t1[(s2 >> 16) & 255] ^ t2[(s1 >> 8) & 255] ^ t3[s0 & 255] ^ keys[k + 3])
            else:
                s0, s1, s2, s3 = (
                    t0[s0 >> 24] ^ t1[(s1 >> 16) & 255] ^ t2[(s2 >> 8) & 255] ^ t3[s3 & 255] ^ keys[k],
                    t0[s1 >> 24] ^ t1[(s2 >> 16) & 255] ^ t2[(s3 >> 8) & 255] ^ t3[s0 & 255] ^ keys[k + 1],
                    t0[s2 >> 24] ^ t1[(s3 >> 16) & 255] ^ t2[(s0 >> 8) & 255] ^ t3[s1 & 255] ^ keys[k + 2],
                    t0[s3 >> 24] ^ t1[(s0 >> 16) & 255] ^ t2[(s1 >> 8) & 255] ^ t3[s2 & 255] ^ keys[k + 3])
            k += 4
        s = (s0, s1, s2, s3)
        out = bytearray(16)
        for i in range(4):
            if inverse:
                a, b, c, d = s[i], s[(i + 3) % 4], s[(i + 2) % 4], s[(i + 1) % 4]
            else:
                a, b, c, d = s[i], s[(i + 1) % 4], s[(i + 2) % 4], s[(i + 3) % 4]
            word = ((box[a >> 24] << 24) | (box[(b >> 16) & 255] << 16)
                    | (box[(c >> 8) & 255] << 8) | box[d & 255]) ^ keys[40 + i]
            out[4 * i:4 * i + 4] = word.to_bytes(4, "big")
        return bytes(out)

    def encrypt_block(self, block: bytes) -> bytes:
        return self._rounds(block, self._enc, _TE, _SBOX, False)

    def decrypt_block(self, block: bytes) -> bytes:
        return self._rounds(block, self._dec, _TD, _INV_SBOX, True)

    def ecb(self, data: bytes, *, encrypt: bool) -> bytes:
        if len(data) % 16:
            raise ValueError("AES-ECB needs whole 16-byte blocks")
        step = self.encrypt_block if encrypt else self.decrypt_block
        return b"".join(step(data[i:i + 16]) for i in range(0, len(data), 16))


class Ctr:
    """AES-128-CTR with a 128-bit big-endian counter; update() XORs the keystream in."""

    def __init__(self, key: bytes, iv: bytes):
        self._aes = Aes128(key)
        self._counter = int.from_bytes(iv, "big")
        self._left = b""

    def update(self, data: bytes) -> bytes:
        need = len(data) - len(self._left)
        stream = [self._left]
        blocks = (need + 15) // 16 if need > 0 else 0
        encrypt = self._aes.encrypt_block
        counter = self._counter
        for _ in range(blocks):
            stream.append(encrypt(counter.to_bytes(16, "big")))
            counter = (counter + 1) & ((1 << 128) - 1)
        self._counter = counter
        keystream = b"".join(stream)
        self._left = keystream[len(data):]
        if not data:
            return b""
        value = int.from_bytes(data, "big") ^ int.from_bytes(keystream[:len(data)], "big")
        return value.to_bytes(len(data), "big")
