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


def test_content_hash_matches_file_hash_for_patched_bytes(tmp_path):
    """Bytes in memory hash like the same file, so a patch can be checked before writing."""
    data = b"cd" * 4096
    for raw, name in ((data, "clean.sfc"), (b"x" * 512 + data, "copier.SMC")):
        (tmp_path / name).write_bytes(raw)
        assert ra.content_hash(raw, "snes", name) == ra.rom_hash(tmp_path / name, "snes", tmp_path)
        assert ra.content_hash(raw, "snes", name) == _md5(data)
    assert ra.content_hash(data, "snes", "game.zip") is None
    assert ra.content_hash(data, "nes", "game.sfc") is None
    assert ra.content_hash(data, "psx", "game.bin") is None
    assert ra.content_hash(b"x" * 512, "snes", "header-only.sfc") is None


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


def _fake_api(monkeypatch, hashes_payload, calls):
    """Serve the console catalogue and one set's hash list by path."""
    catalogue = [{"ID": 273, "ConsoleID": 3, "NumAchievements": 30, "Title": "Alien 3",
                  "Hashes": ["09120ba8c0052997481117683b4e70db", "7f027688341eb52b84c613d452781f2d",
                             "0f10ec520fbdbb009f97333b59ff8d49"]},
                 {"ID": 900, "ConsoleID": 3, "NumAchievements": 0, "Title": "Empty Set",
                  "Hashes": ["f" * 32]},
                 {"ID": 2374, "ConsoleID": 3, "NumAchievements": 38,
                  "Title": "The Legend of Zelda: A Link to the Past", "Hashes": ["e" * 32]},
                 {"ID": 18280, "ConsoleID": 3, "NumAchievements": 5, "Title": "Alien 3 [Subset - Rare Drops]",
                  "Hashes": ["d" * 32]},
                 {"ID": 17944, "ConsoleID": 3, "NumAchievements": 9, "Title": "~Hack~ Mana Quest+",
                  "Hashes": ["c" * 32]}]

    class Response(io.BytesIO):
        status = 200
        read1 = io.BytesIO.read

    class Connection:
        def __init__(self, host, timeout):
            assert host == "retroachievements.org" and timeout == 3

        def request(self, method, target, **kwargs):
            self.path = urlsplit(target).path
            calls.append((method, target))

        def getresponse(self):
            if self.path == "/API/API_GetGameList.php":
                return Response(json.dumps(catalogue).encode())
            if isinstance(hashes_payload, Exception):
                raise hashes_payload
            return Response(json.dumps(hashes_payload).encode())

        def close(self):
            pass

    monkeypatch.setattr(ra.http.client, "HTTPSConnection", Connection)


ALIEN_HASHES = {"Results": [
    {"Name": "Alien 3 (USA) (Es) (v1.0) (MMM).sfc", "MD5": "7F027688341EB52B84C613D452781F2D",
     "Labels": ["nointro", "rapatches"],
     "PatchUrl": "https://github.com/RetroAchievements/RAPatches/raw/main/SNES/Translation/Spanish/273-Alien3.zip"},
    {"Name": "Alien 3 (Europe).sfc", "MD5": "0f10ec520fbdbb009f97333b59ff8d49", "Labels": ["nointro"],
     "PatchUrl": None},
    {"Name": "Alien 3 (Japan) (En) (Fan).sfc", "MD5": "1" * 32, "Labels": ["Bad Label!"],
     "PatchUrl": "javascript:alert(1)"},
    {"Name": "Alien 3 (USA).sfc", "MD5": "09120ba8c0052997481117683b4e70db", "Labels": ["nointro"],
     "PatchUrl": None},
    {"Name": "[MSU-1] Alien 3 (USA) (Conn & PepilloPev).sfc", "MD5": "69b9d3dd018e52f17f10aa92b7c2fc51",
     "Labels": ["nointro", "msu1"], "PatchUrl": None},
    {"Name": "Not a hash.sfc", "MD5": "xyz", "Labels": []},
    {"Name": "Duplicate.sfc", "MD5": "1" * 32, "Labels": []},
]}


def test_release_list_puts_explicit_english_first_and_is_cached(monkeypatch):
    calls = []
    _fake_api(monkeypatch, ALIEN_HASHES, calls)
    cat = ra.Catalogue()
    got = cat.releases("snes", "operator-key", 273)
    assert got["status"] == "available" and got["game_id"] == 273 and got["title"] == "Alien 3"
    assert [(r["name"], r["english"]) for r in got["releases"]] == [
        ("Alien 3 (Japan) (En) (Fan).sfc", "explicit"),
        ("Alien 3 (Europe).sfc", "region"),
        ("Alien 3 (USA).sfc", "region"),
        ("[MSU-1] Alien 3 (USA) (Conn & PepilloPev).sfc", "region"),
        ("Alien 3 (USA) (Es) (v1.0) (MMM).sfc", ""),
    ], "explicit English, then English regions (tagged hacks last), then other languages; "\
       "malformed and duplicate rows dropped"
    spanish = got["releases"][4]
    assert spanish["hash"] == "7f027688341eb52b84c613d452781f2d", "hashes are normalized to lowercase"
    assert spanish["patch_url"].startswith("https://github.com/RetroAchievements/RAPatches/")
    fan = got["releases"][0]
    assert fan["patch_url"] == "" and fan["labels"] == [], "unsafe links and labels are dropped"
    got["releases"].clear()
    assert len(cat.releases("snes", "operator-key", 273)["releases"]) == 5, "callers cannot change the cache"
    paths = [urlsplit(target) for _, target in calls]
    assert [uri.path for uri in paths] == ["/API/API_GetGameList.php", "/API/API_GetGameHashes.php"]
    assert parse_qs(paths[1].query) == {"y": ["operator-key"], "i": ["273"]}, "only the set ID is sent"


def test_release_list_needs_a_set_with_achievements(monkeypatch):
    calls = []
    _fake_api(monkeypatch, ALIEN_HASHES, calls)
    cat = ra.Catalogue()
    for game in (900, 12345):
        assert cat.releases("snes", "operator-key", game) == {"status": "no_match"}
    assert all("GetGameHashes" not in target for _, target in calls), "unknown sets are never queried"


def test_release_list_failure_is_unavailable_backs_off_and_hides_the_key(monkeypatch):
    calls = []
    _fake_api(monkeypatch, OSError("https://retroachievements.org/?y=private-key"), calls)
    cat = ra.Catalogue()
    for _ in range(2):
        assert cat.releases("snes", "private-key", 273) == {"status": "unavailable"}
    assert sum("GetGameHashes" in target for _, target in calls) == 1, "a failure waits before retrying"


def test_sets_are_suggested_by_title_only(monkeypatch):
    _fake_api(monkeypatch, ALIEN_HASHES, [])
    cat = ra.Catalogue()
    assert cat.games_named("snes", "k", "Alien 3 (USA) (Rev 1).sfc") == {
        "status": "available", "games": [{"game_id": 273, "title": "Alien 3"}]}
    assert cat.games_named("snes", "k", "Legend of Zelda, The - A Link to the Past (USA).sfc")["games"] == [
        {"game_id": 2374, "title": "The Legend of Zelda: A Link to the Past"}], "No-Intro article order"
    for name in ("Alien 3 Redux (USA).sfc", "Empty Set (USA).sfc", "(USA).sfc"):
        assert cat.games_named("snes", "k", name) == {"status": "no_match"}, name
    assert cat.games_named("snes", "k", "Mana Quest (USA).sfc")["games"] == [
        {"game_id": 17944, "title": "~Hack~ Mana Quest+"}], "a tagged set is offered when no main set matches"


@pytest.mark.parametrize("value,expected", [
    ("2374", 2374), (" https://retroachievements.org/game/2374 ", 2374),
    ("https://www.retroachievements.org/game/273/hashes", 273),
    ("https://example.org/game/2374", None), ("0", None), ("12a", None), ("", None),
])
def test_game_reference(value, expected):
    assert ra.game_reference(value) == expected


def test_release_endpoint_via_authenticated_http(tmp_path, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer

    import requests

    from romarr.app import ROMarr, make_handler

    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    observed = []

    def releases(_self, platform, key, game_id):
        observed.append(("releases", platform, key, game_id))
        return {"status": "available", "game_id": game_id, "title": "Alien 3", "releases": []}

    def games_named(_self, platform, key, name):
        observed.append(("named", platform, key, name))
        return {"status": "no_match"}

    monkeypatch.setattr(ra.Catalogue, "releases", releases)
    monkeypatch.setattr(ra.Catalogue, "games_named", games_named)
    services = {}
    for label, extra in (("keyed", {"ROMARR_RETROACHIEVEMENTS_API_KEY": "never-return-this-key"}), ("plain", {})):
        services[label] = ROMarr({"ROMARR_DATA": str(tmp_path / f"{label}.json"), "ROMARR_API_KEY": "romarr-http-check",
                                  "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(tmp_path), **extra})
    servers = {label: ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc)) for label, svc in services.items()}
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in servers.values()]
    for thread in threads:
        thread.start()
    url = {label: f"http://127.0.0.1:{s.server_port}/api/v1/retroachievements/releases" for label, s in servers.items()}
    headers = {"X-Api-Key": "romarr-http-check"}

    def ask(label, **params):
        response = requests.get(url[label], params=params, headers=headers, timeout=2)
        assert obtained_key_not_in(response.text)
        return response.json()

    try:
        assert requests.get(url["keyed"], params={"platform": "snes", "game": "273"}, timeout=2).status_code == 401
        assert ask("keyed", platform="snes", game="https://retroachievements.org/game/273")["title"] == "Alien 3"
        assert ask("keyed", platform="snes", name="Alien 3 (USA).sfc") == {"status": "no_match"}
        assert ask("keyed", platform="snes", game="https://example.org/game/273") == {"status": "invalid"}
        assert ask("keyed", platform="snes") == {"status": "invalid"}
        assert ask("keyed", platform="n64", game="273") == {"status": "unsupported"}
        assert ask("plain", platform="snes", game="273") == {"status": "disabled"}
        assert observed == [("releases", "snes", "never-return-this-key", 273),
                            ("named", "snes", "never-return-this-key", "Alien 3 (USA).sfc")]
    finally:
        for server in servers.values():
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=2)


def test_the_release_picker_sets_names_as_text():
    from romarr.ui import JS
    start = JS.index("async function raChooseRelease(")
    body = JS[start:JS.index("function gamePatchCard(", start)]
    assert "innerHTML" not in body, "release names come from RetroAchievements"
    assert "new Option(release.name+tag,release.hash)" in body
    assert "input.value=release?release.hash:''" in body, "choosing a release only fills the field"
    assert JS.count("raChooseRelease(") == 3, "the game page and Manual Import share the picker"


def test_patch_link_is_found_by_the_supported_hash(monkeypatch):
    _fake_api(monkeypatch, ALIEN_HASHES, [])
    cat = ra.Catalogue()
    found = cat.patch_for("snes", "k", "7f027688341eb52b84c613d452781f2d")
    assert found["status"] == "available" and found["game_id"] == 273
    assert found["url"].startswith("https://github.com/RetroAchievements/RAPatches/raw/")
    assert cat.patch_for("snes", "k", "0f10ec520fbdbb009f97333b59ff8d49")["status"] == "no_patch", \
        "a retail release has no patch"
    assert cat.patch_for("snes", "k", "c" * 32) == {"status": "no_match"}


@pytest.mark.parametrize("url,allowed", [
    ("https://github.com/RetroAchievements/RAPatches/raw/main/SNES/x.zip", True),
    ("https://raw.githubusercontent.com/RetroAchievements/RAPatches/main/SNES/x.zip", True),
    ("https://github.com/RetroAchievements/RAPatches/blob/main/SNES/x.zip", False),
    ("http://github.com/RetroAchievements/RAPatches/raw/main/x.zip", False),
    ("https://github.com:8443/RetroAchievements/RAPatches/raw/main/x.zip", False),
    ("https://user@github.com/RetroAchievements/RAPatches/raw/main/x.zip", False),
    ("https://example.org/RetroAchievements/RAPatches/raw/main/x.zip", False),
    ("https://github.com/RetroAchievements/RAPatches/raw/../../evil/x.zip", False),
    ("https://github.com/RetroAchievements/RAPatches/raw/%2e%2e/x.zip", False),
    ("", False),
])
def test_patch_links_stay_in_the_patch_repository(url, allowed):
    assert ra.patch_source(url) is allowed


def _patch_server(monkeypatch, routes, calls):
    """Serve fixed responses per (host, path); a tuple of (status, headers, body)."""
    class Response(io.BytesIO):
        def __init__(self, status, headers, body):
            super().__init__(body)
            self.status, self._headers = status, headers

        read1 = io.BytesIO.read

        def isclosed(self):
            return self.closed

        def getheader(self, name):
            return self._headers.get(name)

    class Connection:
        def __init__(self, host, timeout):
            self.host = host

        def request(self, method, target, **kwargs):
            self.target = target
            calls.append((self.host, target))

        def getresponse(self):
            return Response(*routes[(self.host, self.target)])

        def close(self):
            pass

    monkeypatch.setattr(ra.http.client, "HTTPSConnection", Connection)


def _zip(members):
    buffer = io.BytesIO()
    import zipfile
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


LINK = "https://github.com/RetroAchievements/RAPatches/raw/main/SNES/Translation/English/1-Game-English.zip"
RAW = ("raw.githubusercontent.com", "/RetroAchievements/RAPatches/main/SNES/Translation/English/1-Game-English.zip")


def test_patch_download_follows_one_redirect_and_returns_only_patches(monkeypatch):
    calls = []
    archive = _zip([("readme.txt", b"thanks"), ("Game (En).bps", b"BPS1one"),
                    ("extra/Game (En) (Alt).IPS", b"PATCHtwo"), ("nested.zip", b"PK")])
    _patch_server(monkeypatch, {
        ("github.com", urlsplit(LINK).path): (302, {"Location": "https://" + RAW[0] + RAW[1]}, b""),
        RAW: (200, {}, archive)}, calls)
    assert ra.fetch_patches(LINK, {".ips", ".bps", ".ups"}, 1024) == [
        ("Game (En).bps", b"BPS1one"), ("Game (En) (Alt).IPS", b"PATCHtwo")]
    assert calls == [("github.com", urlsplit(LINK).path), RAW]


def test_patch_download_refuses_links_and_redirects_outside_the_repository(monkeypatch):
    calls = []
    _patch_server(monkeypatch, {
        ("github.com", urlsplit(LINK).path): (302, {"Location": "https://example.org/x.zip"}, b"")}, calls)
    with pytest.raises(ValueError):
        ra.fetch_patches(LINK, {".bps"}, 1024)
    assert calls == [("github.com", urlsplit(LINK).path)], "the outside redirect is never requested"
    with pytest.raises(ValueError):
        ra.fetch_patches("https://example.org/RetroAchievements/RAPatches/raw/x.zip", {".bps"}, 1024)
    assert len(calls) == 1, "an outside link is never requested"


def test_patch_download_is_bounded(monkeypatch):
    archive = _zip([("Game.bps", b"B" * 2048), ("Small.bps", b"BPS1")])
    _patch_server(monkeypatch, {RAW: (200, {}, archive)}, [])
    raw_link = "https://" + RAW[0] + RAW[1]
    assert ra.fetch_patches(raw_link, {".bps"}, 1024) == [("Small.bps", b"BPS1")], "oversized members skipped"
    monkeypatch.setattr(ra, "PATCH_DOWNLOAD_LIMIT", 100)
    with pytest.raises(ValueError, match="size budget"):
        ra.fetch_patches(raw_link, {".bps"}, 1024)


def test_the_patch_deadline_covers_redirects_and_the_last_read(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(ra.time, "monotonic", lambda: now[0])
    _patch_server(monkeypatch, {
        ("github.com", urlsplit(LINK).path): (302, {"Location": "https://" + RAW[0] + RAW[1]}, b""),
        RAW: (200, {}, _zip([("Game.bps", b"BPS1")]))}, [])
    real, waits = ra.http.client.HTTPSConnection, []

    def slow(host, timeout):
        waits.append(timeout)
        now[0] += 29 if host == "github.com" else 0
        return real(host, timeout)

    monkeypatch.setattr(ra.http.client, "HTTPSConnection", slow)
    assert ra.fetch_patches(LINK, {".bps"}, 1024) == [("Game.bps", b"BPS1")]
    assert waits[0] == 10 and waits[1] <= 1, "the redirect gets only the second that is left"
    now[0] = 0
    monkeypatch.setattr(ra.http.client, "HTTPSConnection",
                        lambda host, timeout: (now.__setitem__(0, now[0] + 31), real(host, timeout))[1])
    with pytest.raises(ValueError, match="time budget"):
        ra.fetch_patches(LINK, {".bps"}, 1024)


def test_a_body_that_ends_after_the_deadline_is_refused(monkeypatch):
    import types
    now = [0.0]
    monkeypatch.setattr(ra.time, "monotonic", lambda: now[0])
    _patch_server(monkeypatch, {RAW: (200, {}, b"BPS1data")}, [])
    fake = ra.http.client.HTTPSConnection

    def late(self, size=-1):
        chunk = io.BytesIO.read(self, size)
        if not chunk:
            now[0] += 31  # the end of the body arrives late
        return chunk

    class Slow(fake):
        def getresponse(self):
            response = super().getresponse()
            response.read1 = types.MethodType(late, response)
            return response

    monkeypatch.setattr(ra.http.client, "HTTPSConnection", Slow)
    with pytest.raises(ValueError, match="time budget"):
        ra.fetch_patches("https://" + RAW[0] + RAW[1], {".bps"}, 1024)


def test_a_corrupt_member_does_not_hide_the_next_patch(monkeypatch):
    archive = bytearray(_zip([("Bad.bps", b"B" * 4096), ("Good.bps", b"BPS1good")]))
    start = archive.index(b"Bad.bps") + len("Bad.bps")
    archive[start:start + 8] = b"\xff" * 8
    _patch_server(monkeypatch, {RAW: (200, {}, bytes(archive))}, [])
    assert ra.fetch_patches("https://" + RAW[0] + RAW[1], {".bps"}, 8192) == [("Good.bps", b"BPS1good")]


@pytest.mark.parametrize("connection", ["close", "keep-alive"])
def test_a_real_response_that_closes_its_connection_downloads(monkeypatch, connection):
    """A length-delimited body read to its end closes the socket; the download still succeeds."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "8")
            self.send_header("Connection", connection)
            self.end_headers()
            self.wfile.write(b"BPS1data")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    plain = ra.http.client.HTTPConnection
    monkeypatch.setattr(ra.http.client, "HTTPSConnection",
                        lambda host, timeout: plain("127.0.0.1", server.server_port, timeout=timeout))
    try:
        path = "/RetroAchievements/RAPatches/main/SNES/Game.bps"
        assert ra.fetch_patches("https://raw.githubusercontent.com" + path, {".bps"}, 1024) == [("Game.bps", b"BPS1data")]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("slow", ["headers", "chunk trailer"])
def test_a_server_that_drips_bytes_is_cut_off_at_the_deadline(monkeypatch, slow):
    """Each byte arrives inside the socket timeout, so only the overall deadline can stop it."""
    import http.server
    import threading
    import time as clock

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            fast, drip = ((b"", b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 40) if slow == "headers" else
                          (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4\r\nBPS1\r\n0\r\n",
                           b"X-Trailer: " + b"a" * 40))
            try:
                self.wfile.write(fast)
                self.wfile.flush()
                for byte in drip:
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
                    clock.sleep(0.2)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    plain = ra.http.client.HTTPConnection
    monkeypatch.setattr(ra.http.client, "HTTPSConnection",
                        lambda host, timeout: plain("127.0.0.1", server.server_port, timeout=timeout))
    monkeypatch.setattr(ra, "PATCH_DEADLINE", 1)
    started = clock.monotonic()
    try:
        with pytest.raises(ValueError, match="time budget"):
            ra.fetch_patches("https://raw.githubusercontent.com/RetroAchievements/RAPatches/main/SNES/Game.bps",
                             {".bps"}, 1024)
        assert clock.monotonic() - started < 3, "stopped at the deadline, not when the server finished"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_a_direct_patch_link_is_one_patch(monkeypatch):
    path = "/RetroAchievements/RAPatches/main/SNES/Game.bps"
    _patch_server(monkeypatch, {("raw.githubusercontent.com", path): (200, {}, b"BPS1data")}, [])
    assert ra.fetch_patches("https://raw.githubusercontent.com" + path, {".bps"}, 1024) == [("Game.bps", b"BPS1data")]


def test_the_game_page_picker_fetches_the_patch():
    from romarr.ui import JS
    start = JS.index("async function raChooseRelease(")
    picker = JS[start:JS.index("function gamePatchCard(", start)]
    assert "if(options.fetch){" in picker and "}else if(options.patchNote){" in picker
    wiring = JS[JS.index("function wireGamePatches("):]
    assert "expected_retroachievements_hash:release.hash,fetch:true" in wiring, "the game page fetches"
    manual = JS[JS.index("RENDER.manualimport=async()=>{"):]
    manual = manual[manual.index("const raPick=row.querySelector('.mi-ra-pick');"):][:500]
    assert "fetch" not in manual, "Manual Import only explains; it has no base to patch"


def test_manual_import_explains_releases_made_with_a_patch():
    from romarr.ui import JS
    start = JS.index("async function raChooseRelease(")
    picker = JS[start:JS.index("function gamePatchCard(", start)]
    assert "if(options.patchNote){" in picker and "only matches a file that is already patched" in picker
    assert "+(release.patch_url?' · patch':'')" in picker, "patch-made releases are marked in the list"
    manual = JS[JS.index("RENDER.manualimport=async()=>{"):]
    assert "{patchNote:true}" in manual[manual.index("const raPick=row.querySelector('.mi-ra-pick');"):][:500]


def _row(name, patch="", english=None):
    return {"name": name, "hash": "0" * 32, "labels": [], "patch_url": patch,
            "english": ra.english(name) if english is None else english}


CRITERIA_ROWS = [
    _row("Game (Japan).sfc"),
    _row("Game (Japan) (En) (Fan).sfc", "https://github.com/RetroAchievements/RAPatches/raw/main/x.zip"),
    _row("Game (USA).sfc"),
    _row("Game (Europe) (En,Fr,De).sfc"),
    _row("[MSU-1] Game (USA).sfc", "https://github.com/RetroAchievements/RAPatches/raw/main/m.zip"),
    _row("Game (Japan) (Es) (Fan).sfc", "https://github.com/RetroAchievements/RAPatches/raw/main/es.zip"),
]


def test_criteria_rank_english_retail_first_by_default():
    kept, hidden = ra.rank_releases(CRITERIA_ROWS)
    assert [r["name"] for r in kept] == [
        "Game (Europe) (En,Fr,De).sfc",      # English retail, explicit tag
        "Game (USA).sfc",                    # English retail, from the region
        "Game (Japan) (En) (Fan).sfc",       # English patch
        "[MSU-1] Game (USA).sfc",            # tagged, last among English
        "Game (Japan).sfc",                  # other languages after English
        "Game (Japan) (Es) (Fan).sfc",
    ] and hidden == 0


def test_criteria_can_prefer_patches_and_hide_other_languages_and_tagged_releases():
    kept, hidden = ra.rank_releases(CRITERIA_ROWS, prefer="patch")
    assert [r["name"] for r in kept][:3] == [
        "Game (Japan) (En) (Fan).sfc", "Game (Europe) (En,Fr,De).sfc", "Game (USA).sfc"]
    kept, hidden = ra.rank_releases(CRITERIA_ROWS, other_languages=False, tagged=False)
    assert [r["name"] for r in kept] == [
        "Game (Europe) (En,Fr,De).sfc", "Game (USA).sfc", "Game (Japan) (En) (Fan).sfc"] and hidden == 3
    japanese_only = [CRITERIA_ROWS[0], CRITERIA_ROWS[1]]
    assert [r["name"] for r in ra.rank_releases(japanese_only)[0]] == [
        "Game (Japan) (En) (Fan).sfc", "Game (Japan).sfc"], "a community patch outranks a Japanese-only release"


def test_the_release_endpoint_applies_the_operator_criteria(tmp_path, monkeypatch):
    from romarr.app import ROMarr

    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _self, platform, key, game_id: {
        "status": "available", "game_id": game_id, "title": "Game", "releases": list(CRITERIA_ROWS)})
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k",
                      "ROMARR_RETROACHIEVEMENTS_API_KEY": "ra-key",
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(tmp_path)})
    got = service.retroachievements_releases("snes", game="1")
    assert got["releases"][0]["name"] == "Game (Europe) (En,Fr,De).sfc" and got["hidden"] == 0
    service.store.update_settings({"retroachievements_other_languages": False,
                                   "retroachievements_tagged_releases": False,
                                   "retroachievements_prefer": "patch"})
    got = service.retroachievements_releases("snes", game="1")
    assert [r["name"] for r in got["releases"]] == [
        "Game (Japan) (En) (Fan).sfc", "Game (Europe) (En,Fr,De).sfc", "Game (USA).sfc"]
    assert got["hidden"] == 3


@pytest.mark.parametrize("patch", [
    {"retroachievements_prefer": "newest"},
    {"retroachievements_other_languages": "yes"},
    {"retroachievements_tagged_releases": 1},
])
def test_criteria_settings_are_validated(tmp_path, patch):
    from romarr.app import ROMarr

    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k",
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(tmp_path)})
    with pytest.raises(ValueError):
        service.store.update_settings(patch)
    assert service.store.settings["retroachievements_prefer"] == "retail"


def test_criteria_are_on_the_media_management_page():
    from romarr.ui import JS
    media = JS[JS.index("RENDER.media=()=>settingsPage("):]
    media = media[:media.index("RENDER.", 10)]
    for key in ("retroachievements_other_languages", "retroachievements_prefer", "retroachievements_tagged_releases"):
        assert f"'{key}'" in media, key


# -- SNES ROMs inside zip archives ------------------------------------------------

def _zip_members(path, members, *, method=None):
    import zipfile
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED if method is None else method) as bundle:
        for name, data in members:
            bundle.writestr(name, data)
    return path


ZIP_ROM = bytes(range(256)) * 64


def test_a_zip_holding_one_snes_rom_hashes_like_the_loose_file(tmp_path):
    loose = tmp_path / "Game (USA).sfc"
    loose.write_bytes(ZIP_ROM)
    bundle = _zip_members(tmp_path / "Game (USA).zip", [("Game (USA).sfc", ZIP_ROM), ("readme.txt", b"hello")])
    assert ra.rom_hash(bundle, "snes", tmp_path) == ra.rom_hash(loose, "snes", tmp_path) == _md5(ZIP_ROM)


def test_a_zipped_rom_skips_a_copier_header_and_reads_stored_members(tmp_path):
    import zipfile
    headed = b"\0" * 512 + ZIP_ROM
    bundle = _zip_members(tmp_path / "Game.zip", [("Game.SMC", headed)], method=zipfile.ZIP_STORED)
    assert ra.rom_hash(bundle, "snes", tmp_path) == _md5(ZIP_ROM), "header skipped by the member's size"


@pytest.mark.parametrize("case", ["two roms", "no rom", "folder only", "corrupt", "outside root"])
def test_an_ambiguous_or_unreadable_zip_has_no_hash(tmp_path, case):
    root = tmp_path / "lib"
    root.mkdir()
    bundle = root / "Game.zip"
    if case == "two roms":
        _zip_members(bundle, [("Game (USA).sfc", ZIP_ROM), ("Game (USA) (Rev 1).sfc", ZIP_ROM[::-1])])
    elif case == "no rom":
        _zip_members(bundle, [("Game.txt", ZIP_ROM)])
    elif case == "folder only":
        _zip_members(bundle, [("Game.sfc/", b"")])
    elif case == "corrupt":
        bundle.write_bytes(b"PK\x03\x04 not really a zip")
    else:
        bundle = _zip_members(tmp_path / "Game.zip", [("Game.sfc", ZIP_ROM)])
    assert ra.rom_hash(bundle, "snes", root) is None, case


def test_an_encrypted_zip_member_has_no_hash(tmp_path):
    bundle = _zip_members(tmp_path / "Game.zip", [("Game.sfc", ZIP_ROM)])
    data = bytearray(bundle.read_bytes())
    # Set the "encrypted" flag (bit 0) on the local and central headers.
    for signature in (b"PK\x03\x04", b"PK\x01\x02"):
        at = data.find(signature)
        flag = at + (6 if signature == b"PK\x03\x04" else 8)
        data[flag] |= 1
    bundle.write_bytes(bytes(data))
    assert ra.rom_hash(bundle, "snes", tmp_path) is None


def test_an_oversized_zip_member_is_not_read(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "LIMIT", 4096)
    bundle = _zip_members(tmp_path / "Game.zip", [("Game.sfc", b"\1" * 8192)])
    assert ra.rom_hash(bundle, "snes", tmp_path) is None, "a member beyond the limit is refused, not truncated"


def test_zips_hash_only_for_snes_and_hashes_file_says_so(tmp_path):
    bundle = _zip_members(tmp_path / "Game.zip", [("Game.bin", ZIP_ROM)])
    assert ra.rom_hash(bundle, "psx", tmp_path) is None
    assert ra.hashes_file("snes", "Game (USA).zip") and ra.hashes_file("snes", "Game.SFC")
    assert not ra.hashes_file("snes", "Game.7z") and not ra.hashes_file("psx", "Game.zip")
    assert ra.hashes_loose("snes", "Game.sfc") and not ra.hashes_loose("snes", "Game.zip"), "loose stays loose"


def test_a_truncated_zip_member_has_no_hash(tmp_path, monkeypatch):
    import zipfile
    bundle = _zip_members(tmp_path / "Game.zip", [("Game.sfc", ZIP_ROM)])

    def ended_early(self, *args):
        raise EOFError("Compressed file ended before the end-of-stream marker was reached")

    monkeypatch.setattr(zipfile.ZipExtFile, "read", ended_early)
    assert ra.rom_hash(bundle, "snes", tmp_path) is None


def _row(name, english="region", patch_url=""):
    return {"name": name, "hash": _md5(name.encode()), "labels": [], "patch_url": patch_url, "english": english}


def test_equal_releases_prefer_the_owned_files_region():
    rows = [_row("Alien 3 (Europe)"), _row("Alien 3 (USA)")]
    assert [r["name"] for r in ra.rank_releases(rows)[0]] == ["Alien 3 (Europe)", "Alien 3 (USA)"], "by name"
    ranked, _ = ra.rank_releases(rows, owned="Alien 3 (USA) (Rev 1).zip")
    assert [r["name"] for r in ranked] == ["Alien 3 (USA)", "Alien 3 (Europe)"], "the owned region first"
    world, _ = ra.rank_releases([_row("Game (Europe)"), _row("Game (USA, Europe)")], owned="Game (USA).sfc")
    assert world[0]["name"] == "Game (USA, Europe)", "a shared region counts"


def test_the_region_only_breaks_ties():
    rows = [_row("Game (USA)", english=""), _row("Game (Europe) (En)", english="explicit"),
            _row("Game (Japan) (En) (Patch)", english="explicit", patch_url="https://example.org/p.zip")]
    ranked, _ = ra.rank_releases(rows, owned="Game (Japan).sfc")
    assert [r["name"] for r in ranked] == ["Game (Europe) (En)", "Game (Japan) (En) (Patch)", "Game (USA)"], \
        "English and retail-first still decide; the Japan region does not jump ahead"
