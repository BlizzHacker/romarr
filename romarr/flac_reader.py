"""Decode the bare FLAC frames a CHD's `cdfl` codec stores.

chdman compresses a CD hunk's sector bytes as 16-bit stereo audio with FLAC,
and keeps only the frames: no `fLaC` marker and no STREAMINFO. This decodes
those frames back to the bytes they came from. It covers what libFLAC writes
(constant, verbatim, fixed and LPC subframes; Rice-coded residuals; the four
stereo channel assignments) and checks each frame's CRC-8 and CRC-16.
"""

from __future__ import annotations

_BLOCK = {1: 192, 2: 576, 3: 1152, 4: 2304, 5: 4608, 8: 256, 9: 512, 10: 1024,
          11: 2048, 12: 4096, 13: 8192, 14: 16384, 15: 32768}
_DEPTH = {1: 8, 2: 12, 4: 16, 5: 20, 6: 24, 7: 32}
_MAX_BLOCK = 65536


def _crc8(data):
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def _crc16_table():
    table = []
    for byte in range(256):
        crc = byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x8005) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
        table.append(crc)
    return table


_CRC16 = _crc16_table()


def _crc16(data):
    crc = 0
    for byte in data:
        crc = ((crc << 8) & 0xFFFF) ^ _CRC16[(crc >> 8) ^ byte]
    return crc


class _Reader:
    def __init__(self, data):
        self.data = data
        self.bits = format(int.from_bytes(data, "big"), f"0{len(data) * 8}b") if data else ""
        self.position = 0

    def read(self, count):
        if not count:
            return 0
        end = self.position + count
        if end > len(self.bits):
            raise ValueError("Truncated FLAC frame")
        value = int(self.bits[self.position:end], 2)
        self.position = end
        return value

    def signed(self, count):
        value = self.read(count)
        return value - (1 << count) if count and value >> (count - 1) else value

    def unary(self):
        end = self.bits.find("1", self.position)
        if end < 0:
            raise ValueError("Truncated FLAC frame")
        count = end - self.position
        self.position = end + 1
        return count

    def align(self):
        self.position += -self.position % 8

    def utf8(self):
        first = self.read(8)
        if first < 0x80:
            return first
        length = 0
        while first & (0x80 >> length):
            length += 1
        if length < 2 or length > 7:
            raise ValueError("Invalid FLAC frame number")
        value = first & (0x7F >> length)
        for _ in range(length - 1):
            byte = self.read(8)
            if byte >> 6 != 2:
                raise ValueError("Invalid FLAC frame number")
            value = (value << 6) | (byte & 0x3F)
        return value


def _residual(reader, block, order):
    method = reader.read(2)
    if method > 1:
        raise ValueError("Invalid FLAC residual")
    width, escape = (4, 15) if method == 0 else (5, 31)
    partitions = 1 << reader.read(4)
    if block % partitions or block // partitions < order:
        raise ValueError("Invalid FLAC partition")
    out = []
    for partition in range(partitions):
        count = block // partitions - (order if partition == 0 else 0)
        parameter = reader.read(width)
        if parameter == escape:
            size = reader.read(5)
            out.extend(reader.signed(size) for _ in range(count))
            continue
        for _ in range(count):
            value = (reader.unary() << parameter) | reader.read(parameter)
            out.append((value >> 1) ^ -(value & 1))
    return out


_FIXED = {0: (), 1: (1,), 2: (2, -1), 3: (3, -3, 1), 4: (4, -6, 4, -1)}


def _subframe(reader, block, depth):
    if reader.read(1):
        raise ValueError("Invalid FLAC subframe")
    kind = reader.read(6)
    wasted = 0
    if reader.read(1):
        wasted = reader.unary() + 1
        depth -= wasted
    if kind == 0:
        samples = [reader.signed(depth)] * block
    elif kind == 1:
        samples = [reader.signed(depth) for _ in range(block)]
    elif 8 <= kind <= 12 or kind >= 32:
        if kind >= 32:
            order = kind - 31
            warm = [reader.signed(depth) for _ in range(order)]
            precision = reader.read(4) + 1
            if precision == 16:
                raise ValueError("Invalid FLAC LPC precision")
            shift = reader.signed(5)
            if shift < 0:
                raise ValueError("Invalid FLAC LPC shift")
            coefficients = [reader.signed(precision) for _ in range(order)]
        else:
            order = kind - 8
            warm = [reader.signed(depth) for _ in range(order)]
            coefficients, shift = list(_FIXED[order]), 0
        if order > block:
            raise ValueError("Invalid FLAC predictor order")
        samples = warm + _residual(reader, block, order)
        coefficients = coefficients[::-1]
        for i in range(order, block):
            total = 0
            window = samples[i - order:i]
            for c, s in zip(coefficients, window):
                total += c * s
            samples[i] += total >> shift
    else:
        raise ValueError("Invalid FLAC subframe type")
    if wasted:
        samples = [s << wasted for s in samples]
    return samples


def decode_frames(data, samples, channels, *, big_endian):
    """Decode FLAC frames from the start of `data` until `samples` per channel are out.

    Returns (16-bit interleaved PCM bytes, bytes of `data` the frames used).
    """
    reader = _Reader(bytes(data))
    out = bytearray()
    done = 0
    order = "big" if big_endian else "little"
    while done < samples:
        start = reader.position
        if start % 8 or reader.read(15) != 0x7FFC:
            raise ValueError("Invalid FLAC frame sync")
        reader.read(1)
        block_code, rate_code = reader.read(4), reader.read(4)
        assignment, depth_code = reader.read(4), reader.read(3)
        if reader.read(1):
            raise ValueError("Invalid FLAC frame header")
        reader.utf8()
        if block_code == 6:
            block = reader.read(8) + 1
        elif block_code == 7:
            block = reader.read(16) + 1
        elif block_code in _BLOCK:
            block = _BLOCK[block_code]
        else:
            raise ValueError("Invalid FLAC block size")
        if rate_code == 12:
            reader.read(8)
        elif rate_code in (13, 14):
            reader.read(16)
        elif rate_code == 15:
            raise ValueError("Invalid FLAC sample rate")
        depth = _DEPTH.get(depth_code, 16) if depth_code else 16
        if depth != 16:
            raise ValueError("Only 16-bit FLAC is supported")
        header_end = reader.position // 8
        if reader.read(8) != _crc8(reader.data[start // 8:header_end]):
            raise ValueError("FLAC frame header CRC mismatch")
        if block > _MAX_BLOCK:
            raise ValueError("Invalid FLAC block size")
        if assignment < 8:
            if assignment + 1 != channels:
                raise ValueError("Unexpected FLAC channel count")
            decoded = [_subframe(reader, block, depth) for _ in range(channels)]
        elif assignment <= 10 and channels == 2:
            first = _subframe(reader, block, depth + (assignment == 9))
            second = _subframe(reader, block, depth + (assignment != 9))
            if assignment == 8:      # left, side
                decoded = [first, [a - b for a, b in zip(first, second)]]
            elif assignment == 9:    # side, right
                decoded = [[a + b for a, b in zip(first, second)], second]
            else:                    # mid, side
                left, right = [], []
                for mid, side in zip(first, second):
                    mid = (mid << 1) | (side & 1)
                    left.append((mid + side) >> 1)
                    right.append((mid - side) >> 1)
                decoded = [left, right]
        else:
            raise ValueError("Invalid FLAC channel assignment")
        reader.align()
        end = reader.position // 8
        if reader.read(16) != _crc16(reader.data[start // 8:end]):
            raise ValueError("FLAC frame CRC mismatch")
        take = min(block, samples - done)
        for i in range(take):
            for channel in decoded:
                out += (channel[i] & 0xFFFF).to_bytes(2, order)
        done += take
    return bytes(out), reader.position // 8
