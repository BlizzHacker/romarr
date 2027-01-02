"""Copying whole games, emulators and BIOS between linked ROMarrs.

The use this was built for: a ROMarr on a Windows PC linked to the owner's
own ROMarr server, so a game on the server is copied (not downloaded again
from the internet), checked, filed into the PC's library and set up to play.
The same link works with a friend's ROMarr, under the friend's sharing rules.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import requests

from romarr.federation import Federation, Peer
from romarr.peer_emulators import bios_file, guess_slug, shared_entries
from romarr.peer_transfer import download_to, game_set, safe_relative

# -- what counts as one game ---------------------------------------------------

def test_a_disc_sheet_brings_its_tracks(tmp_path):
    root = tmp_path / "lib"
    disc = root / "ps1"
    disc.mkdir(parents=True)
    (disc / "Game (USA).cue").write_text(
        'FILE "Game (USA) (Track 1).bin" BINARY\nFILE "Game (USA) (Track 2).bin" BINARY\n')
    (disc / "Game (USA) (Track 1).bin").write_bytes(b"1" * 10)
    (disc / "Game (USA) (Track 2).bin").write_bytes(b"2" * 10)
    (disc / "Other.bin").write_bytes(b"x")
    folder, members = game_set(disc / "Game (USA).cue", root)
    assert folder == "Game (USA)"
    assert sorted(rel for rel, _ in members) == [
        "Game (USA) (Track 1).bin", "Game (USA) (Track 2).bin", "Game (USA).cue"]


def test_a_disc_with_a_missing_track_is_refused(tmp_path):
    (tmp_path / "Game.cue").write_text('FILE "Gone.bin" BINARY\n')
    with pytest.raises(ValueError):
        game_set(tmp_path / "Game.cue", tmp_path)


def test_a_game_folder_is_every_file_inside_it(tmp_path):
    game = tmp_path / "pc" / "Doom"
    (game / "data").mkdir(parents=True)
    (game / "doom.exe").write_bytes(b"MZ")
    (game / "data" / "doom.wad").write_bytes(b"IWAD")
    folder, members = game_set(game, tmp_path)
    assert folder == "Doom"
    assert sorted(rel for rel, _ in members) == ["data/doom.wad", "doom.exe"]


@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "a/../../b", "C:/x", "a\\b",
                                 "con.txt", "a/nul", "x?.bin", "dot.", "", "a//\x00"])
def test_a_path_from_the_other_side_cannot_leave_the_game(bad):
    with pytest.raises(ValueError):
        safe_relative(bad)


def test_an_ordinary_path_is_kept():
    assert str(safe_relative("data/Game (USA) [!].bin")) == "data/Game (USA) [!].bin"


# -- resuming a download ---------------------------------------------------------

class _Response:
    def __init__(self, status, body, headers, *, drop_after=None):
        self.status_code, self.body, self.headers = status, body, headers
        self.drop_after = drop_after

    def iter_content(self, chunk_size):
        for i in range(0, len(self.body), 4):
            if self.drop_after is not None and i >= self.drop_after:
                raise requests.ConnectionError("cable pulled")
            yield self.body[i:i + 4]

    def json(self):
        raise ValueError

    def close(self):
        pass


def test_a_dropped_download_resumes_from_where_it_stopped(tmp_path):
    data = bytes(range(64))
    calls = []

    def get(url, headers, **_):
        calls.append(dict(headers))
        if "Range" not in headers:
            return _Response(200, data, {"ETag": '"v1"', "Content-Length": "64"}, drop_after=24)
        start = int(headers["Range"].split("=")[1].rstrip("-"))
        assert headers["If-Range"] == '"v1"'
        return _Response(206, data[start:], {"ETag": '"v1"',
                                             "Content-Range": f"bytes {start}-63/64"})

    dest = tmp_path / "game.bin"
    download_to(get, ["http://lan", "http://wan"], "/f", {}, dest, 64, backoff=0)
    assert dest.read_bytes() == data
    assert calls[1]["Range"] == "bytes=24-"
    assert not (tmp_path / "game.bin.part").exists()


def test_a_file_that_changed_on_the_owner_starts_over(tmp_path):
    new = b"N" * 16
    (tmp_path / "game.bin.part").write_bytes(b"old!")
    (tmp_path / "game.bin.etag").write_text('"old"')

    def get(url, headers, **_):
        assert headers["If-Range"] == '"old"'
        # The owner's file changed, so the whole new file comes back.
        return _Response(200, new, {"ETag": '"new"', "Content-Length": "16"})

    download_to(get, ["http://x"], "/f", {}, tmp_path / "game.bin", 16, backoff=0)
    assert (tmp_path / "game.bin").read_bytes() == new


def test_the_home_network_address_is_tried_first(tmp_path):
    tried = []

    def get(url, headers, **_):
        tried.append(url)
        if url.startswith("http://192.168"):
            raise requests.ConnectionError("not at home")
        return _Response(200, b"abcd", {"Content-Length": "4"})

    peer = Peer(peer_id="p", name="server", token="t", confirmed=True,
                url="https://romarr.example.com", lan_url="http://192.168.0.5:6868")
    download_to(get, peer.addresses(), "/f", {}, tmp_path / "g", 4, backoff=0)
    assert urlsplit(tried[0]).netloc == "192.168.0.5:6868"
    assert urlsplit(tried[-1]).hostname == "romarr.example.com"


# -- sharing by library -----------------------------------------------------------

class _G:
    def __init__(self, name, source):
        self.name, self.source, self.platform, self.verified, self.year = name, source, "snes", False, 0


def test_sharing_only_chosen_libraries():
    shelf = [_G("Zelda", "Main"), _G("Mario", "Kids"), _G("Doom", "PC")]
    peer = Peer(peer_id="p", name="f", token="t", confirmed=True,
                scope="libraries", libraries=("main", "PC"))
    rows = Federation("Alice").project(peer, shelf)
    assert {r["title"] for r in rows} == {"Zelda", "Doom"}


def test_libraries_and_lan_address_survive_a_restart():
    fed = Federation("Alice")
    fed.peers["p"] = Peer(peer_id="p", name="f", token="t", confirmed=True,
                          scope="libraries", libraries=("Main",), share_emulators=True,
                          lan_url="http://192.168.0.5:6868")
    again = Federation("Alice")
    again.restore(json.loads(json.dumps(fed.dump())))
    peer = again.peers["p"]
    assert peer.libraries == ("Main",) and peer.share_emulators
    assert peer.lan_url == "http://192.168.0.5:6868"


# -- emulators folder -------------------------------------------------------------

def _zip(files: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_the_emulators_folder_lists_packages_and_marks_installers(tmp_path):
    folder = tmp_path / "emulators"
    (folder / "windows").mkdir(parents=True)
    (folder / "duckstation.zip").write_bytes(_zip({"DuckStation/duckstation-qt": b"elf"}))
    (folder / "windows" / "ppsspp.msi").write_bytes(b"msi")
    (folder / "notes.txt").write_text("hello")
    rows = {r["entry"]: r for r in shared_entries(folder)}
    assert set(rows) == {"duckstation.zip", "windows/ppsspp.msi"}
    assert rows["duckstation.zip"]["slug"] == "duckstation"
    assert rows["windows/ppsspp.msi"]["kind"] == "installer"
    assert rows["windows/ppsspp.msi"]["host"] == "windows"
    assert guess_slug("Ryujinx-1.1.zip") == "ryubing"


def test_only_known_bios_names_can_be_asked_for(tmp_path):
    bios = tmp_path / "bios"
    (bios / "ps1").mkdir(parents=True)
    (bios / "ps1" / "scph5501.bin").write_bytes(b"B" * 32)
    (tmp_path / "secret.txt").write_text("no")
    assert bios_file(bios.resolve(), "SCPH5501.BIN") is not None
    for name in ("secret.txt", "../secret.txt", "ps1/scph5501.bin", ""):
        assert bios_file(bios.resolve(), name) is None


# -- two live ROMarrs -------------------------------------------------------------

def _wait(service, deadline=15.0):
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        items = service.friend_transfers_status()["items"]
        if items and items[0]["state"] in ("done", "failed", "cancelled"):
            return items[0]
        time.sleep(0.05)
    return service.friend_transfers_status()["items"][0]


@pytest.fixture
def linked(tmp_path, monkeypatch):
    """Borb is the owner's server; Ant is the owner's Windows PC."""
    from romarr.app import ROMarr, make_handler
    from romarr.libraries import Game

    monkeypatch.delenv("ROMARR_DESKTOP", raising=False)
    borb_lib = tmp_path / "server_roms"
    disc = borb_lib / "psx" / "Final Fantasy VII (USA)"
    disc.mkdir(parents=True)
    (disc / "Final Fantasy VII (USA).cue").write_text(
        'FILE "Final Fantasy VII (USA) (Track 1).bin" BINARY\n'
        'FILE "Final Fantasy VII (USA) (Track 2).bin" BINARY\n')
    track1 = b"T1" * 40000
    track2 = b"T2" * 30000
    (disc / "Final Fantasy VII (USA) (Track 1).bin").write_bytes(track1)
    (disc / "Final Fantasy VII (USA) (Track 2).bin").write_bytes(track2)
    emus = borb_lib / "emulators"
    emus.mkdir()
    (emus / "duckstation.zip").write_bytes(_zip({"DuckStation/duckstation-qt": b"\x7fELF",
                                                 "DuckStation/resources/x.dat": b"r"}))
    (emus / "ppsspp-setup.msi").write_bytes(b"msi")
    (borb_lib / "bios" / "ps1").mkdir(parents=True)
    (borb_lib / "bios" / "ps1" / "scph5501.bin").write_bytes(b"BIOS" * 128)

    ant_lib = tmp_path / "pc_roms"
    (ant_lib / "psx").mkdir(parents=True)
    borb = ROMarr({"ROMARR_DATA": str(tmp_path / "server" / "romarr.json"),
                   "LIBRARY_PATH": str(borb_lib), "ROMARR_API_KEY": "bk"})
    ant = ROMarr({"ROMARR_DATA": str(tmp_path / "pc" / "romarr.json"),
                  "LIBRARY_PATH": str(ant_lib), "ROMARR_API_KEY": "ak"})
    ant.store.put_item("libraries", {"type": "folder", "name": "PC ROMs",
                                     "path": str(ant_lib), "is_default": True, "enable": True})
    ant.reload_libraries()
    # The tests set each shelf by hand, so the background library read must
    # be finished first: left running, it can publish the real (empty)
    # folder over the shelf a test just set. Slower runners, macOS above
    # all, hit that race.
    for service in (borb, ant):
        service.close()
        service._count_thread.join(timeout=30)
        assert not service._count_thread.is_alive()
    borb._library_cache = ([Game(id="1", name="Final Fantasy VII (USA)", platform="Sony PlayStation",
                                 platform_slug="psx")], 9e18, "")
    ant._library_cache = ([], 9e18, "")

    servers = [ThreadingHTTPServer(("127.0.0.1", 0), make_handler(s)) for s in (borb, ant)]
    for srv in servers:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    b_url, a_url = (f"http://127.0.0.1:{srv.server_port}" for srv in servers)
    borb.federation.url, ant.federation.url = b_url, a_url
    invite = borb.federation.invite("Server")
    ant_peer = ant.federation.redeem(invite.blob())
    borb_peer = borb.federation.accept(invite.peer_id, invite.secret, name="PC", url=a_url)
    borb.federation.confirm(borb_peer.peer_id)
    ant_peer.access = "fetch"
    try:
        yield {"borb": borb, "ant": ant, "borb_peer": borb_peer, "ant_peer": ant_peer,
               "b_url": b_url, "ant_lib": ant_lib, "track1": track1, "track2": track2}
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


def test_a_whole_disc_game_is_copied_checked_and_filed(linked):
    ant, borb_peer, ant_peer = (linked[k] for k in ("ant", "borb_peer", "ant_peer"))
    borb_peer.scope = "all"
    borb_peer.access = "catalogue"
    query = {"manifest": "1", "title": "Final Fantasy VII (USA)", "platform": "ps1"}
    denied = requests.get(linked["b_url"] + "/api/v1/peer/shelf", params=query,
                          headers=ant_peer.headers(), timeout=5)
    assert denied.status_code == 403, "nothing is copied until the owner allows downloads"

    # Not yet allowed: the copy fails, and is retried once the owner allows it.
    assert ant.friend_fetch(ant_peer.peer_id, "Final Fantasy VII (USA)", "ps1")["ok"]
    failed = _wait(ant)
    assert failed["state"] == "failed"

    borb_peer.access = "fetch"
    manifest = requests.get(linked["b_url"] + "/api/v1/peer/shelf", params=query,
                            headers=ant_peer.headers(), timeout=5).json()
    assert manifest.get("folder") == "Final Fantasy VII (USA)", manifest
    assert len(manifest["files"]) == 3
    checksum = requests.get(
        linked["b_url"] + "/api/v1/peer/shelf",
        params={"checksum": "1", "title": "Final Fantasy VII (USA)", "platform": "ps1",
                "file": "Final Fantasy VII (USA) (Track 2).bin"},
        headers=ant_peer.headers(), timeout=5).json()
    assert checksum["sha256"] == hashlib.sha256(linked["track2"]).hexdigest()

    assert ant.friend_transfer_retry(failed["id"])["ok"]
    final = _wait(ant)
    assert final["state"] == "done", final.get("error")
    copied = {p.name: p.read_bytes() for p in linked["ant_lib"].rglob("*") if p.is_file()}
    assert copied["Final Fantasy VII (USA) (Track 1).bin"] == linked["track1"]
    assert copied["Final Fantasy VII (USA) (Track 2).bin"] == linked["track2"]
    assert "Final Fantasy VII (USA).cue" in copied
    assert not list((Path(ant.store.path).parent / "peer-staging").glob("*/*.part"))


def test_a_friend_outside_the_chosen_libraries_sees_nothing(linked):
    borb_peer, ant_peer = linked["borb_peer"], linked["ant_peer"]
    borb_peer.scope, borb_peer.libraries, borb_peer.access = "libraries", ("Someone else's",), "fetch"
    response = requests.get(linked["b_url"] + "/api/v1/peer/shelf",
                            params={"manifest": "1", "title": "Final Fantasy VII (USA)",
                                    "platform": "ps1"},
                            headers=ant_peer.headers(), timeout=5)
    assert response.status_code in (403, 404)


def test_emulators_and_bios_come_from_the_server_and_are_set_up(linked):
    borb_peer, ant, ant_peer = linked["borb_peer"], linked["ant"], linked["ant_peer"]
    listing = ant.friend_emulators(ant_peer.peer_id)
    assert not listing["ok"], "emulators stay private until the owner shares them"

    borb_peer.share_emulators = True
    listing = ant.friend_emulators(ant_peer.peer_id)
    assert listing["ok"], listing
    rows = {r["entry"]: r for r in listing["items"]}
    assert rows["ppsspp-setup.msi"]["fits_this_computer"] is False
    assert ant.friend_install_emulator(ant_peer.peer_id, "ppsspp-setup.msi")["ok"] is False

    result = ant.friend_install_emulator(ant_peer.peer_id, "duckstation.zip")
    assert result["ok"], result
    assert Path(result["binary"]).name == "duckstation-qt"
    assert "ps1" in result["configured"]
    receipt = Path(ant.store.path).parent / "tools" / "presets" / "system-ps1.json"
    assert receipt.is_file(), "installing writes the recommended settings"
    again = ant.friend_install_emulator(ant_peer.peer_id, "duckstation.zip")
    assert again.get("already_installed")

    # BIOS: only from the chosen source, only known names, never overwritten.
    assert ant.fetch_bios_from_source(["scph5501.bin"])["ok"] is False
    assert ant.set_emulator_source(ant_peer.peer_id)["ok"]
    fetched = ant.fetch_bios_from_source(["scph5501.bin", "../../romarr.json"])
    assert fetched["copied"] == ["scph5501.bin"]
    from romarr import presets
    bios_dir = Path(presets.get_directories(Path(ant.store.path).parent)["bios_dir"])
    assert (bios_dir / "scph5501.bin").read_bytes() == b"BIOS" * 128
    assert not (bios_dir / "romarr.json").exists()


def test_the_sharing_settings_are_saved_through_the_api(linked):
    borb, borb_peer = linked["borb"], linked["borb_peer"]
    response = requests.post(
        linked["b_url"] + "/api/v1/peer/policy",
        json={"peer_id": borb_peer.peer_id, "scope": "libraries", "access": "fetch",
              "libraries": ["Main", " "], "share_emulators": True,
              "lan_url": "192.168.0.20:6868"},
        headers={"X-Api-Key": "bk"}, timeout=5)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["libraries"] == ["Main"] and body["share_emulators"] is True
    assert body["lan_url"].startswith("http") and "192.168.0.20:6868" in body["lan_url"]
    assert borb.federation.peers[borb_peer.peer_id].scope == "libraries"


# -- a BIOS share laid out one folder per platform -----------------------------

def _bios_share(tmp_path):
    share = tmp_path / "share" / "bios"
    for folder, data in (("ps", b"P" * 64), ("psx", b"X" * 64), ("amigacd32", b"A" * 8)):
        (share / folder).mkdir(parents=True)
        (share / folder / "scph5501.bin").write_bytes(data)
    (share / "ps2").mkdir()
    (share / "ps2" / "SCPH-70004_BIOS_V12_EUR_200.BIN").write_bytes(b"2" * 64)
    return share


def test_the_platform_folder_wins_when_a_bios_name_repeats(tmp_path):
    share = _bios_share(tmp_path)
    assert bios_file(share, "scph5501.bin", "psx").read_bytes() == b"X" * 64
    assert bios_file(share, "scph5501.bin", "Sony PlayStation").read_bytes() == b"X" * 64
    # Named for no platform: any copy, the platform-less folder first.
    assert bios_file(share, "scph5501.bin") is not None
    assert bios_file(share, "scph-70004_bios_v12_eur_200.bin", "ps2").parent.name == "ps2"


def test_missing_bios_are_copied_from_the_chosen_folder(tmp_path):
    from romarr import presets
    from romarr.app import ROMarr

    share = _bios_share(tmp_path)
    pc = ROMarr({"ROMARR_DATA": str(tmp_path / "pc" / "romarr.json"), "ROMARR_API_KEY": "k"})
    pc.scheduler.stop()
    assert pc.set_bios_folder(str(tmp_path / "nowhere"))["ok"] is False
    assert pc.set_bios_folder(f'"{share}"')["ok"]
    bios_dir = Path(presets.get_directories(Path(pc.store.path).parent)["bios_dir"])
    (bios_dir).mkdir(parents=True, exist_ok=True)
    (bios_dir / "scph5500.bin").write_bytes(b"mine")

    result = pc.copy_bios_from_folder(["scph5501.bin", "scph5500.bin", "not-a-bios.bin"], "psx")
    assert result["copied"] == ["scph5501.bin"]
    assert (bios_dir / "scph5501.bin").read_bytes() == b"X" * 64
    assert (bios_dir / "scph5500.bin").read_bytes() == b"mine", "never replaced"
    assert "not-a-bios.bin" in result["missing"]


# -- Interactive Search across linked libraries ---------------------------------

def test_search_finds_a_game_a_linked_server_lets_you_copy(linked):
    from romarr.libraries import Game

    ant, borb_peer, ant_peer = (linked[k] for k in ("ant", "borb_peer", "ant_peer"))
    borb_peer.scope, borb_peer.access = "all", "fetch"
    ant._library_cache = ([Game(id="9", name="Final Fantasy VIII (USA)", platform="Sony PlayStation",
                                platform_slug="psx")], 9e18, "")
    found = ant.linked_candidates("final fantasy 7", "psx")
    assert found["friends_checked"] == ["Server"], found
    assert [i["title"] for i in found["items"]] == ["Final Fantasy VII (USA)"], \
        "a different sequel in my own library is not a match"
    row = found["items"][0]
    assert (row["source"], row["action"], row["peer_id"]) == ("friend", "copy", ant_peer.peer_id)

    # Queued through the same route the search page's button uses.
    assert ant.friend_fetch(row["peer_id"], row["title"], row["platform"])["ok"]
    assert _wait(ant)["state"] == "done"


def test_search_puts_my_own_copy_first_and_respects_sharing(linked):
    from romarr.libraries import Game

    ant, borb_peer = linked["ant"], linked["borb_peer"]
    borb_peer.scope, borb_peer.access = "all", "catalogue"
    ant._library_cache = ([Game(id="7", name="Final Fantasy VII (Europe)", platform="Sony PlayStation",
                                platform_slug="psx", origin="local")], 9e18, "")
    found = ant.linked_candidates("Final Fantasy VII")
    assert [(i["source"], i["action"]) for i in found["items"]] == [
        ("library", "open"), ("friend", "want")], found["items"]

    ant._friend_shelves.clear()
    borb_peer.scope, borb_peer.libraries = "libraries", ("Someone else's",)
    hidden = ant.linked_candidates("Final Fantasy VII")
    assert [i["source"] for i in hidden["items"]] == ["library"], \
        "a library the owner did not share is never searched"


def test_search_says_which_friend_could_not_be_reached(linked):
    ant, ant_peer = linked["ant"], linked["ant_peer"]
    ant_peer.url = "http://127.0.0.1:9"
    ant_peer.lan_url = ""
    found = ant.linked_candidates("Final Fantasy VII")
    assert found["items"] == []
    assert found["problems"] and found["problems"][0]["friend"] == "Server"


def test_the_linked_search_route_answers(linked):
    ant = linked["ant"]
    linked["borb_peer"].scope = "all"
    from romarr.app import make_handler

    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(ant))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/api/v1/release/linked"
        body = requests.get(url, params={"game": "final fantasy vii"},
                            headers={"X-Api-Key": "ak"}, timeout=15).json()
        assert body["items"] and body["items"][0]["source_name"] == "Server"
        assert requests.get(url, headers={"X-Api-Key": "ak"}, timeout=5).status_code == 400
    finally:
        srv.shutdown()
        srv.server_close()


def test_peer_resolve_file_matches_accented_romm_title_against_tagged_ascii_filename(linked):
    """A RomM title like 'Pokémon Brilliant Diamond' resolves a tagged ASCII Switch NSP on disk."""
    from romarr.clients import Game

    borb, borb_peer = linked["borb"], linked["borb_peer"]
    borb_peer.scope = "all"
    borb_peer.access = "fetch"
    sw = borb.library / "switch"
    sw.mkdir(parents=True, exist_ok=True)
    nsp = sw / "Pokemon Brilliant Diamond [0100000011D90000][v0].nsp"
    nsp.write_bytes(b"PFS0" + b"\x00" * 32)

    orig_cache = borb._library_cache
    borb._library_cache = ([Game(id=1, name="Pokémon Brilliant Diamond", platform="switch", file_name="", local_path="")], 0.0, "")
    try:
        found, slug, err = borb.peer_resolve_file(borb_peer, "Pokémon Brilliant Diamond", "switch")
        assert err == ""
        assert slug == "switch"
        assert found == nsp.resolve()
    finally:
        borb._library_cache = orig_cache


def test_peer_resolve_file_rejects_update_subtitle_non_latin_and_ambiguous_fallbacks(linked):
    """Fallback stem matching must not serve updates/DLC, different subtitles, non-Latin collisions, or ambiguous files."""
    from romarr.clients import Game

    borb, borb_peer = linked["borb"], linked["borb_peer"]
    borb_peer.scope = "all"
    borb_peer.access = "fetch"
    sw = borb.library / "switch"
    sw.mkdir(parents=True, exist_ok=True)
    nes = borb.library / "nes"
    nes.mkdir(parents=True, exist_ok=True)

    # 1. Update-only package must not satisfy base-game fallback.
    (sw / "Pokemon Brilliant Diamond [0100000011D90800][v65536][UPD].nsp").write_bytes(b"PFS0" + b"\x00" * 32)
    # 2. Subtitle-prefixed different game must not match base title.
    (nes / "Teenage Mutant Ninja Turtles - Tournament Fighters (USA).nes").write_bytes(b"NES\x1a" + b"\x00" * 32)
    # 3. Non-Latin title sharing only digits must not match another non-Latin title.
    (sw / "別のゲーム2 [JPN].nsp").write_bytes(b"PFS0" + b"\x00" * 32)
    # 4. Kana voiced/semi-voiced marks must remain distinct (パズル != ハスル).
    (sw / "ハスル [JPN].nsp").write_bytes(b"PFS0" + b"\x00" * 32)
    # 5. Explicit region or package kind in indexed file_name must not fall back to another variant.
    (nes / "Contra (Europe).nes").write_bytes(b"NES\x1a" + b"\x00" * 32)
    (sw / "Zelda [0100000000010000][v0].nsp").write_bytes(b"PFS0" + b"\x00" * 32)
    # 6. Ambiguous base candidates must be rejected rather than picking arbitrarily.
    (sw / "Metroid Dread [010093801237C000][v0].nsp").write_bytes(b"PFS0" + b"\x00" * 32)
    (sw / "Metroid Dread (USA).xci").write_bytes(b"HEAD" + b"\x00" * 32)

    orig_cache = borb._library_cache
    borb._library_cache = ([
        Game(id=1, name="Pokémon Brilliant Diamond", platform="switch", file_name="", local_path=""),
        Game(id=2, name="Teenage Mutant Ninja Turtles", platform="nes", file_name="", local_path=""),
        Game(id=3, name="ゲーム2", platform="switch", file_name="", local_path=""),
        Game(id=4, name="パズル", platform="switch", file_name="", local_path=""),
        Game(id=5, name="Contra", platform="nes", file_name="Contra (USA).nes", local_path=""),
        Game(id=6, name="Zelda", platform="switch", file_name="Zelda [UPD].nsp", local_path=""),
        Game(id=7, name="Metroid Dread", platform="switch", file_name="", local_path=""),
    ], 0.0, "")
    try:
        for title, plat in [
            ("Pokémon Brilliant Diamond", "switch"),
            ("Teenage Mutant Ninja Turtles", "nes"),
            ("ゲーム2", "switch"),
            ("パズル", "switch"),
            ("Contra", "nes"),
            ("Zelda", "switch"),
            ("Metroid Dread", "switch"),
        ]:
            found, _, err = borb.peer_resolve_file(borb_peer, title, plat)
            assert found is None, f"{title} unexpectedly resolved to {found}"
            assert err
    finally:
        borb._library_cache = orig_cache
