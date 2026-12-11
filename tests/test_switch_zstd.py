"""Pure-Python zstd decoder and AES (romarr/switch_zstd.py), the Android/minimal-Linux fallbacks.

Compressed inputs come from a native zstd (libzstd, `zstandard` or
`compression.zstd`) when one is installed, so the decoder is checked against
the reference encoder at several levels. The NSZ and package converters are
then run end to end with only the pure-Python backends, as on Android.
"""

from __future__ import annotations

import io
import os
import random

import pytest

from romarr import switch_crypto, switch_nsz, switch_pack, switch_zstd
from romarr.switch_nsz import NszError
from romarr.switch_zstd import ZstdError


def _native():
    backend = switch_nsz.zstd_backend()
    return None if isinstance(backend, switch_nsz._PureZstd) else backend


NATIVE = _native()
needs_native = pytest.mark.skipif(NATIVE is None, reason="no native zstd encoder here")


def _samples() -> list[bytes]:
    rnd = random.Random(7)
    words = [bytes(rnd.choice(b"abcdefghij ") for _ in range(rnd.randint(1, 9))) for _ in range(300)]
    return [
        b"",
        b"x",
        b"ROMarr " * 30000,                                        # long repeats, short offsets
        bytes(range(256)) * 900,                                   # offset-256 matches
        b" ".join(rnd.choice(words) for _ in range(60000)),        # Huffman literals, FSE tables
        bytes(rnd.choice([0, 0, 0, 1, 2, 255]) for _ in range(150000)),
        rnd.randbytes(200000),                                     # incompressible: raw blocks
        rnd.randbytes(70000) * 3,                                  # matches far back in the window
    ]


@needs_native
@pytest.mark.parametrize("level", [-5, 1, 3, 9, 19])
def test_decoder_matches_the_reference_encoder(level):
    for sample in _samples():
        packed = NATIVE.compress(sample, level)
        assert switch_zstd.decompress(packed) == sample
        reader = switch_zstd.Reader(io.BytesIO(packed + packed))
        got = b"".join(iter(lambda r=reader: r.read(4099), b""))
        assert got == sample + sample


def test_stored_frames_round_trip():
    for sample in (b"", b"a", os.urandom(300000)):
        assert switch_zstd.decompress(switch_zstd.store(sample)) == sample


def test_skippable_frames_are_skipped():
    skip = (0x184D2A5E).to_bytes(4, "little") + (5).to_bytes(4, "little") + b"hello"
    assert switch_zstd.decompress(skip + switch_zstd.store(b"data") + skip) == b"data"


def test_reader_never_returns_more_than_asked():
    reader = switch_zstd.Reader(io.BytesIO(switch_zstd.store(b"z" * 10000)))
    sizes = []
    while chunk := reader.read(333):
        sizes.append(len(chunk))
    assert max(sizes) <= 333 and sum(sizes) == 10000


@pytest.mark.parametrize("bad", [
    b"",                                                   # handled: nothing to decode
    b"\x00\x01\x02\x03",                                   # not zstd
    switch_zstd.store(b"abc")[:-1],                        # truncated
    switch_zstd.FRAME_MAGIC.to_bytes(4, "little") + b"\x08",   # reserved bit set
])
def test_bad_input_raises_a_clear_error(bad):
    if not bad:
        assert switch_zstd.decompress(bad) == b""
        return
    with pytest.raises(ZstdError):
        switch_zstd.decompress(bad)


@needs_native
def test_corrupt_compressed_blocks_are_refused():
    sample = _samples()[4]
    packed = bytearray(NATIVE.compress(sample, 19))
    failures = 0
    rnd = random.Random(3)
    for _ in range(40):
        broken = bytearray(packed)
        spot = rnd.randrange(20, len(broken))
        broken[spot] ^= 1 << rnd.randrange(8)
        try:
            result = switch_zstd.decompress(bytes(broken))
        except ZstdError:
            failures += 1
        else:
            assert isinstance(result, bytes)  # a flip in a literal may still decode; never a crash
    assert failures


def test_output_limit_is_enforced():
    with pytest.raises(ZstdError):
        switch_zstd.decompress(switch_zstd.store(b"a" * 100), limit=50)


def test_dictionaries_are_refused():
    frame = switch_zstd.FRAME_MAGIC.to_bytes(4, "little") + bytes([0x21, 7, 3]) + b"\x01\x00\x00"
    with pytest.raises(ZstdError, match="dictionar"):
        switch_zstd.decompress(frame)


def test_aes_matches_fips_197():
    aes = switch_zstd.Aes128(bytes.fromhex("000102030405060708090a0b0c0d0e0f"))
    plain = bytes.fromhex("00112233445566778899aabbccddeeff")
    cipher = aes.encrypt_block(plain)
    assert cipher.hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"
    assert aes.decrypt_block(cipher) == plain


def test_aes_ctr_matches_nist_sp_800_38a():
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    counter = bytes.fromhex("f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff")
    plain = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51")
    expected = bytes.fromhex("874d6191b620e3261bef6864990db6ce9806f66b7970fdff8617187bb9fffdff")
    ctr = switch_zstd.Ctr(key, counter)
    assert ctr.update(plain[:5]) + ctr.update(plain[5:21]) + ctr.update(plain[21:]) == expected


def test_aes_ctr_counter_wraps_at_128_bits():
    key = bytes(16)
    a = switch_zstd.Ctr(key, b"\xff" * 16).update(bytes(32))
    b = switch_zstd.Aes128(key)
    assert a == b.encrypt_block(b"\xff" * 16) + b.encrypt_block(bytes(16))


def test_pure_backends_pass_the_self_tests():
    switch_nsz._check_zstd(switch_nsz._PureZstd())
    switch_nsz._check_aes(switch_nsz._PureAes())
    switch_crypto._check_ecb(switch_crypto._PureEcb())


def test_pure_backends_are_tried_last():
    with switch_nsz._backend_lock:
        saved = dict(switch_nsz._backends)
        switch_nsz._backends.clear()
    try:
        assert switch_nsz.engine_status()["available"]
    finally:
        with switch_nsz._backend_lock:
            switch_nsz._backends.clear()
            switch_nsz._backends.update(saved)


@pytest.fixture
def pure_only():
    """Run with only the pure-Python backends, as the Android app's Python does."""
    with switch_nsz._backend_lock:
        saved = dict(switch_nsz._backends)
        switch_nsz._backends.update({"zstd": switch_nsz._PureZstd(), "aes": switch_nsz._PureAes(),
                                     "ecb": switch_crypto._PureEcb()})
    yield
    with switch_nsz._backend_lock:
        switch_nsz._backends.clear()
        switch_nsz._backends.update(saved)


@needs_native
@pytest.mark.parametrize("block_exponent", [0, 14])
def test_nsz_to_nsp_runs_on_pure_python(tmp_path, block_exponent, pure_only):
    from tests.test_switch_nsz import make_nca, make_ncz, nca_name, pfs0
    # Compress with the native encoder (as nsz would), then decode with pure Python only.
    nca, sections = make_nca(5)
    with switch_nsz._backend_lock:
        switch_nsz._backends["zstd"] = NATIVE
    ncz = make_ncz(nca, sections, block_exponent=block_exponent)
    with switch_nsz._backend_lock:
        switch_nsz._backends["zstd"] = switch_nsz._PureZstd()
    name = nca_name(nca)
    source = tmp_path / "game.nsz"
    source.write_bytes(pfs0([(name + ".ncz", ncz)]))
    outcome = switch_nsz.decompress(source)
    assert outcome.status == "converted", outcome.error
    assert (tmp_path / "game.nsp").read_bytes() == pfs0([(name + ".nca", nca)])


def test_keyed_card_conversion_runs_on_pure_python(tmp_path):
    from tests import test_switch_pack as pack
    keys = pack.write_keys(tmp_path)
    title = 0x0100000000001000
    nca = pack.keyed_nca(1, title=title, rights=True, distribution=0)
    tik_name, tik = pack.ticket(title)
    package = pack.pfs0([(pack.nca_name(nca) + ".nca", nca), (tik_name, tik)])
    cards = []
    for folder, pure in (("native", False), ("pure", True)):
        (tmp_path / folder).mkdir()
        nsp = tmp_path / folder / "Game.nsp"
        nsp.write_bytes(package)
        with switch_nsz._backend_lock:
            saved = dict(switch_nsz._backends)
            if pure:
                switch_nsz._backends.update({"ecb": switch_crypto._PureEcb(),
                                             "aes": switch_nsz._PureAes()})
        try:
            outcome = switch_pack.convert(nsp, "xci", keys_path=str(keys))
        finally:
            with switch_nsz._backend_lock:
                switch_nsz._backends.clear()
                switch_nsz._backends.update(saved)
        assert outcome.status == "converted", outcome.error
        cards.append((tmp_path / folder / "Game.xci").read_bytes())
    assert cards[0] == cards[1]


def test_pure_zstd_errors_become_nsz_errors():
    with pytest.raises(NszError):
        switch_nsz._PureZstd().decompress(b"\x00\x01\x02\x03", 10)
