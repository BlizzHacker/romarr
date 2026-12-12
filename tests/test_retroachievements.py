"""Synthetic local media plus optional reference parity for RetroAchievements."""
import ctypes
import hashlib
import io
import json
import os
import struct
from urllib.parse import parse_qs, urlsplit

import pytest

from romarr import retroachievements as ra


def _md5(data):
    """RetroAchievements content identifiers are MD5, not security hashes."""
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _record(name, sector, size, directory=False):
    """Create an ISO9660 directory record with both endian representations."""
    row = bytearray(33 + len(name) + (len(name) % 2 == 0))
    row[0] = len(row)
    row[2:10] = struct.pack("<I", sector) + struct.pack(">I", sector)
    row[10:18] = struct.pack("<I", size) + struct.pack(">I", size)
    row[25] = 2 if directory else 0
    row[28:32] = b"\x01\x00\x00\x01"
    row[32] = len(name)
    row[33:33 + len(name)] = name
    return row


def _iso(fallback=False):
    """Minimal PS1 disc with a two-sector executable and a normal root directory."""
    image = [bytearray(2048) for _ in range(28)]
    pvd = image[16]
    pvd[:7] = b"\x01CD001\x01"
    pvd[128:132] = b"\x00\x08\x08\x00"
    root = _record(b"\x00", 20, 2048, True)
    pvd[156:156 + len(root)] = root
    image[17][:7] = b"\xffCD001\x01"
    name = b"PSX.EXE" if fallback else b"SLUS_123.45"
    exe = image[22] + image[23]
    exe[:8] = b"PS-X EXE"
    exe[28:32] = struct.pack("<I", 2048)
    exe[2048:] = b"Z" * 2048
    image[22][:], image[23][:] = exe[:2048], exe[2048:]
    entries = root + _record(b"\x01", 20, 2048, True)
    if not fallback:
        cnf = b"BOOT = cdrom:\\" + name + b";1\r\n"
        entries += _record(b"SYSTEM.CNF;1", 21, len(cnf))
        image[21][:len(cnf)] = cnf
    entries += _record(name + b";1", 22, len(exe))
    image[20][:len(entries)] = entries
    return image, _md5(name + exe)


def _official(path, system):
    """Call the optional compiled reference when supplied by the verifier."""
    shared = os.environ.get("ROMARR_TEST_RCHEEVOS")
    if not shared:
        pytest.skip("optional pinned rcheevos reference is not installed")
    lib = ctypes.CDLL(shared)
    lib.rc_hash_init_default_cdreader()
    fn = lib.rc_hash_generate_from_file
    fn.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p]
    out = ctypes.create_string_buffer(33)
    assert fn(out, system, os.fsencode(path)) == 1
    return out.value.decode("ascii")


def test_snes_header(tmp_path):
    """The 512-byte copier header is ignored; ROM payload changes are detected."""
    data = b"ab" * 4096
    normal, copier = tmp_path / "clean.sfc", tmp_path / "copier.smc"
    normal.write_bytes(data)
    copier.write_bytes(b"x" * 512 + data)
    assert ra.rom_hash(normal, "snes", tmp_path) == _md5(data)
    assert ra.rom_hash(copier, "snes", tmp_path) == _md5(data)


@pytest.mark.parametrize("fallback", [False, True])
def test_ps1_iso(tmp_path, fallback):
    """The primary executable and filename determine the hash, not the whole disc."""
    blocks, expected = _iso(fallback)
    iso = tmp_path / "game.iso"
    iso.write_bytes(b"".join(blocks))
    assert ra.rom_hash(iso, "psx", tmp_path) == expected
    blocks[26][3] = 41
    iso.write_bytes(b"".join(blocks))
    assert ra.rom_hash(iso, "psx", tmp_path) == expected


def _cue(tmp_path):
    """Generate a first MODE2 track in a raw CUE/BIN with valid sector headers."""
    blocks, expected = _iso()
    image = tmp_path / "Game Disc.bin"
    sync = b"\0" + b"\xff" * 10 + b"\0"
    image.write_bytes(b"".join(sync + bytes((0, 2, ((i // 10) << 4) | (i % 10), 2)) + b"\0" * 8
                               + block + b"\0" * 280 for i, block in enumerate(blocks)))
    cue = tmp_path / "game.cue"
    cue.write_text('FILE "Game Disc.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
    return cue, expected


def test_ps1_cue_and_escape(tmp_path):
    """CUE/BIN matches equivalent ISO; an escaping track cannot be read."""
    cue, expected = _cue(tmp_path)
    assert ra.rom_hash(cue, "psx", tmp_path) == expected
    cue.write_text('FILE "../outside.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
    assert ra.rom_hash(cue, "psx", tmp_path) is None


@pytest.mark.parametrize("format", ["snes", "iso", "cue"])
def test_optional_official_reference(tmp_path, format):
    """Compare the Python hash with trusted upstream for each fixture format."""
    if format == "snes":
        path = tmp_path / "headered.smc"
        path.write_bytes(b"x" * 512 + b"test" * 2048)
        platform = "snes"
    elif format == "iso":
        path = tmp_path / "disc.iso"
        path.write_bytes(b"".join(_iso()[0]))
        platform = "psx"
    else:
        path, _ = _cue(tmp_path)
        platform = "psx"
    assert ra.rom_hash(path, platform, tmp_path) == _official(path, ra.SYSTEMS[platform])


def test_catalogue_cached_and_no_rom_sent(monkeypatch):
    """Only the key and console options leave the application; exact hits are cached."""
    calls = []
    digest = "a" * 32

    class Response(io.BytesIO):
        """Mock the official bounded JSON response."""
        status = 200
        read1 = io.BytesIO.read

    class Connection:
        """Capture only the fixed origin and catalogue query."""
        def __init__(self, host, timeout):
            assert host == "retroachievements.org" and timeout == 3

        def request(self, method, target, **kwargs):
            calls.append((method, target))

        def getresponse(self):
            return Response(json.dumps([{"ID": 11, "ConsoleID": 3, "NumAchievements": 7,
                                         "Hashes": [digest.upper()]}]).encode())

        def close(self):
            pass

    monkeypatch.setattr(ra.http.client, "HTTPSConnection", Connection)
    cat = ra.Catalogue()
    assert cat.check("snes", "operator-key", digest) == {
        "status": "available", "game_id": 11, "achievements": 7}
    assert cat.check("snes", "operator-key", "b" * 32) == {"status": "no_match"}
    assert len(calls) == 1
    method, target = calls[0]
    uri = urlsplit(target)
    assert method == "GET" and uri.path == "/API/API_GetGameList.php"
    assert parse_qs(uri.query) == {"y": ["operator-key"], "i": ["3"], "f": ["1"], "h": ["1"]}


def test_key_bearing_error_is_not_returned(monkeypatch):
    """Rate-limit failures and never echo an exception's credential-bearing URL."""
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise OSError("https://example.org/?y=private-key")

    monkeypatch.setattr(ra.http.client, "HTTPSConnection", fail)
    cat = ra.Catalogue()
    for _ in range(2):
        assert cat.check("snes", "private-key", "0" * 32) == {"status": "unavailable"}
    assert len(calls) == 1


def test_exact_library_row_via_authenticated_http(tmp_path, monkeypatch):
    """An anonymous client and an ambiguous game reference cannot hash local media."""
    import threading
    from http.server import ThreadingHTTPServer

    import requests

    from romarr.app import ROMarr, make_handler
    from romarr.libraries import Game

    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    media = tmp_path / "media"
    media.mkdir()
    game = media / "fixture.sfc"
    data = b"AB" * 4096
    game.write_bytes(data)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "config.json"),
                      "ROMARR_API_KEY": "romarr-http-check",
                      "ROMARR_RETROACHIEVEMENTS_API_KEY": "never-return-this-key",
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(media)})
    library_id = str(service.game_libraries[0][0]["id"])
    row = Game(id="42", name="Fixture", platform_slug="snes",
               local_path=str(game), library_id=library_id)
    service._library_cache = ([row], 0, "")
    observed = []

    def catalogue(_self, platform, key, digest):
        observed.append((platform, key, digest))
        return {"status": "available", "game_id": 72, "achievements": 4}

    monkeypatch.setattr(ra.Catalogue, "check", catalogue)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = f"http://127.0.0.1:{server.server_port}"
    path = root + "/api/v1/game/retroachievements"
    params = {"platform": "snes", "id": "42", "library_id": library_id}
    headers = {"X-Api-Key": "romarr-http-check"}
    try:
        assert requests.get(path, params=params, timeout=2).status_code == 401
        found = requests.get(path, params=params, headers=headers, timeout=2)
        assert found.json() == {"status": "available", "game_id": 72, "achievements": 4}
        assert obtained_key_not_in(found.text)
        detail = requests.get(root + "/api/v1/game/detail", params=params,
                              headers=headers, timeout=2)
        assert detail.json()["retroachievements_check"] is True
        assert obtained_key_not_in(detail.text)
        assert observed == [("snes", "never-return-this-key", _md5(data))]
        service._library_cache = ([row, row], 0, "")
        assert requests.get(path, params=params, headers=headers, timeout=2).json() == {
            "status": "unavailable"}
        assert len(observed) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def obtained_key_not_in(value):
    """Confirm a fake credential is never serialized to the caller."""
    return "never-return-this-key" not in value
