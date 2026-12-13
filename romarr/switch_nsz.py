"""Built-in Switch NSZ tools: NSZ to NSP, NCZ to NCA, and verification.

The conversions that Switch Army Knife and nicoboss's `nsz` offer, done by
ROMarr itself so a library can hold NSP files for the players and installers
that cannot read NSZ (DBI and Tinfoil install NSZ directly; many others do not).

How an NSZ works, and why decompressing needs no keys
------------------------------------------------------
An NSZ is an NSP (a PFS0 archive) whose large NCAs were replaced by NCZ files.
An NCZ keeps the first 0x4000 bytes of the NCA as they were, then an
``NCZSECTN`` table that lists every encrypted section with its own AES-CTR key
and counter, then the NCA body after that CTR layer was removed, compressed
with zstd either as one stream ("solid") or as independent blocks
(``NCZBLOCK``). Rebuilding the NCA is therefore: decompress, re-apply AES-CTR
with the key and counter the file itself carries, and write the result. The
SHA-256 of a rebuilt NCA starts with the NCA's own ID (its file name), which is
how every rebuilt NCA is verified before the NSP is kept.

So turning an NSZ back into an NSP never reads prod.keys. The keys file the
operator points ROMarr at (`switch_keys_path`) is used only by the external
`nsz` tool, for the conversions that do need it (NSP to NSZ, XCI to XCZ and
XCZ to XCI); see `run_nsz_tool`. ROMarr never ships, downloads or fetches keys,
never copies them, and never reports their values: `keys_status` reports only
whether the file is there and readable and how many entries it holds.

The file layout follows nsz 5.0.0 (MIT License, Copyright (c) 2019 Nico
Bosshard and Blake Warner), credited in NOTICE. No nsz code is copied: this
module reads and writes the same formats with its own code.

Backends
--------
ROMarr is stdlib plus `requests`, so the two heavy primitives are found at run
time rather than added as dependencies:

  * zstd: `compression.zstd` (Python 3.14+, which the Docker image runs), else
    the `zstandard` package if installed, else the system libzstd via ctypes,
    else ROMarr's own pure-Python decoder (`switch_zstd`, a few MB/s).
  * AES-128-CTR: the OpenSSL libcrypto that Python's own `ssl`/`hashlib`
    modules already load, else the `cryptography` package if installed, else
    ROMarr's own pure-Python AES (about 1 MB/s).

Each backend is checked against a known answer before it is used, and the
pure-Python ones come last, so they only run where nothing native does (the
Android app's Python has no zstd). `engine_status()` names the backends in use.

What is written follows the same rules as `decompress_local`: nothing is
overwritten, nothing half-written sits under a final name (output is staged in
a hidden ``.romarr-partial-`` file and renamed only after every NCA verified),
and the original is never removed.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import glob
import hashlib
import io
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import switch_zstd

log = logging.getLogger(__name__)

#: Bytes at the start of an NCA that an NCZ stores unchanged.
NCA_HEADER_SIZE = 0x4000
#: Read size while rebuilding an NCA.
CHUNK = 0x100000
#: Prefix of the staging file; hidden so a library scan never lists it.
STAGING_PREFIX = ".romarr-partial-"
#: Largest zstd window an NCZ may need (nsz's long-distance mode stays below).
WINDOW_LOG_MAX = 31
#: Inputs each action takes, and what decompressing produces.
DECOMPRESS_SUFFIX = {".nsz": ".nsp", ".ncz": ".nca"}
TOOL_SUFFIX = {"compress": {".nsp": ".nsz", ".xci": ".xcz"},
               "decompress": {".xcz": ".xci"}}

_NCA_ID = re.compile(r"^[0-9a-f]{32}$")
_KEY_LINE = re.compile(r"^\s*([A-Za-z0-9_]+)\s*=\s*([0-9A-Fa-f]+)\s*$")


class NszError(Exception):
    """A conversion that cannot be done, with a reason fit to show the user."""


# ---------------------------------------------------------------- backends --

class _ZstdBackend:
    """One way of running zstd: `name`, `decompress(data, size)`, `compress`, `reader`."""

    name = ""

    def decompress(self, data: bytes, size: int) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError

    def compress(self, data: bytes, level: int = 3) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError

    def reader(self, raw):  # pragma: no cover - interface
        """A file-like object whose read(n) returns at most n decompressed bytes."""
        raise NotImplementedError


class _StdlibZstd(_ZstdBackend):
    name = "compression.zstd"

    def __init__(self):
        from compression import zstd  # Python 3.14+
        self._zstd = zstd

    def decompress(self, data, size):
        return self._zstd.decompress(data)

    def compress(self, data, level=3):
        return self._zstd.compress(data, level=level)

    def reader(self, raw):
        option = self._zstd.DecompressionParameter.window_log_max
        return self._zstd.ZstdFile(raw, "rb", options={option: WINDOW_LOG_MAX})


class _ZstandardModule(_ZstdBackend):
    name = "zstandard"

    def __init__(self):
        import zstandard  # optional third-party package
        self._z = zstandard

    def decompress(self, data, size):
        return self._z.ZstdDecompressor(max_window_size=1 << WINDOW_LOG_MAX).decompress(
            data, max_output_size=size)

    def compress(self, data, level=3):
        return self._z.ZstdCompressor(level=level).compress(data)

    def reader(self, raw):
        return self._z.ZstdDecompressor(max_window_size=1 << WINDOW_LOG_MAX).stream_reader(
            raw, read_across_frames=True)


class _PureZstd(_ZstdBackend):
    """RFC 8878 decoder in plain Python: slow, but runs anywhere (Android's Python has no zstd)."""

    name = "built-in Python zstd (slow)"

    def decompress(self, data, size):
        try:
            return switch_zstd.decompress(data, size)
        except switch_zstd.ZstdError as exc:
            raise NszError(str(exc)) from None

    def compress(self, data, level=3):
        return switch_zstd.store(data)

    def reader(self, raw):
        return _PureZstdReader(raw)


class _PureZstdReader(io.RawIOBase):
    def __init__(self, raw):
        super().__init__()
        self._inner = switch_zstd.Reader(raw, window_log_max=WINDOW_LOG_MAX)

    def readable(self):
        return True

    def read(self, n=-1):
        try:
            return self._inner.read(n)
        except switch_zstd.ZstdError as exc:
            raise NszError(str(exc)) from None


class _InBuffer(ctypes.Structure):
    _fields_ = [("src", ctypes.c_void_p), ("size", ctypes.c_size_t), ("pos", ctypes.c_size_t)]


class _OutBuffer(ctypes.Structure):
    _fields_ = [("dst", ctypes.c_void_p), ("size", ctypes.c_size_t), ("pos", ctypes.c_size_t)]


class _LibZstd(_ZstdBackend):
    name = "libzstd"
    _D_WINDOW_LOG_MAX = 100  # ZSTD_d_windowLogMax

    def __init__(self, path: str):
        lib = ctypes.CDLL(path)
        size_t = ctypes.c_size_t
        lib.ZSTD_isError.restype = ctypes.c_uint
        lib.ZSTD_isError.argtypes = [size_t]
        lib.ZSTD_decompress.restype = size_t
        lib.ZSTD_decompress.argtypes = [ctypes.c_void_p, size_t, ctypes.c_void_p, size_t]
        lib.ZSTD_compress.restype = size_t
        lib.ZSTD_compress.argtypes = [ctypes.c_void_p, size_t, ctypes.c_void_p, size_t, ctypes.c_int]
        lib.ZSTD_compressBound.restype = size_t
        lib.ZSTD_compressBound.argtypes = [size_t]
        lib.ZSTD_createDCtx.restype = ctypes.c_void_p
        lib.ZSTD_freeDCtx.argtypes = [ctypes.c_void_p]
        lib.ZSTD_DCtx_setParameter.restype = size_t
        lib.ZSTD_DCtx_setParameter.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.ZSTD_decompressStream.restype = size_t
        lib.ZSTD_decompressStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(_OutBuffer),
                                              ctypes.POINTER(_InBuffer)]
        self.lib = lib
        self.path = path

    def _check(self, code: int) -> int:
        if self.lib.ZSTD_isError(code):
            raise NszError("zstd data is corrupt")
        return code

    def decompress(self, data, size):
        out = ctypes.create_string_buffer(max(size, 1))
        written = self._check(self.lib.ZSTD_decompress(out, size, data, len(data)))
        return out.raw[:written]

    def compress(self, data, level=3):
        bound = self.lib.ZSTD_compressBound(len(data))
        out = ctypes.create_string_buffer(bound)
        written = self._check(self.lib.ZSTD_compress(out, bound, data, len(data), level))
        return out.raw[:written]

    def reader(self, raw):
        return _LibZstdReader(self, raw)


class _LibZstdReader(io.RawIOBase):
    """Bounded streaming decompression over libzstd's ZSTD_decompressStream."""

    def __init__(self, backend: _LibZstd, raw):
        super().__init__()
        self._lib = backend.lib
        self._backend = backend
        self._raw = raw
        self._ctx = self._lib.ZSTD_createDCtx()
        if not self._ctx:
            raise MemoryError("ZSTD_createDCtx failed")
        backend._check(self._lib.ZSTD_DCtx_setParameter(
            self._ctx, _LibZstd._D_WINDOW_LOG_MAX, WINDOW_LOG_MAX))
        self._input = b""
        self._cbuf = None
        self._pos = 0
        self._eof = False

    def readable(self):
        return True

    def read(self, n=-1):
        if n is None or n < 0:
            n = CHUNK
        out = ctypes.create_string_buffer(n)
        obuf = _OutBuffer(ctypes.cast(out, ctypes.c_void_p), n, 0)
        while obuf.pos < n:
            if self._pos >= len(self._input):
                if self._eof:
                    break
                self._input = self._raw.read(CHUNK)
                self._pos = 0
                self._cbuf = ctypes.create_string_buffer(self._input, max(len(self._input), 1))
                if not self._input:
                    self._eof = True
            ibuf = _InBuffer(ctypes.cast(self._cbuf, ctypes.c_void_p), len(self._input), self._pos)
            before = obuf.pos
            self._backend._check(self._lib.ZSTD_decompressStream(
                self._ctx, ctypes.byref(obuf), ctypes.byref(ibuf)))
            self._pos = ibuf.pos
            if self._eof and obuf.pos == before:
                break
        return out.raw[:obuf.pos]

    def close(self):
        if self._ctx:
            self._lib.ZSTD_freeDCtx(self._ctx)
            self._ctx = None
        super().close()


class _AesBackend:
    """One way of running AES-128-CTR: `name` and `ctr(key, iv)`."""

    name = ""

    def ctr(self, key: bytes, iv: bytes):  # pragma: no cover - interface
        """An object whose update(data) XORs the next keystream bytes into data."""
        raise NotImplementedError


class _CryptographyAes(_AesBackend):
    name = "cryptography"

    def __init__(self):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        self._parts = (Cipher, algorithms, modes)

    def ctr(self, key, iv):
        cipher, algorithms, modes = self._parts
        return cipher(algorithms.AES(key), modes.CTR(iv)).encryptor()


class _PureAes(_AesBackend):
    """FIPS-197 AES in plain Python: slow, for hosts with neither libcrypto nor cryptography."""

    name = "built-in Python AES (slow)"

    def ctr(self, key, iv):
        return switch_zstd.Ctr(key, iv)


class _LibcryptoAes(_AesBackend):
    name = "libcrypto"

    def __init__(self, path: str):
        lib = ctypes.CDLL(path)
        lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
        lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
        lib.EVP_aes_128_ctr.restype = ctypes.c_void_p
        lib.EVP_EncryptInit_ex.restype = ctypes.c_int
        lib.EVP_EncryptInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                           ctypes.c_char_p, ctypes.c_char_p]
        lib.EVP_EncryptUpdate.restype = ctypes.c_int
        lib.EVP_EncryptUpdate.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
        self.lib = lib
        self.path = path

    def ctr(self, key, iv):
        return _LibcryptoCtr(self.lib, key, iv)


class _LibcryptoCtr:
    def __init__(self, lib, key: bytes, iv: bytes):
        self._lib = lib
        self._ctx = lib.EVP_CIPHER_CTX_new()
        if not self._ctx or lib.EVP_EncryptInit_ex(self._ctx, lib.EVP_aes_128_ctr(), None, key, iv) != 1:
            raise NszError("OpenSSL could not start AES-CTR")

    def update(self, data: bytes) -> bytes:
        out = ctypes.create_string_buffer(len(data) + 16)
        written = ctypes.c_int(0)
        if self._lib.EVP_EncryptUpdate(self._ctx, out, ctypes.byref(written), data, len(data)) != 1:
            raise NszError("OpenSSL AES-CTR failed")
        return out.raw[:written.value]

    def __del__(self):
        ctx, self._ctx = getattr(self, "_ctx", None), None
        if ctx:
            self._lib.EVP_CIPHER_CTX_free(ctx)


# NIST SP 800-38A F.5.1, the first block of CTR-AES128.Encrypt.
_AES_KEY = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
_AES_IV = bytes.fromhex("f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff")
_AES_PLAIN = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a")
_AES_CIPHER = bytes.fromhex("874d6191b620e3261bef6864990db6ce")


def _loaded_libraries(fragment: str) -> list[str]:
    """Shared objects this process already mapped whose name contains `fragment`."""
    found: list[str] = []
    with contextlib.suppress(OSError):
        with open("/proc/self/maps", encoding="utf-8", errors="replace") as maps:
            for line in maps:
                path = line.rsplit(None, 1)[-1] if "/" in line else ""
                if fragment in os.path.basename(path) and path not in found:
                    found.append(path)
    return found


def _candidates(name: str, fragment: str, sonames: tuple[str, ...]) -> list[str]:
    with contextlib.suppress(ImportError):
        import _ssl  # noqa: F401 - maps OpenSSL's libcrypto into the process (Android names it oddly)
    paths = _loaded_libraries(fragment)
    located = ctypes.util.find_library(name)
    if located:
        paths.append(located)
    folders = {sys.base_prefix, os.path.join(sys.base_prefix, "DLLs"),
               os.path.join(sys.base_prefix, "lib"), "/opt/homebrew/lib", "/usr/local/lib"}
    with contextlib.suppress(ImportError, AttributeError):
        import _hashlib
        folders.add(os.path.dirname(_hashlib.__file__))
    for folder in sorted(folders):
        for pattern in (f"lib{name}*.dll", f"lib{name}*.dylib", f"lib{name}.so*", f"lib{name}_*.so"):
            paths.extend(sorted(glob.glob(os.path.join(folder, pattern))))
    paths.extend(sonames)
    seen: list[str] = []
    for path in paths:
        if path and path not in seen and not _unsafe_on_macos(path):
            seen.append(path)
    return seen


def _unsafe_on_macos(path: str) -> bool:
    """macOS's own libcrypto and libssl abort any process that loads them.

    /usr/lib/libcrypto.dylib is a stub kept for old binaries: dlopen of it
    prints "loading libcrypto in an unsafe way" and calls abort(), which no
    try/except can catch, so ROMarr died the first time anything asked
    whether NSZ conversion could run. `find_library("crypto")` returns
    exactly that path on a Mac. Versioned copies (Python.org's own
    libcrypto.3.dylib, Homebrew's openssl@3) are fine.
    """
    if sys.platform != "darwin":
        return False
    name = os.path.basename(path)
    if not name.startswith(("libcrypto", "libssl")):
        return False
    return "/" not in path or os.path.realpath(path).startswith("/usr/lib/")


_backend_lock = threading.Lock()
_backends: dict[str, object] = {}


def _first_working(factories) -> tuple[object | None, list[str]]:
    problems = []
    for label, factory, check in factories:
        try:
            backend = factory()
            check(backend)
            return backend, problems
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:  # noqa: BLE001 - a broken optional module can panic (pyo3)
            problems.append(f"{label}: {type(exc).__name__}")
    return None, problems


def _check_zstd(backend: _ZstdBackend) -> None:
    sample = b"ROMarr NSZ self-test " * 200
    packed = backend.compress(sample, 3)
    if backend.decompress(packed, len(sample)) != sample:
        raise NszError("one-shot round trip failed")
    with contextlib.closing(backend.reader(io.BytesIO(packed + packed))) as stream:
        got = b""
        while True:
            part = stream.read(1000)
            if not part:
                break
            if len(part) > 1000:
                raise NszError("stream read was not bounded")
            got += part
    if got != sample + sample:
        raise NszError("stream round trip failed")


def _check_aes(backend: _AesBackend) -> None:
    ctr = backend.ctr(_AES_KEY, _AES_IV)
    if ctr.update(_AES_PLAIN[:5]) + ctr.update(_AES_PLAIN[5:]) != _AES_CIPHER:
        raise NszError("known-answer test failed")


def zstd_backend() -> _ZstdBackend | None:
    """The first zstd backend that passes its self-test, or None."""
    with _backend_lock:
        if "zstd" not in _backends:
            factories = [("compression.zstd", _StdlibZstd, _check_zstd),
                         ("zstandard", _ZstandardModule, _check_zstd)]
            factories += [(f"libzstd ({path})", lambda p=path: _LibZstd(p), _check_zstd)
                          for path in _candidates("zstd", "libzstd", ("libzstd.so.1", "libzstd.dylib"))]
            factories.append(("built-in Python zstd", _PureZstd, _check_zstd))
            _backends["zstd"], _backends["zstd_problems"] = _first_working(factories)
        return _backends["zstd"]  # type: ignore[return-value]


def aes_backend() -> _AesBackend | None:
    """The first AES-128-CTR backend that passes its known-answer test, or None."""
    with _backend_lock:
        if "aes" not in _backends:
            factories = [(f"libcrypto ({path})", lambda p=path: _LibcryptoAes(p), _check_aes)
                         for path in _candidates("crypto", "libcrypto",
                                                 ("libcrypto.so.3", "libcrypto.so.1.1"))]
            factories.append(("cryptography", _CryptographyAes, _check_aes))
            factories.append(("built-in Python AES", _PureAes, _check_aes))
            _backends["aes"], _backends["aes_problems"] = _first_working(factories)
        return _backends["aes"]  # type: ignore[return-value]


def engine_status() -> dict:
    """Whether the built-in converter can run here, and which backends it uses."""
    zstd, aes = zstd_backend(), aes_backend()
    missing = []
    if zstd is None:
        missing.append("zstd (use Python 3.14+, install the zstandard package, or install libzstd)")
    if aes is None:
        missing.append("AES (install the cryptography package or OpenSSL's libcrypto)")
    return {"available": not missing, "zstd": zstd.name if zstd else "",
            "aes": aes.name if aes else "", "missing": missing}


def _require_engine() -> tuple[_ZstdBackend, _AesBackend]:
    status = engine_status()
    if not status["available"]:
        raise NszError("the built-in NSZ converter cannot run here: missing "
                       + "; ".join(status["missing"]))
    return zstd_backend(), aes_backend()  # type: ignore[return-value]


# ------------------------------------------------------------------ formats --

@dataclass
class Pfs0Entry:
    """One file inside a PFS0 (NSP/NSZ): absolute `offset` in the container."""
    name: str
    offset: int
    size: int


@dataclass
class Pfs0:
    """A parsed PFS0 header; `data_start` is where file offsets count from."""
    entries: list[Pfs0Entry]
    string_table_size: int
    data_start: int


def read_pfs0(f, total_size: int | None = None) -> Pfs0:
    """Parse the PFS0 header at the start of `f`. Refuses malformed tables."""
    f.seek(0)
    head = f.read(0x10)
    if len(head) < 0x10 or head[:4] != b"PFS0":
        raise NszError("not an NSP/NSZ file (no PFS0 header)")
    count, table_size = struct.unpack_from("<II", head, 4)
    if count == 0 or count > 0x10000 or table_size > 0x100000:
        raise NszError("the PFS0 header is corrupt")
    raw = f.read(0x18 * count)
    table = f.read(table_size)
    if len(raw) < 0x18 * count or len(table) < table_size:
        raise NszError("the PFS0 header is truncated")
    data_start = 0x10 + 0x18 * count + table_size
    entries = []
    for index in range(count):
        offset, size, name_offset = struct.unpack_from("<QQI", raw, index * 0x18)
        if name_offset >= table_size:
            raise NszError("the PFS0 name table is corrupt")
        name = table[name_offset:table.index(b"\0", name_offset) if b"\0" in table[name_offset:]
                     else table_size].decode("utf-8", "replace")
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise NszError(f"the PFS0 holds an unsafe file name: {name!r}")
        start = data_start + offset
        if total_size is not None and start + size > total_size:
            raise NszError(f"{name} runs past the end of the file")
        entries.append(Pfs0Entry(name, start, size))
    return Pfs0(entries, table_size, data_start)


def pfs0_header(files: list[tuple[str, int]], string_table_size: int | None = None) -> bytes:
    """A PFS0 header for `files` (name, size) laid out back to back.

    With `string_table_size` (the source's), the header keeps the source's size,
    which is how nsz rebuilds the original NSP; a table too small for the new
    names grows to fit. Without it, the header is padded to 0x20 as nsz's
    --fix-padding does.
    """
    names = b"".join(name.encode("utf-8") + b"\0" for name, _ in files)
    if string_table_size is None:
        unpadded = 0x10 + 0x18 * len(files) + len(names)
        string_table_size = len(names) + (0x20 - unpadded % 0x20)
    string_table_size = max(string_table_size, len(names))
    out = bytearray(b"PFS0" + struct.pack("<II", len(files), string_table_size) + b"\0" * 4)
    offset = name_offset = 0
    for name, size in files:
        out += struct.pack("<QQII", offset, size, name_offset, 0)
        offset += size
        name_offset += len(name.encode("utf-8")) + 1
    out += names + b"\0" * (string_table_size - len(names))
    return bytes(out)


@dataclass
class NczSection:
    """One NCZSECTN entry; `crypto_type` 3 (CTR) and 4 (BKTR) are encrypted."""
    offset: int
    size: int
    crypto_type: int
    key: bytes = b""
    counter: bytes = b""

    @property
    def encrypted(self) -> bool:
        return self.crypto_type in (3, 4)


@dataclass
class NczLayout:
    """Where an NCZ's parts are, relative to the NCZ's own first byte."""
    sections: list[NczSection]
    nca_size: int
    body: int                 # first byte after the section table
    block_exponent: int = 0   # 0 means solid
    block_sizes: list[int] = field(default_factory=list)
    decompressed_size: int = 0


class _Window:
    """A read-only view of `size` bytes at `offset` in `f`."""

    def __init__(self, f, offset: int, size: int):
        self.f, self.start, self.size, self.pos = f, offset, size, 0

    def seek(self, pos: int, whence: int = 0) -> int:
        self.pos = pos if whence == 0 else (self.pos + pos if whence == 1 else self.size + pos)
        return self.pos

    def tell(self) -> int:
        return self.pos

    def read(self, n: int = -1) -> bytes:
        left = self.size - self.pos
        n = left if n is None or n < 0 else min(n, left)
        if n <= 0:
            return b""
        self.f.seek(self.start + self.pos)
        data = self.f.read(n)
        self.pos += len(data)
        return data

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


def read_ncz_layout(ncz) -> NczLayout:
    """Parse the NCZSECTN table (and NCZBLOCK header) of an NCZ window."""
    ncz.seek(NCA_HEADER_SIZE)
    head = ncz.read(16)
    if len(head) < 16 or head[:8] != b"NCZSECTN":
        raise NszError("not an NCZ (no NCZSECTN table)")
    (count,) = struct.unpack_from("<Q", head, 8)
    if not 0 < count <= 64:
        raise NszError("the NCZ section table is corrupt")
    raw = ncz.read(0x40 * count)
    if len(raw) < 0x40 * count:
        raise NszError("the NCZ section table is truncated")
    sections = []
    for index in range(count):
        offset, size, crypto, _pad = struct.unpack_from("<QQQQ", raw, index * 0x40)
        base = index * 0x40 + 0x20
        sections.append(NczSection(offset, size, crypto, raw[base:base + 16], raw[base + 16:base + 32]))
    sections.sort(key=lambda s: s.offset)
    if sections[0].offset < NCA_HEADER_SIZE:
        raise NszError("an NCZ section overlaps the NCA header")
    if sections[0].offset > NCA_HEADER_SIZE:
        # Bytes between the header and the first section are stored plain.
        sections.insert(0, NczSection(NCA_HEADER_SIZE, sections[0].offset - NCA_HEADER_SIZE, 1))
    position = NCA_HEADER_SIZE
    for section in sections:
        if section.offset != position:
            raise NszError("the NCZ sections are not contiguous")
        position += section.size
    layout = NczLayout(sections, position, ncz.tell())
    magic = ncz.read(8)
    if magic == b"NCZBLOCK":
        info = ncz.read(16)
        if len(info) < 16:
            raise NszError("the NCZBLOCK header is truncated")
        _version, _kind, _unused, exponent, blocks, size = struct.unpack("<BBBBIQ", info)
        if not 14 <= exponent <= 32:
            raise NszError("the NCZBLOCK block size is corrupt")
        sizes = ncz.read(4 * blocks)
        if len(sizes) < 4 * blocks:
            raise NszError("the NCZBLOCK size list is truncated")
        layout.block_exponent = exponent
        layout.block_sizes = list(struct.unpack(f"<{blocks}I", sizes))
        layout.decompressed_size = size
        layout.body = ncz.tell()
    return layout


def _plain_stream(ncz, layout: NczLayout, zstd: _ZstdBackend):
    """Yield the decompressed NCA body (everything after the 0x4000 header)."""
    if not layout.block_exponent:
        with contextlib.closing(zstd.reader(_Window(ncz, layout.body, max(0, ncz.size - layout.body)))) as reader:
            while True:
                part = reader.read(CHUNK)
                if not part:
                    return
                yield part
    block = 1 << layout.block_exponent
    position = layout.body
    remaining = layout.decompressed_size
    for stored in layout.block_sizes:
        expected = min(block, remaining)
        ncz.seek(position)
        data = ncz.read(stored)
        if len(data) != stored:
            raise NszError("the NCZ ends early")
        position += stored
        # A block that did not shrink is stored as it was, which nsz marks by
        # storing exactly the decompressed length.
        if stored < expected:
            data = zstd.decompress(data, expected)
        if len(data) != expected:
            raise NszError("an NCZ block has the wrong size")
        remaining -= expected
        yield data


def rebuild_nca(ncz, out, *, zstd: _ZstdBackend, aes: _AesBackend,
                progress: Callable[[int], None] | None = None) -> tuple[int, str]:
    """Write the NCA an NCZ window holds to `out` (or only hash it when None).

    Returns (bytes, sha256 hex) of the rebuilt NCA.
    """
    layout = read_ncz_layout(ncz)
    ncz.seek(0)
    header = ncz.read(NCA_HEADER_SIZE)
    if len(header) != NCA_HEADER_SIZE:
        raise NszError("the NCZ is truncated")
    digest = hashlib.sha256(header)
    if out is not None:
        out.write(header)
    written = NCA_HEADER_SIZE
    sections = iter(layout.sections)
    section = next(sections)
    cipher = None
    for chunk in _plain_stream(ncz, layout, zstd):
        view = memoryview(chunk)
        while view.nbytes:
            while written >= section.offset + section.size:
                section = next(sections, None)
                cipher = None
                if section is None:
                    raise NszError("the NCZ holds more data than its sections")
            take = min(view.nbytes, section.offset + section.size - written)
            piece = bytes(view[:take])
            view = view[take:]
            if section.encrypted:
                if cipher is None:
                    cipher = _section_cipher(aes, section, written)
                piece = cipher.update(piece)
            digest.update(piece)
            if out is not None:
                out.write(piece)
            written += take
            if progress is not None:
                progress(take)
    if written != layout.nca_size:
        raise NszError(f"the NCZ decompressed to {written} bytes, expected {layout.nca_size}")
    return written, digest.hexdigest()


def _section_cipher(aes: _AesBackend, section: NczSection, position: int):
    """AES-CTR positioned at `position`: nonce from the counter, block index after."""
    counter = section.counter[:8] + (position >> 4).to_bytes(8, "big")
    cipher = aes.ctr(section.key, counter)
    skip = position & 0xF
    if skip:
        cipher.update(b"\0" * skip)
    return cipher


def nca_size_of(ncz) -> int:
    """The size of the NCA an NCZ window rebuilds to."""
    return read_ncz_layout(ncz).nca_size


def _verified(name: str, digest: str) -> bool | None:
    """True/False when `name` is an NCA ID that can be checked, else None."""
    stem = name.lower().split(".", 1)[0]
    return digest[:32] == stem if _NCA_ID.match(stem) else None


# ------------------------------------------------------------ conversions --

@dataclass
class Outcome:
    """What one conversion did. `status` is converted, verified, skipped or failed."""
    source: str
    status: str
    output: str = ""
    error: str = ""
    files: int = 0
    verified: int = 0
    unchecked: int = 0
    bytes_in: int = 0
    bytes_out: int = 0
    seconds: float = 0.0
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _target_for(source: Path) -> Path:
    suffix = DECOMPRESS_SUFFIX.get(source.suffix.lower())
    if not suffix:
        raise NszError("only .nsz and .ncz files can be decompressed by the built-in converter")
    return source.with_suffix(suffix if source.suffix.islower() else suffix.upper())


def _staging(target: Path) -> Path:
    return target.with_name(f"{STAGING_PREFIX}{uuid.uuid4().hex[:8]}-{target.name}")


def decompress(source: str | Path, *, verify_only: bool = False,
               progress: Callable[[int, int], None] | None = None) -> Outcome:
    """Turn an .nsz into an .nsp (or an .ncz into an .nca) beside it.

    Every rebuilt NCA whose name is an NCA ID must hash to that ID or nothing
    is kept. With `verify_only`, nothing is written at all. The source is never
    changed or removed, and an existing output is never overwritten.
    """
    started = time.monotonic()
    path = Path(source)
    outcome = Outcome(str(path), "failed")
    staged: Path | None = None
    try:
        target = _target_for(path)
        zstd, aes = _require_engine()
        if not verify_only and (target.exists() or target.is_symlink()):
            outcome.status, outcome.output = "skipped", str(target)
            outcome.error = f"{target.name} already exists; it was left as it is"
            return outcome
        total = path.stat().st_size
        outcome.bytes_in = total
        done = 0

        def tick(n: int) -> None:
            nonlocal done
            done += n
            if progress is not None:
                progress(done, total)

        with open(path, "rb") as f:
            if not verify_only:
                staged = _staging(target)
            sink = open(staged, "xb") if staged else contextlib.nullcontext(None)
            with sink as out:
                if path.suffix.lower() == ".ncz":
                    window = _Window(f, 0, total)
                    size, digest = rebuild_nca(window, out, zstd=zstd, aes=aes)
                    results = [(path.name, digest)]
                    outcome.bytes_out = size
                    tick(total)
                else:
                    results = _decompress_pfs0(f, total, out, zstd, aes, tick)
                    outcome.bytes_out = out.tell() if out else 0
                if out is not None:
                    out.flush()
                    os.fsync(out.fileno())
        for name, digest in results:
            check = _verified(name, digest)
            outcome.files += 1
            if check is None:
                outcome.unchecked += 1
            elif check:
                outcome.verified += 1
            else:
                raise NszError(f"{name} failed verification: its contents hash to "
                               f"{digest[:32]}, not its name; the file is corrupt")
        if verify_only:
            outcome.status = "verified"
        else:
            if target.exists() or target.is_symlink():
                raise NszError(f"{target.name} appeared while converting; it was left as it is")
            os.replace(staged, target)
            staged = None
            outcome.status, outcome.output = "converted", str(target)
    except NszError as exc:
        outcome.error = str(exc)
    except OSError as exc:
        outcome.error = f"{type(exc).__name__}: {exc.strerror or exc}"
    except Exception as exc:  # noqa: BLE001 - a zstd backend's own error for damaged data
        outcome.error = f"the file is damaged or truncated ({type(exc).__name__})"
    finally:
        if staged is not None:
            with contextlib.suppress(OSError):
                staged.unlink()
        outcome.seconds = round(time.monotonic() - started, 2)
    return outcome


def _decompress_pfs0(f, total: int, out, zstd, aes, tick) -> list[tuple[str, str]]:
    """Rebuild every NCZ in an NSZ into `out` as an NSP; return (name, sha256)."""
    pfs = read_pfs0(f, total)
    planned: list[tuple[str, int, Pfs0Entry]] = []
    for entry in pfs.entries:
        if entry.name.lower().endswith(".ncz"):
            size = nca_size_of(_Window(f, entry.offset, entry.size))
            planned.append((entry.name[:-4] + ".nca", size, entry))
        else:
            planned.append((entry.name, entry.size, entry))
    names = [name.lower() for name, _, _ in planned]
    if len(set(names)) != len(names):
        raise NszError("the NSZ holds the same file twice")
    header = pfs0_header([(name, size) for name, size, _ in planned], pfs.string_table_size)
    if out is not None:
        out.write(header)
    results = []
    for name, size, entry in planned:
        window = _Window(f, entry.offset, entry.size)
        if entry.name.lower().endswith(".ncz"):
            written, digest = rebuild_nca(window, out, zstd=zstd, aes=aes)
        else:
            digest_obj = hashlib.sha256()
            written = 0
            while True:
                part = window.read(CHUNK)
                if not part:
                    break
                digest_obj.update(part)
                if out is not None:
                    out.write(part)
                written += len(part)
            digest = digest_obj.hexdigest()
        if written != size:
            raise NszError(f"{name} came out at {written} bytes, expected {size}")
        tick(entry.size)
        if name.lower().endswith(".nca"):
            results.append((name, digest))
    return results


# ------------------------------------------------------------------- keys --

def keys_status(path: str | os.PathLike | None) -> dict:
    """Whether a keys file is set and usable. Never returns a key value."""
    text = str(path or "").strip()
    status = {"configured": bool(text), "found": False, "readable": False,
              "entries": 0, "has_header_key": False, "error": ""}
    if not text:
        return status
    keys = Path(text).expanduser()
    if keys.is_dir():
        keys = next((keys / name for name in ("prod.keys", "keys.txt") if (keys / name).is_file()), keys)
    if not keys.is_file():
        status["error"] = "no keys file at that path"
        return status
    status["found"] = True
    try:
        if keys.stat().st_size > 1_000_000:
            status["error"] = "that file is too large to be a keys file"
            return status
        names = set()
        with open(keys, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                match = _KEY_LINE.match(line)
                if match:
                    names.add(match.group(1).lower())
    except OSError as exc:
        status["error"] = f"cannot read it: {exc.strerror or type(exc).__name__}"
        return status
    status.update(readable=True, entries=len(names), has_header_key="header_key" in names)
    if not names:
        status["error"] = "no 'name = hex' lines in that file"
    elif "header_key" not in names:
        status["error"] = "the file has no header_key, so nsz cannot use it"
    return status


# --------------------------------------------------------------- nsz tool --

def find_nsz_tool(env: dict | None = None) -> str:
    """The `nsz` command to run: ROMARR_NSZ_PATH, else `nsz` on PATH, else ""."""
    override = str((env or os.environ).get("ROMARR_NSZ_PATH", "") or "").strip()
    if override:
        return override if os.path.isfile(override) and os.access(override, os.X_OK) else ""
    return shutil.which("nsz") or ""


def tool_command(tool: str, action: str, source: Path, outdir: Path, keys: str,
                 compression: str = "block:18") -> list[str]:
    """The nsz command line for `action` on `source`, writing into `outdir`."""
    command = [tool, "--keys", keys]
    if action == "compress":
        mode, level = compression.split(":", 1)
        command += ["-C", "-l", str(int(level)), "--block" if mode == "block" else "--solid", "-V"]
    elif action == "decompress":
        command += ["-D"]
    else:
        raise NszError(f"unknown nsz action {action!r}")
    return command + ["-o", str(outdir), str(source)]


def run_nsz_tool(source: str | Path, action: str, *, keys_path: str, tool: str = "",
                 compression: str = "block:18", timeout: float = 6 * 3600,
                 env: dict | None = None) -> Outcome:
    """Run the operator's own `nsz` with their keys for what needs keys.

    NSP to NSZ and XCI to XCZ (`compress`, verified by nsz's -V) and XCZ to XCI
    (`decompress`). The output is staged in a hidden folder beside the source
    and moved into place only if nsz succeeded; the source is never removed.
    """
    started = time.monotonic()
    path = Path(source)
    outcome = Outcome(str(path), "failed")
    workdir: Path | None = None
    try:
        suffix = TOOL_SUFFIX.get(action, {}).get(path.suffix.lower())
        if not suffix:
            raise NszError(f"nsz cannot {action} a {path.suffix or 'file'} here")
        status = keys_status(keys_path)
        if not status["readable"] or not status["has_header_key"]:
            raise NszError("set Switch keys file to your own prod.keys first"
                           + (f" ({status['error']})" if status["error"] else ""))
        tool = tool or find_nsz_tool(env)
        if not tool:
            raise NszError("the nsz tool is not installed on this server "
                           "(pip install nsz, or set ROMARR_NSZ_PATH)")
        target = path.with_suffix(suffix)
        if target.exists() or target.is_symlink():
            outcome.status, outcome.output = "skipped", str(target)
            outcome.error = f"{target.name} already exists; it was left as it is"
            return outcome
        workdir = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=path.parent))
        keys = str(Path(keys_path).expanduser())
        command = tool_command(tool, action, path, workdir, keys, compression)
        child_env = dict(os.environ if env is None else env)
        child_env["HOME"] = str(workdir)  # nsz finds no other keys than the ones given
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                env=child_env, check=False)
        produced = workdir / target.name
        if result.returncode != 0 or not produced.is_file():
            tail = (result.stderr or result.stdout or "").strip().splitlines()[-3:]
            raise NszError("nsz did not finish: " + (" / ".join(tail) or f"exit {result.returncode}"))
        if target.exists() or target.is_symlink():
            raise NszError(f"{target.name} appeared while converting; it was left as it is")
        os.replace(produced, target)
        outcome.status, outcome.output = "converted", str(target)
        outcome.bytes_in, outcome.bytes_out = path.stat().st_size, target.stat().st_size
    except subprocess.TimeoutExpired:
        outcome.error = "nsz ran past its time limit and was stopped"
    except NszError as exc:
        outcome.error = str(exc)
    except OSError as exc:
        outcome.error = f"{type(exc).__name__}: {exc.strerror or exc}"
    finally:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
        outcome.seconds = round(time.monotonic() - started, 2)
    return outcome


# ------------------------------------------------------------------- jobs --

ACTIONS = ("decompress", "verify", "compress")
_JOB_HISTORY = 50


class Jobs:
    """Conversions run one at a time on a worker thread, with a short history."""

    def __init__(self, on_done: Callable[[Outcome], None] | None = None):
        self._lock = threading.Lock()
        self._queue: list[dict] = []
        self._rows: list[dict] = []
        self._thread: threading.Thread | None = None
        self._on_done = on_done

    def submit(self, source: Path, action: str, runner: Callable[[Callable[[int, int], None]], Outcome]) -> dict:
        """Queue `runner` for `source`; a file already queued is not queued twice."""
        with self._lock:
            for row in self._rows:
                if row["source"] == str(source) and row["state"] in ("queued", "running"):
                    return dict(row)
            row = {"id": uuid.uuid4().hex[:12], "source": str(source), "action": action,
                   "state": "queued", "done": 0, "total": 0, "result": None,
                   "queued_at": time.time()}
            self._rows.append(row)
            self._queue.append({"row": row, "runner": runner})
            del self._rows[:-_JOB_HISTORY]
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="romarr-nsz", daemon=True)
                self._thread.start()
            return dict(row)

    def list(self) -> list[dict]:
        with self._lock:
            return [dict(row) for row in reversed(self._rows)]

    def _work(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._thread = None
                    return
                item = self._queue.pop(0)
                row = item["row"]
                row["state"] = "running"

            def progress(done: int, total: int, row=row) -> None:
                row["done"], row["total"] = done, total

            try:
                outcome = item["runner"](progress)
            except Exception as exc:  # noqa: BLE001 - one job never stops the rest
                log.warning("nsz: job for %s failed", Path(row["source"]).name, exc_info=True)
                outcome = Outcome(row["source"], "failed", error=f"unexpected error: {type(exc).__name__}")
            with self._lock:
                row["state"] = "finished"
                row["result"] = outcome.to_dict()
            if self._on_done is not None:
                with contextlib.suppress(Exception):
                    self._on_done(outcome)
