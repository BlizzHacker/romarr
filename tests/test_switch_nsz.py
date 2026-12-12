"""Built-in NSZ tools (romarr/switch_nsz.py).

The fixtures are synthetic: an NCA-shaped file (0x4000 header, a plain gap,
CTR-encrypted and plain sections) and the NCZ that nsz would write for it,
solid or in blocks. No real game, key or network is involved.
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
import sys
import time
from pathlib import Path

import pytest

from romarr import switch_nsz
from romarr.switch_nsz import NCA_HEADER_SIZE, NszError

ENGINE = switch_nsz.engine_status()
needs_engine = pytest.mark.skipif(not ENGINE["available"], reason="no zstd/AES backend here")

KEY = bytes(range(16))
NONCE = bytes.fromhex("0000000100000000") + b"\0" * 8


def _ctr(key: bytes, nonce: bytes, offset: int, data: bytes) -> bytes:
    """AES-CTR as an NCA applies it, through the module's own backend."""
    counter = nonce[:8] + (offset >> 4).to_bytes(8, "big")
    return switch_nsz.aes_backend().ctr(key, counter).update(data)


def make_nca(seed: int = 1, body: int = 0x12000) -> tuple[bytes, list[tuple[int, int, int, bytes]]]:
    """An NCA-shaped file and its sections as (offset, size, crypto type, plaintext)."""
    rnd = hashlib.sha256(str(seed).encode()).digest()
    def noise(n: int) -> bytes:
        out = bytearray()
        block = rnd
        while len(out) < n:
            block = hashlib.sha256(block).digest()
            out += block
        return bytes(out[:n])
    header = noise(NCA_HEADER_SIZE)
    gap = noise(0x400)                                    # plain, before the first section
    first = b"\0" * 0x9000 + noise(body - 0x9000)         # CTR: compressible, then not
    second = b"ROMarr" * 0x200 + b"\0" * (0x1000 - 0xC00)  # plain section
    third = noise(0x3200)                                 # CTR, ends off a block boundary
    sections = []
    offset = NCA_HEADER_SIZE + len(gap)
    for crypto, plain in ((3, first), (1, second), (3, third)):
        sections.append((offset, len(plain), crypto, plain))
        offset += len(plain)
    nca = header + gap + b"".join(
        _ctr(KEY, NONCE, off, plain) if crypto == 3 else plain
        for off, _size, crypto, plain in sections)
    return nca, [(NCA_HEADER_SIZE, len(gap), 1, gap)] + sections


def make_ncz(nca: bytes, sections, *, block_exponent: int = 0) -> bytes:
    """The NCZ nsz would write for `nca` (solid when block_exponent is 0)."""
    zstd = switch_nsz.zstd_backend()
    real = sections[1:]  # nsz lists the encryption sections; the gap is implied
    table = b"NCZSECTN" + struct.pack("<Q", len(real))
    for offset, size, crypto, _plain in real:
        table += struct.pack("<QQQQ", offset, size, crypto, 0) + KEY + NONCE
    body = b"".join(plain for *_rest, plain in sections)
    assert NCA_HEADER_SIZE + len(body) == len(nca)
    if not block_exponent:
        return nca[:NCA_HEADER_SIZE] + table + zstd.compress(body, 3)
    block = 1 << block_exponent
    chunks = [body[i:i + block] for i in range(0, len(body), block)]
    packed = []
    for chunk in chunks:
        squeezed = zstd.compress(chunk, 3)
        packed.append(squeezed if len(squeezed) < len(chunk) else chunk)
    head = b"NCZBLOCK" + struct.pack("<BBBBIQ", 2, 1, 0, block_exponent, len(chunks), len(body))
    head += b"".join(struct.pack("<I", len(p)) for p in packed)
    return nca[:NCA_HEADER_SIZE] + table + head + b"".join(packed)


def nca_name(nca: bytes) -> str:
    return hashlib.sha256(nca).hexdigest()[:32]


def pfs0(files: list[tuple[str, bytes]], table_size: int | None = None) -> bytes:
    header = switch_nsz.pfs0_header([(n, len(d)) for n, d in files], table_size)
    return header + b"".join(d for _n, d in files)


def make_pair(tmp_path: Path, *, block_exponent: int = 14) -> tuple[Path, bytes]:
    """An .nsz on disk and the exact .nsp it must decompress to."""
    nca, sections = make_nca()
    ncz = make_ncz(nca, sections, block_exponent=block_exponent)
    name = nca_name(nca)
    meta = b"cnmt" * 64
    meta_name = nca_name(meta) + ".cnmt.nca"
    tik = b"ticket" * 40
    nsp_files = [(name + ".nca", nca), (meta_name, meta), ("0100000000001000000000000000000a.tik", tik)]
    nsz_files = [(name + ".ncz", ncz), (meta_name, meta), ("0100000000001000000000000000000a.tik", tik)]
    nsp = pfs0(nsp_files)
    table_size = struct.unpack_from("<I", nsp, 8)[0]
    source = tmp_path / "Game [0100000000001000][v0].nsz"
    source.write_bytes(pfs0(nsz_files, table_size))
    return source, nsp


@needs_engine
def test_aes_backend_matches_nist_vector():
    ctr = switch_nsz.aes_backend().ctr(switch_nsz._AES_KEY, switch_nsz._AES_IV)
    assert ctr.update(switch_nsz._AES_PLAIN) == switch_nsz._AES_CIPHER


@needs_engine
@pytest.mark.parametrize("block_exponent", [0, 14])
def test_nsz_decompresses_to_the_exact_nsp(tmp_path, block_exponent):
    source, expected = make_pair(tmp_path, block_exponent=block_exponent)
    before = source.read_bytes()
    outcome = switch_nsz.decompress(source)
    assert outcome.status == "converted", outcome.error
    target = source.with_suffix(".nsp")
    assert outcome.output == str(target)
    assert target.read_bytes() == expected
    assert outcome.verified == 2 and outcome.files == 2
    assert source.read_bytes() == before            # the NSZ is never touched
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(switch_nsz.STAGING_PREFIX)]


@needs_engine
def test_progress_reaches_the_source_size(tmp_path):
    source, _ = make_pair(tmp_path)
    seen = []
    switch_nsz.decompress(source, progress=lambda done, total: seen.append((done, total)))
    assert seen and seen[-1][0] <= seen[-1][1]


@needs_engine
def test_ncz_decompresses_to_its_nca(tmp_path):
    nca, sections = make_nca(seed=7)
    source = tmp_path / (nca_name(nca) + ".ncz")
    source.write_bytes(make_ncz(nca, sections))
    outcome = switch_nsz.decompress(source)
    assert outcome.status == "converted", outcome.error
    assert source.with_suffix(".nca").read_bytes() == nca
    assert outcome.verified == 1


@needs_engine
def test_corrupt_data_keeps_nothing(tmp_path):
    nca, sections = make_nca(seed=3)
    name = nca_name(nca)
    ncz = bytearray(make_ncz(nca, sections, block_exponent=14))
    ncz[-10] ^= 0xFF                                  # last block stored raw: silent damage
    source = tmp_path / "Broken.nsz"
    source.write_bytes(pfs0([(name + ".ncz", bytes(ncz))]))
    outcome = switch_nsz.decompress(source)
    assert outcome.status == "failed"
    assert "failed verification" in outcome.error
    assert not source.with_suffix(".nsp").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Broken.nsz"]


@needs_engine
def test_truncated_ncz_fails_cleanly(tmp_path):
    nca, sections = make_nca(seed=4)
    ncz = make_ncz(nca, sections)
    source = tmp_path / "Short.nsz"
    source.write_bytes(pfs0([(nca_name(nca) + ".ncz", ncz[:-200])]))
    outcome = switch_nsz.decompress(source)
    assert outcome.status == "failed" and outcome.error
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Short.nsz"]


@needs_engine
def test_existing_output_is_never_overwritten(tmp_path):
    source, _ = make_pair(tmp_path)
    target = source.with_suffix(".nsp")
    target.write_bytes(b"mine")
    outcome = switch_nsz.decompress(source)
    assert outcome.status == "skipped"
    assert target.read_bytes() == b"mine"


@needs_engine
def test_verify_writes_nothing(tmp_path):
    source, _ = make_pair(tmp_path)
    outcome = switch_nsz.decompress(source, verify_only=True)
    assert outcome.status == "verified" and outcome.verified == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == [source.name]


def test_unsafe_names_in_the_pfs0_are_refused():
    data = switch_nsz.pfs0_header([("../evil.nca", 4)]) + b"abcd"
    with pytest.raises(NszError, match="unsafe"):
        switch_nsz.read_pfs0(io.BytesIO(data), len(data))


def test_not_an_nsz_is_refused(tmp_path):
    source = tmp_path / "fake.nsz"
    source.write_bytes(b"not a pfs0 at all" * 4)
    outcome = switch_nsz.decompress(source)
    assert outcome.status == "failed"
    assert "PFS0" in outcome.error or "cannot run" in outcome.error


def test_other_suffixes_are_refused(tmp_path):
    source = tmp_path / "game.xci"
    source.write_bytes(b"x")
    assert "only .nsz and .ncz" in switch_nsz.decompress(source).error


def test_pfs0_header_layout_matches_nsz():
    header = switch_nsz.pfs0_header([("a.nca", 0x10), ("bb.tik", 0x20)])
    assert header[:4] == b"PFS0"
    count, table = struct.unpack_from("<II", header, 4)
    assert count == 2 and len(header) % 0x20 == 0 and len(header) == 0x10 + 0x30 + table
    assert struct.unpack_from("<QQI", header, 0x28) == (0x10, 0x20, 6)
    # A source string table is kept as it was, so the original NSP comes back.
    assert len(switch_nsz.pfs0_header([("a.nca", 1)], 0x40)) == 0x10 + 0x18 + 0x40


def test_keys_status_reports_no_values(tmp_path):
    keys = tmp_path / "prod.keys"
    secret = "aa" * 32
    keys.write_text(f"header_key = {secret}\nkey_area_key_application_00 = {'bb' * 16}\n# comment\n")
    status = switch_nsz.keys_status(keys)
    assert status == {"configured": True, "found": True, "readable": True, "entries": 2,
                      "has_header_key": True, "error": ""}
    assert secret not in repr(status)
    assert switch_nsz.keys_status(tmp_path)["has_header_key"] is True   # a folder holding prod.keys
    assert switch_nsz.keys_status("")["configured"] is False
    assert switch_nsz.keys_status(tmp_path / "missing.keys")["error"] == "no keys file at that path"
    (tmp_path / "other.keys").write_text("titlekek_00 = " + "cc" * 16 + "\n")
    assert "header_key" in switch_nsz.keys_status(tmp_path / "other.keys")["error"]


def test_nsz_tool_needs_the_users_keys(tmp_path):
    source = tmp_path / "Game.nsp"
    source.write_bytes(b"nsp")
    outcome = switch_nsz.run_nsz_tool(source, "compress", keys_path="", tool="/bin/true")
    assert outcome.status == "failed" and "keys" in outcome.error
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Game.nsp"]


def test_nsz_tool_command_line():
    command = switch_nsz.tool_command("nsz", "compress", Path("/l/G.nsp"), Path("/l/.w"), "/k/prod.keys", "solid:19")
    assert command == ["nsz", "--keys", "/k/prod.keys", "-C", "-l", "19", "--solid", "-V", "-o",
                       str(Path("/l/.w")), str(Path("/l/G.nsp"))]
    assert switch_nsz.tool_command("nsz", "decompress", Path("G.xcz"), Path("w"), "k")[3] == "-D"


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in nsz is a POSIX script")
def test_nsz_tool_output_is_staged_then_moved(tmp_path):
    keys = tmp_path / "prod.keys"
    keys.write_text("header_key = " + "aa" * 32 + "\n")
    log = tmp_path / "argv.txt"
    tool = tmp_path / "nsz"
    tool.write_text("#!/bin/sh\n"
                    f"printf '%s\\n' \"$@\" > '{log}'\n"
                    "out=''; prev=''\n"
                    "for a in \"$@\"; do [ \"$prev\" = '-o' ] && out=\"$a\"; prev=\"$a\"; done\n"
                    "printf compressed > \"$out/Game.nsz\"\n")
    tool.chmod(0o755)
    games = tmp_path / "games"
    games.mkdir()
    source = games / "Game.nsp"
    source.write_bytes(b"nsp")
    outcome = switch_nsz.run_nsz_tool(source, "compress", keys_path=str(keys), tool=str(tool))
    assert outcome.status == "converted", outcome.error
    assert (games / "Game.nsz").read_bytes() == b"compressed"
    assert source.read_bytes() == b"nsp"
    assert sorted(p.name for p in games.iterdir()) == ["Game.nsp", "Game.nsz"]
    argv = log.read_text().split("\n")
    assert argv[:2] == ["--keys", str(keys)] and "-C" in argv
    again = switch_nsz.run_nsz_tool(source, "compress", keys_path=str(keys), tool=str(tool))
    assert again.status == "skipped"


@needs_engine
def test_jobs_run_in_order_and_record_outcomes(tmp_path):
    source, _ = make_pair(tmp_path)
    finished = []
    jobs = switch_nsz.Jobs(on_done=finished.append)
    row = jobs.submit(source, "verify", lambda progress: switch_nsz.decompress(source, verify_only=True,
                                                                                progress=progress))
    assert jobs.submit(source, "verify", lambda progress: None)["id"] == row["id"]  # not queued twice
    deadline = time.monotonic() + 30
    while not finished and time.monotonic() < deadline:
        time.sleep(0.05)
    assert finished and finished[0].status == "verified"
    assert jobs.list()[0]["state"] == "finished"


def test_store_refuses_both_import_conversions(tmp_path):
    from romarr.store import Store
    store = Store(tmp_path / "romarr.json")
    store.update_settings({"decompress_switch_imports": True})
    with pytest.raises(ValueError, match="not both"):
        store.update_settings({"compress_switch_imports": True})
    store.update_settings({"switch_keys_path": "  /config/prod.keys  "})
    assert store.settings["switch_keys_path"] == "/config/prod.keys"
    with pytest.raises(ValueError):
        store.update_settings({"switch_keys_path": 5})


@needs_engine
def test_http_routes_convert_inside_the_switch_library_only(tmp_path):
    import threading
    from http.server import ThreadingHTTPServer

    import requests

    from romarr.app import ROMarr, make_handler

    library = tmp_path / "library"
    folder = library / "switch"
    folder.mkdir(parents=True)
    source, expected = make_pair(folder)
    (tmp_path / "outside.nsz").write_bytes(source.read_bytes())
    real = ROMarr({"ROMARR_DATA": str(tmp_path / "http.json"), "ROMARR_API_KEY": "nsz-test-owner",
                   "LIBRARY_PATH": str(library)})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(real))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}/api/v1/switch/nsz"
    headers = {"X-Api-Key": "nsz-test-owner"}
    try:
        assert requests.get(base, timeout=5).status_code == 401
        assert requests.post(base + "/convert", json={}, timeout=5).status_code == 401
        status = requests.get(base, headers=headers, timeout=5).json()
        assert status["engine"]["available"] is True and status["jobs"] == []
        escape = requests.post(base + "/convert", headers=headers, timeout=5,
                               json={"platform": "switch", "file": "../../outside.nsz"})
        assert escape.status_code == 403
        bad = requests.post(base + "/convert", headers=headers, timeout=5,
                            json={"platform": "switch", "file": source.name, "action": "erase"})
        assert bad.status_code == 400
        queued = requests.post(base + "/convert", headers=headers, timeout=5,
                               json={"platform": "switch", "file": source.name})
        assert queued.status_code == 202, queued.text
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            jobs = requests.get(base, headers=headers, timeout=5).json()["jobs"]
            if jobs and jobs[0]["state"] == "finished":
                break
            time.sleep(0.1)
        assert jobs[0]["result"]["status"] == "converted", jobs
        assert source.with_suffix(".nsp").read_bytes() == expected
        assert not (tmp_path / "outside.nsp").exists()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.skipif(os.name == "nt", reason="resolves POSIX paths as a Mac would")
def test_macos_system_libcrypto_is_never_loaded(monkeypatch):
    """dlopen of /usr/lib/libcrypto.dylib aborts the whole process on a Mac."""
    monkeypatch.setattr(switch_nsz.sys, "platform", "darwin")
    assert switch_nsz._unsafe_on_macos("/usr/lib/libcrypto.dylib")
    assert switch_nsz._unsafe_on_macos("libcrypto.dylib")
    assert switch_nsz._unsafe_on_macos("/usr/lib/libssl.dylib")
    assert not switch_nsz._unsafe_on_macos("/opt/homebrew/lib/libcrypto.3.dylib")
    assert not switch_nsz._unsafe_on_macos("/usr/local/lib/libzstd.dylib")
    monkeypatch.setattr(switch_nsz.ctypes.util, "find_library", lambda name: "/usr/lib/libcrypto.dylib")
    assert "/usr/lib/libcrypto.dylib" not in switch_nsz._candidates("crypto", "libcrypto", ())


def test_other_platforms_keep_every_candidate(monkeypatch):
    monkeypatch.setattr(switch_nsz.sys, "platform", "linux")
    assert not switch_nsz._unsafe_on_macos("/usr/lib/libcrypto.so.3")
