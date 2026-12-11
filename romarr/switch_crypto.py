"""Switch key handling for the package tools: the user's keys, AES-ECB/XTS, NCA headers.

Only the conversions that change what an NCA header says need keys: making
a card image (XCI) from an NSP takes the title key out of each NCA and marks
it as game card content, and the installer fix for XCI to NSP marks the
NCAs as downloaded content. Both use keys from the keys file the user points
ROMarr at (`switch_keys_path`). ROMarr never ships, downloads or copies keys,
and no key value is ever logged, stored or returned.

Fresh code: AES comes from OpenSSL's libcrypto, the cryptography package or
ROMarr's own pure-Python AES through `switch_nsz`'s backend search; XTS is built on AES-ECB here so that
the Switch's big-endian sector tweak is explicit.
"""
from __future__ import annotations

import ctypes
import os
import struct
from dataclasses import dataclass
from pathlib import Path

from . import switch_nsz, switch_zstd
from .switch_nsz import NszError

NCA_HEADER_LEN = 0xC00
SECTOR = 0x200
_KEY_LINE = switch_nsz._KEY_LINE

# FIPS-197 appendix C.1.
_ECB_KEY = bytes(range(16))
_ECB_PLAIN = bytes.fromhex("00112233445566778899aabbccddeeff")
_ECB_CIPHER = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")


class KeyError_(NszError):
    """A keys file that is missing, unreadable or lacks a key a step needs."""


# ------------------------------------------------------------------- keys --

def keys_file(path: str | os.PathLike | None) -> Path:
    """The keys file a setting names (a file, or a folder holding prod.keys)."""
    text = str(path or "").strip()
    if not text:
        raise KeyError_("this needs your keys file; set its path under Settings, Switch")
    keys = Path(text).expanduser()
    if keys.is_dir():
        keys = next((keys / n for n in ("prod.keys", "keys.txt") if (keys / n).is_file()), keys)
    if not keys.is_file():
        raise KeyError_("no keys file at the path set under Settings, Switch")
    return keys


class Keys:
    """The user's keys, held in memory for one job. Its repr never shows a value."""

    def __init__(self, values: dict[str, bytes]):
        self._values = values

    def __repr__(self) -> str:
        return f"<Keys: {len(self._values)} entries>"

    def has(self, name: str) -> bool:
        return name.lower() in self._values

    def get(self, name: str, size: int = 16) -> bytes:
        value = self._values.get(name.lower())
        if value is None:
            raise KeyError_(f"your keys file has no {name}, which this step needs")
        if len(value) != size:
            raise KeyError_(f"{name} in your keys file is not {size} bytes long")
        return value


def load_keys(path: str | os.PathLike | None) -> Keys:
    """Read `name = hex` lines from the user's keys file."""
    keys = keys_file(path)
    try:
        if keys.stat().st_size > 1_000_000:
            raise KeyError_("the keys file is too large to be a keys file")
        values = {}
        with open(keys, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                match = _KEY_LINE.match(line)
                if match and len(match.group(2)) % 2 == 0:
                    values[match.group(1).lower()] = bytes.fromhex(match.group(2))
    except OSError as exc:
        raise KeyError_(f"cannot read the keys file: {exc.strerror or type(exc).__name__}") from None
    if not values:
        raise KeyError_("the keys file has no 'name = hex' lines")
    return Keys(values)


# -------------------------------------------------------------------- AES --

class _Ecb:
    name = ""

    def encrypt(self, key: bytes, data: bytes) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError

    def decrypt(self, key: bytes, data: bytes) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError


class _LibcryptoEcb(_Ecb):
    name = "libcrypto"

    def __init__(self, path: str):
        lib = ctypes.CDLL(path)
        lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
        lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
        lib.EVP_aes_128_ecb.restype = ctypes.c_void_p
        lib.EVP_CipherInit_ex.restype = ctypes.c_int
        lib.EVP_CipherInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
        lib.EVP_CIPHER_CTX_set_padding.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.EVP_CipherUpdate.restype = ctypes.c_int
        lib.EVP_CipherUpdate.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
        self.lib = lib

    def _run(self, key: bytes, data: bytes, enc: int) -> bytes:
        if len(data) % 16:
            raise NszError("AES-ECB needs whole 16-byte blocks")
        lib = self.lib
        ctx = lib.EVP_CIPHER_CTX_new()
        if not ctx:
            raise NszError("OpenSSL could not start AES-ECB")
        try:
            if lib.EVP_CipherInit_ex(ctx, lib.EVP_aes_128_ecb(), None, key, None, enc) != 1:
                raise NszError("OpenSSL could not start AES-ECB")
            lib.EVP_CIPHER_CTX_set_padding(ctx, 0)
            out = ctypes.create_string_buffer(len(data) + 16)
            written = ctypes.c_int(0)
            if lib.EVP_CipherUpdate(ctx, out, ctypes.byref(written), data, len(data)) != 1:
                raise NszError("OpenSSL AES-ECB failed")
            return out.raw[:written.value]
        finally:
            lib.EVP_CIPHER_CTX_free(ctx)

    def encrypt(self, key, data):
        return self._run(key, data, 1)

    def decrypt(self, key, data):
        return self._run(key, data, 0)


class _CryptographyEcb(_Ecb):
    name = "cryptography"

    def __init__(self):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        self._parts = (Cipher, algorithms, modes)

    def encrypt(self, key, data):
        cipher, algorithms, modes = self._parts
        ctx = cipher(algorithms.AES(key), modes.ECB()).encryptor()
        return ctx.update(data) + ctx.finalize()

    def decrypt(self, key, data):
        cipher, algorithms, modes = self._parts
        ctx = cipher(algorithms.AES(key), modes.ECB()).decryptor()
        return ctx.update(data) + ctx.finalize()


class _PureEcb(_Ecb):
    """FIPS-197 AES in plain Python, for hosts with neither libcrypto nor cryptography."""

    name = "built-in Python AES (slow)"

    def encrypt(self, key, data):
        return switch_zstd.Aes128(key).ecb(data, encrypt=True)

    def decrypt(self, key, data):
        return switch_zstd.Aes128(key).ecb(data, encrypt=False)


def _check_ecb(backend: _Ecb) -> None:
    if backend.encrypt(_ECB_KEY, _ECB_PLAIN) != _ECB_CIPHER:
        raise NszError("known-answer test failed")
    if backend.decrypt(_ECB_KEY, _ECB_CIPHER) != _ECB_PLAIN:
        raise NszError("known-answer test failed")


def ecb_backend() -> _Ecb:
    """The first AES-ECB backend that passes FIPS-197's test; raises when none does."""
    with switch_nsz._backend_lock:
        if "ecb" not in switch_nsz._backends:
            factories = [(f"libcrypto ({p})", lambda p=p: _LibcryptoEcb(p), _check_ecb)
                         for p in switch_nsz._candidates("crypto", "libcrypto",
                                                         ("libcrypto.so.3", "libcrypto.so.1.1"))]
            factories.append(("cryptography", _CryptographyEcb, _check_ecb))
            factories.append(("built-in Python AES", _PureEcb, _check_ecb))
            switch_nsz._backends["ecb"], _ = switch_nsz._first_working(factories)
        backend = switch_nsz._backends["ecb"]
    if backend is None:
        raise NszError("no AES backend here (install the cryptography package or OpenSSL's libcrypto)")
    return backend  # type: ignore[return-value]


def _double(tweak: bytes) -> bytes:
    """Multiply an XTS tweak by x in GF(2^128), little-endian, as IEEE 1619 does."""
    value = int.from_bytes(tweak, "little") << 1
    if value >> 128:
        value = (value & ((1 << 128) - 1)) ^ 0x87
    return value.to_bytes(16, "little")


def _xor(a: bytes, b: bytes) -> bytes:
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(len(a), "big")


def xts(key: bytes, data: bytes, first_sector: int, *, encrypt: bool,
        sector_size: int = SECTOR, ecb: _Ecb | None = None) -> bytes:
    """AES-128-XTS over whole sectors, with the Switch's big-endian sector tweak.

    `key` is the 32-byte pair (data key, tweak key).
    """
    if len(key) != 32:
        raise NszError("an XTS key is 32 bytes")
    if len(data) % sector_size or sector_size % 16:
        raise NszError("XTS data must be whole sectors")
    ecb = ecb or ecb_backend()
    data_key, tweak_key = key[:16], key[16:]
    out = bytearray()
    for index in range(len(data) // sector_size):
        sector = data[index * sector_size:(index + 1) * sector_size]
        tweak = ecb.encrypt(tweak_key, (first_sector + index).to_bytes(16, "big"))
        masks = []
        for _ in range(sector_size // 16):
            masks.append(tweak)
            tweak = _double(tweak)
        mask = b"".join(masks)
        mixed = _xor(sector, mask)
        mixed = ecb.encrypt(data_key, mixed) if encrypt else ecb.decrypt(data_key, mixed)
        out += _xor(mixed, mask)
    return bytes(out)


# ------------------------------------------------------------- NCA header --

DIST_DOWNLOAD, DIST_GAMECARD = 0, 1


@dataclass
class NcaHeader:
    """The decrypted 0xC00-byte header of an NCA3, and the fields ROMarr changes."""
    raw: bytearray

    @property
    def distribution(self) -> int:
        return self.raw[0x204]

    @distribution.setter
    def distribution(self, value: int) -> None:
        self.raw[0x204] = value

    @property
    def key_generation(self) -> int:
        """The master key revision this NCA's keys use (0-based)."""
        generation = max(self.raw[0x206], self.raw[0x220])
        return generation - 1 if generation else 0

    @property
    def key_area_index(self) -> int:
        return self.raw[0x207]

    @property
    def title_id(self) -> str:
        return f"{struct.unpack_from('<Q', self.raw, 0x210)[0]:016x}"

    @property
    def rights_id(self) -> bytes:
        return bytes(self.raw[0x230:0x240])

    @property
    def has_rights_id(self) -> bool:
        return any(self.rights_id)


def read_header(keys: Keys, encrypted: bytes) -> NcaHeader:
    """Decrypt and check an NCA's header with the user's header_key."""
    if len(encrypted) < NCA_HEADER_LEN:
        raise NszError("an NCA is too short to hold a header")
    plain = xts(keys.get("header_key", 32), encrypted[:NCA_HEADER_LEN], 0, encrypt=False)
    magic = plain[0x200:0x204]
    if magic == b"NCA2":
        raise NszError("this NCA uses the old NCA2 layout, which ROMarr does not rewrite")
    if magic != b"NCA3":
        raise NszError("an NCA header did not decrypt; the keys file may not match this console's keys")
    return NcaHeader(bytearray(plain))


def write_header(keys: Keys, header: NcaHeader) -> bytes:
    return xts(keys.get("header_key", 32), bytes(header.raw), 0, encrypt=True)


# ---------------------------------------------------------------- tickets --

_SIGNATURES = {0x10000: 0x200, 0x10001: 0x100, 0x10002: 0x3C,
               0x10003: 0x200, 0x10004: 0x100, 0x10005: 0x3C}


def ticket_title_key(ticket: bytes) -> tuple[bytes, bytes]:
    """(rights ID, encrypted title key) from a common ticket."""
    if len(ticket) < 4:
        raise NszError("a ticket is truncated")
    kind = struct.unpack_from("<I", ticket, 0)[0]
    size = _SIGNATURES.get(kind)
    if size is None:
        raise NszError("a ticket has an unknown signature type")
    body = 4 + size
    body += -body % 0x40
    if len(ticket) < body + 0x170:
        raise NszError("a ticket is truncated")
    if ticket[body + 0x141] != 0:
        raise NszError("a ticket is personalised to one console, so its title key cannot be used")
    return bytes(ticket[body + 0x160:body + 0x170]), bytes(ticket[body + 0x40:body + 0x50])


def title_key(keys: Keys, encrypted: bytes, generation: int) -> bytes:
    """Decrypt a ticket's title key with the matching titlekek."""
    return ecb_backend().decrypt(keys.get(f"titlekek_{generation:02x}"), encrypted)


def make_card_header(keys: Keys, header: NcaHeader, tickets: dict[bytes, bytes]) -> NcaHeader:
    """Rewrite a header so the NCA reads as game card content with no title key.

    A title-key NCA gets its key put back into the key area (slot 2, the AES-CTR
    key), encrypted with the application key-area key, and its rights ID cleared.
    """
    if header.has_rights_id:
        rights = header.rights_id
        encrypted = tickets.get(rights)
        if encrypted is None:
            raise NszError(f"no ticket in the package for rights ID {rights.hex()}")
        generation = header.key_generation
        key = title_key(keys, encrypted, generation)
        area_key = keys.get(f"key_area_key_application_{generation:02x}")
        header.raw[0x300 + 0x20:0x300 + 0x30] = ecb_backend().encrypt(area_key, key)
        header.raw[0x207] = 0
        header.raw[0x230:0x240] = b"\0" * 16
    header.distribution = DIST_GAMECARD
    return header
