"""Folder-library covers read back from scraped art on disk, and served safely."""
from __future__ import annotations

import os
import threading
import time
from http.server import ThreadingHTTPServer

import pytest
import requests

from romarr import folder_covers
from romarr.app import ROMarr, make_handler
from romarr.libraries import FolderConfig, FolderLibrary, Game

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


def write(path, data=b"rom"):
    """Create `path` and its folders with `data`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def gamelist(folder, *games):
    """Write an EmulationStation gamelist.xml with `(path, tag, art)` entries."""
    body = "".join(f"<game><path>{p}</path><{tag}>{art}</{tag}></game>" for p, tag, art in games)
    write(folder / "gamelist.xml", f"<?xml version='1.0'?><gameList>{body}</gameList>".encode())


@pytest.fixture(autouse=True)
def no_lookup_pause(monkeypatch):
    """Background lookups run back to back in tests."""
    monkeypatch.setattr(folder_covers.CoverLookup, "PAUSE", 0)


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "roms"
    root.mkdir()
    return root


def find(root, launch):
    return folder_covers.CoverIndex().find(launch, root, root / "downloaded_media")


def test_legacy_images_folder_thumb_is_found(lib):
    rom = write(lib / "snes" / "Super Game (USA).sfc")
    art = write(lib / "snes" / "images" / "Super Game (USA)-thumb.png", PNG)
    assert find(lib, rom) == art.resolve()


def test_esde_downloaded_media_cover_is_found(lib):
    rom = write(lib / "snes" / "Super Game (USA).sfc")
    art = write(lib / "downloaded_media" / "snes" / "covers" / "Super Game (USA).jpg", JPG)
    assert find(lib, rom) == art.resolve()


def test_gamelist_points_at_art_named_any_way(lib):
    rom = write(lib / "gba" / "Pocket Game.gba")
    art = write(lib / "gba" / "media" / "box2d" / "pocket.png", PNG)
    gamelist(lib / "gba", ("./Pocket Game.gba", "thumbnail", "./media/box2d/pocket.png"))
    assert find(lib, rom) == art.resolve()


def test_game_folder_is_matched_by_its_folder_name(lib):
    launch = write(lib / "psx" / "Disc Game" / "Disc Game.cue")
    write(lib / "psx" / "Disc Game" / "Disc Game.bin")
    art = write(lib / "psx" / "images" / "box.png", PNG)
    gamelist(lib / "psx", ("./Disc Game", "image", "./images/box.png"))
    assert find(lib, launch) == art.resolve()
    folder_art = write(lib / "downloaded_media" / "psx" / "covers" / "Disc Game.png", PNG)
    (lib / "psx" / "gamelist.xml").unlink()
    assert find(lib, launch) == folder_art.resolve()


def test_no_art_is_none(lib):
    rom = write(lib / "snes" / "Plain.sfc")
    assert find(lib, rom) is None


@pytest.mark.parametrize("pointer", ["../../outside.png", "../../../outside.png"])
def test_gamelist_traversal_is_refused(lib, pointer):
    write(lib.parent / "outside.png", PNG)
    rom = write(lib / "snes" / "Game.sfc")
    gamelist(lib / "snes", ("./Game.sfc", "thumbnail", pointer))
    assert find(lib, rom) is None


def test_gamelist_absolute_path_outside_roots_is_refused(lib):
    outside = write(lib.parent / "elsewhere" / "secret.png", PNG)
    rom = write(lib / "snes" / "Game.sfc")
    gamelist(lib / "snes", ("./Game.sfc", "thumbnail", str(outside)))
    assert find(lib, rom) is None


def test_gamelist_pointing_at_a_non_image_is_refused(lib):
    write(lib / "snes" / "notes.txt", b"not art")
    rom = write(lib / "snes" / "Game.sfc")
    gamelist(lib / "snes", ("./Game.sfc", "thumbnail", "./notes.txt"))
    assert find(lib, rom) is None


def test_symlink_escaping_the_library_is_refused(lib):
    outside = write(lib.parent / "outside.png", PNG)
    rom = write(lib / "snes" / "Game.sfc")
    link = lib / "snes" / "images" / "Game-thumb.png"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert find(lib, rom) is None


def test_gamelist_with_doctype_is_ignored(lib):
    rom = write(lib / "snes" / "Game.sfc")
    write(lib / "snes" / "art.png", PNG)
    write(lib / "snes" / "gamelist.xml",
          b"<!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]>"
          b"<gameList><game><path>./Game.sfc</path><thumbnail>./art.png</thumbnail></game></gameList>")
    assert find(lib, rom) is None


def test_read_image_rejects_bytes_that_are_not_an_image(lib):
    fake = write(lib / "snes" / "images" / "Game-thumb.png", b"<html>not a png</html>")
    assert folder_covers.read_image(fake, (lib.resolve(),)) is None
    real = write(lib / "snes" / "images" / "Other-thumb.png", PNG)
    assert folder_covers.read_image(real, (lib.resolve(),)) == (PNG, "image/png")


def test_new_art_is_seen_once_the_cached_listing_is_stale(lib):
    now = [0.0]
    index = folder_covers.CoverIndex(fresh_for=10.0, clock=lambda: now[0])
    rom = write(lib / "snes" / "Game.sfc")
    (lib / "snes" / "images").mkdir()
    assert index.find(rom, lib, lib / "downloaded_media") is None
    art = write(lib / "snes" / "images" / "Game-thumb.png", PNG)
    stamp = (lib / "snes" / "images").stat().st_mtime_ns + 10_000_000
    os.utime(lib / "snes" / "images", ns=(stamp, stamp))
    now[0] = 5.0           # still trusted: the warm page does not touch the disk
    assert index.find(rom, lib, lib / "downloaded_media") is None
    now[0] = 11.0          # stale: checked again, and the new mtime re-lists it
    assert index.find(rom, lib, lib / "downloaded_media") == art.resolve()


def test_a_cached_listing_never_serves_a_file_that_left_the_root(tmp_path, lib):
    # The cache says where art *was*; a served file is always re-checked.
    rom = write(lib / "snes" / "Game.sfc")
    art = write(lib / "snes" / "images" / "Game-thumb.png", PNG)
    index = folder_covers.CoverIndex(fresh_for=3600)
    assert index.find(rom, lib) == art.resolve()
    art.unlink()
    write(tmp_path / "elsewhere.png", PNG)
    assert index.find(rom, lib) is None
    assert folder_covers.read_image(art, (lib.resolve(),)) is None


# -- service and HTTP --------------------------------------------------------

def make_service(tmp_path, lib, games):
    """A ROMarr with one folder library at `lib` holding `games`."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                      "ROMARR_API_KEY": "covers-test-key"})
    service.game_libraries = [({"id": "folder", "name": "Folder", "type": "folder",
                                "path": str(lib)},
                               FolderLibrary(FolderConfig(root=str(lib))))]
    service._library_cache = (games, 0, "")
    return service


def folder_game(path, name=None):
    return Game(str(path), name or path.stem, platform="snes", source="Folder",
                library_id="folder", file_name=path.name, local_path=str(path))


def test_library_view_gives_folder_games_a_keyed_cover_url(tmp_path, lib):
    with_art = write(lib / "snes" / "Art.sfc")
    write(lib / "snes" / "images" / "Art-thumb.png", PNG)
    without = write(lib / "snes" / "Bare.sfc")
    server_game = Game("romm-1", "Server", platform="snes", cover="https://romm/cover.png",
                       source="Folder", library_id="folder")
    service = make_service(tmp_path, lib, [folder_game(with_art), folder_game(without), server_game])
    items = {row["name"]: row for row in service.library_view(limit=10)["items"]}
    cover = items["Art"]["cover"]
    assert cover.startswith(f"/api/v1/library/cover?key={folder_covers.cover_key(str(with_art), 'id:folder')}&v=")
    assert str(lib) not in cover and "Art.sfc" not in cover
    assert items["Bare"]["cover"] == ""
    assert items["Server"]["cover"] == "https://romm/cover.png"


def test_stored_provider_cover_is_the_fallback(tmp_path, lib):
    rom = write(lib / "snes" / "Known Game (USA).sfc")
    service = make_service(tmp_path, lib, [folder_game(rom)])
    service.store.set_game_identity("snes", "Known Game (USA)",
                                    {"title": "Known Game", "cover_url": "https://images.igdb.com/x.jpg"})
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"] == "https://images.igdb.com/x.jpg"
    service.store.set_game_identity("snes", "Known Game (USA)",
                                    {"title": "Known Game", "cover_url": "javascript:alert(1)"})
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"] == ""


def test_cover_endpoint_serves_art_by_key_only_and_needs_auth(tmp_path, lib):
    rom = write(lib / "snes" / "Art.sfc")
    write(lib / "snes" / "images" / "Art-thumb.png", PNG)
    bare = write(lib / "snes" / "Bare.sfc")
    service = make_service(tmp_path, lib, [folder_game(rom), folder_game(bare)])
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/api/v1/library/cover"
        key = folder_covers.cover_key(str(rom), "id:folder")
        try:
            assert requests.get(url, params={"key": key}, timeout=4).status_code == 401
            with requests.Session() as client:
                client.headers["X-Api-Key"] = "covers-test-key"
                ok = client.get(url, params={"key": key}, timeout=4)
                assert ok.status_code == 200
                assert ok.content == PNG and ok.headers["Content-Type"].startswith("image/png")
                for bad in (folder_covers.cover_key(str(bare), "id:folder"), "0" * 20, str(rom),
                            "../../etc/passwd", ""):
                    assert client.get(url, params={"key": bad}, timeout=4).status_code == 404
        finally:
            server.shutdown()


def test_invalid_preferred_art_does_not_hide_valid_fallback(lib):
    rom = write(lib / "snes" / "Game.sfc")
    write(lib / "snes" / "images" / "Game-thumb.png", b"not an image")
    art = write(lib / "snes" / "images" / "Game-thumb.jpg", JPG)
    assert find(lib, rom) == art.resolve()


@pytest.mark.parametrize("layout", ["xbox360", "roms/xbox360", "xbox360/roms"])
def test_deep_game_folder_uses_platform_media(lib, layout):
    rom = write(lib / layout / "Arcade/Content/Profile/Title/00007000/Header")
    art = write(lib / "downloaded_media/xbox360/covers/Arcade.png", PNG)
    assert find(lib, rom) == art.resolve()


def test_shared_rom_has_distinct_cover_keys_per_library(tmp_path, lib):
    from dataclasses import replace
    from urllib.parse import parse_qs, urlsplit

    rom = write(lib / "snes" / "Shared.sfc")
    first = folder_game(rom)
    second = replace(first, library_id="other")
    service = make_service(tmp_path, lib, [first, second])
    for directory, ext, image in (("media-a", "png", PNG), ("media-b", "jpg", JPG)):
        write(tmp_path / directory / f"snes/covers/Shared.{ext}", image)
    cfg, backend = service.game_libraries[0]
    cfg["media_path"] = str(tmp_path / "media-a")
    service.game_libraries.append((dict(cfg, id="other", media_path=str(tmp_path / "media-b")), backend))
    keys = [parse_qs(urlsplit(service.folder_cover_url(game)).query)["key"][0]
            for game in (first, second)]
    assert keys[0] != keys[1]
    assert service.folder_cover(keys[0]) == (PNG, "image/png")
    assert service.folder_cover(keys[1]) == (JPG, "image/jpeg")


def test_library_card_cover_loads_with_a_browser_session_cookie(tmp_path, lib):
    from romarr.app import _session_cookie

    rom = write(lib / "snes/Game.sfc")
    write(lib / "snes/images/Game-thumb.png", PNG)
    service = make_service(tmp_path, lib, [folder_game(rom)])
    [card] = service.library_view(limit=10)["items"]
    cookie = _session_cookie(service.auth.issue_session(), service.auth.session_seconds)
    headers = {"Cookie": cookie.split(";", 1)[0]}
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}" + card["cover"]
        try:
            reply = requests.get(url, headers=headers, timeout=4)
            assert reply.status_code == 200
            assert reply.content == PNG
            assert reply.headers["X-Content-Type-Options"] == "nosniff"
        finally:
            server.shutdown()


# -- provider lookups ----------------------------------------------------------

class FakeMetadata:
    """A metadata provider that knows some titles and records what it was asked.

    `fail` makes every lookup report that kind of provider failure.
    """

    def __init__(self, known, fail=""):
        self.known = known
        self.fail = fail
        self.asked = []

    def can_identify(self):
        return True

    def identify(self, *, filename="", platform="", verification=None):
        from romarr.metadata import GameInfo, clean_title
        term = clean_title(filename)
        self.asked.append((term, platform))
        if term in self.known and not self.fail:
            return GameInfo(title=term, cover_url=self.known[term])
        return GameInfo()

    def identify_checked(self, **kwargs):
        return self.identify(**kwargs), ((self.fail,) if self.fail else ())


@pytest.mark.parametrize(("name", "file_name", "path", "expected"), [
    ("Forza Horizon 2 - Xbox 360 (2014) [JTAG-RGH]", "default.xex",
     "/r/xbox360/Forza Horizon 2 - Xbox 360 (2014) [JTAG-RGH]/default.xex",
     "Forza Horizon 2 (2014) [JTAG-RGH].dir"),
    ("Sonic the Hedgehog", "Sonic the Hedgehog.iso", "/r/xbox360/Sonic the Hedgehog.iso",
     "Sonic the Hedgehog.iso"),
    ("Xbox 360 Arcade Pack", "a.iso", "/r/xbox360/Xbox 360 Arcade Pack/a.iso",
     "Xbox 360 Arcade Pack.dir"),
])
def test_lookup_filename_drops_a_trailing_platform_name_only(name, file_name, path, expected):
    assert folder_covers.lookup_filename(name, file_name, path, "xbox360") == expected


def test_lookup_queue_is_bounded_and_deduplicated():
    gate = threading.Event()
    seen = []
    started = threading.Event()
    worker = folder_covers.CoverLookup(lambda job: (started.set(), gate.wait(10), seen.append(job["n"])),
                                       pause=0, max_pending=2)
    assert worker.request("a", {"n": "a"})
    assert started.wait(5)
    assert not worker.request("a", {"n": "a"})
    assert worker.request("b", {"n": "b"}) and worker.request("c", {"n": "c"})
    assert not worker.request("d", {"n": "d"})
    gate.set()
    assert worker.wait(3)
    assert seen == ["a", "b", "c"]


def xbox_game(lib, title, launch):
    """An Xbox 360 game, loose or in its own folder, as the library lists it."""
    path = write(lib / "xbox360" / launch)
    return Game(str(path), title, platform="xbox360", source="Folder", library_id="folder",
                file_name=path.name, local_path=str(path))


def test_missing_cover_is_looked_up_once_and_stored_durably(tmp_path, lib):
    games = [xbox_game(lib, "Sonic the Hedgehog", "Sonic the Hedgehog.iso"),
             xbox_game(lib, "Forza Horizon 2 - Xbox 360 (2014)",
                       "Forza Horizon 2 - Xbox 360 (2014)/4D5307E6/00007000/ABCDEF"),
             xbox_game(lib, "Nobody Knows", "Nobody Knows.iso")]
    service = make_service(tmp_path, lib, games)
    service.metadata = FakeMetadata({"Sonic the Hedgehog": "https://img/sonic.jpg",
                                     "Forza Horizon 2": "https://img/forza.jpg"})
    first = {r["name"]: r["cover"] for r in service.library_view(limit=10)["items"]}
    assert set(first.values()) == {""}           # the page never waits
    assert service._cover_lookups.wait(5)
    second = {r["name"]: r["cover"] for r in service.library_view(limit=10)["items"]}
    assert second == {"Sonic the Hedgehog": "https://img/sonic.jpg",
                      "Forza Horizon 2 - Xbox 360 (2014)": "https://img/forza.jpg",
                      "Nobody Knows": ""}
    asked = [term for term, _ in service.metadata.asked]
    assert sorted(asked) == ["Forza Horizon 2", "Nobody Knows", "Sonic the Hedgehog"]

    # A restart reads the same state file: no provider is asked again,
    # neither for the hits nor for the miss.
    again = make_service(tmp_path, lib, games)
    again.metadata = FakeMetadata({})
    third = {r["name"]: r["cover"] for r in again.library_view(limit=10)["items"]}
    assert third == second
    assert again.metadata.asked == []


def test_a_looked_up_cover_goes_through_the_url_check(tmp_path, lib):
    service = make_service(tmp_path, lib, [xbox_game(lib, "Odd", "Odd.iso")])
    service.metadata = FakeMetadata({"Odd": "javascript:alert(1)"})
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"] == ""


def test_art_on_disk_wins_and_skips_the_provider_once_identified(tmp_path, lib):
    rom = write(lib / "snes" / "Art.sfc")
    write(lib / "snes" / "images" / "Art-thumb.png", PNG)
    service = make_service(tmp_path, lib, [folder_game(rom)])
    service.store.set_game_identity("snes", "Art", {"title": "Art", "genres": ["Puzzle"]})
    service.metadata = FakeMetadata({"Art": "https://img/art.jpg"})
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"].startswith("/api/v1/library/cover?key=")
    assert service.metadata.asked == []


def test_art_on_disk_does_not_stop_an_unidentified_game_being_named(tmp_path, lib):
    """Art from another scraper (or an identity lost) left the game listed by
    its file name forever: the lookup that names it was skipped. The art
    still wins, and the game is looked up once."""
    rom = write(lib / "snes" / "Art.sfc")
    write(lib / "snes" / "images" / "Art-thumb.png", PNG)
    service = make_service(tmp_path, lib, [folder_game(rom)])
    service.metadata = FakeMetadata({"Art": "https://img/art.jpg"})
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"].startswith("/api/v1/library/cover?key=")
    assert service._cover_lookups.wait(5)
    assert service.metadata.asked == [("Art", "snes")]
    assert service._stored_identity("snes", "Art")["title"] == "Art"
    [again] = service.library_view(limit=10)["items"]
    assert again["cover"] == row["cover"]                # the art on disk still wins
    assert service._cover_lookups.wait(5)
    assert len(service.metadata.asked) == 1              # and nobody asks twice


def test_a_miss_is_asked_again_when_the_search_term_changes(tmp_path, lib, monkeypatch):
    game = xbox_game(lib, "complex-rabbids.invasion", "complex-rabbids.invasion.iso")
    service = make_service(tmp_path, lib, [game])
    service.metadata = FakeMetadata({"Rabbids Invasion": "https://img/rabbids.jpg"})
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)
    assert [t for t, _ in service.metadata.asked] == ["complex-rabbids invasion"]
    assert service.store.cover_lookup("xbox360", game.name)["term"] == "complex-rabbids invasion"

    # Same term: the miss stands, nobody is asked.
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"] == "" and service._cover_lookups.wait(5)
    assert len(service.metadata.asked) == 1

    # Better title cleaning (as a later identification fix would bring) gives
    # a new term, so the game is asked again at once and found.
    import romarr.app as app_module
    from romarr import metadata
    monkeypatch.setattr(app_module, "metadata_lookup_key",
                        lambda v, f: ("Rabbids Invasion", "filename"))
    monkeypatch.setattr(metadata, "clean_title", lambda name: "Rabbids Invasion")
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"] == "https://img/rabbids.jpg"


def test_games_sharing_a_launch_file_name_never_share_a_cover(tmp_path, lib):
    # Scrape media keys identities by file stem, so `xbox360/default` can hold
    # one game's identity; every other `default.xex` game must not show it.
    halo = xbox_game(lib, "Halo 3", "Halo 3/default.xex")
    fable = xbox_game(lib, "Fable II", "Fable II/default.xex")
    service = make_service(tmp_path, lib, [halo, fable])
    service.store.set_game_identity("xbox360", "default",
                                    {"title": "Halo 3", "cover_url": "https://img/halo3.jpg"})
    service.metadata = FakeMetadata({"Fable II": "https://img/fable2.jpg"})
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)
    covers = {r["name"]: r["cover"] for r in service.library_view(limit=10)["items"]}
    assert covers == {"Halo 3": "", "Fable II": "https://img/fable2.jpg"}


def test_a_loose_rom_is_still_found_by_its_file_stem(tmp_path, lib):
    rom = write(lib / "snes" / "Known Game (USA).sfc")
    service = make_service(tmp_path, lib, [folder_game(rom)])
    service.store.set_game_identity("snes", "Known Game (USA)",
                                    {"title": "Known Game", "cover_url": "https://img/known.jpg"})
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"] == "https://img/known.jpg"


@pytest.mark.parametrize("failure", ["network", "auth", "quota"])
def test_a_provider_failure_is_not_remembered_as_no_cover(tmp_path, lib, failure):
    rom = write(lib / "snes" / "Real Game.sfc")
    service = make_service(tmp_path, lib, [folder_game(rom)])
    service.metadata = FakeMetadata({"Real Game": "https://img/real.jpg"}, fail=failure)
    service.library_view(limit=10)
    worker = service._cover_lookups
    assert worker.wait(5)
    assert service.store.cover_lookup("snes", "Real Game") == {}
    # The worker backs off rather than asking again on every page view...
    assert worker.paused_until() > folder_covers.time.time()
    if failure == "quota":
        assert worker.paused_until() % 86400 == 0          # until the next UTC day
    service.library_view(limit=10)
    assert len(service.metadata.asked) == 1
    # ...and asks again once the pause is over, finding the cover.
    service.metadata.fail = ""
    worker._paused_until = 0
    service.library_view(limit=10)
    assert worker.wait(5)
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"] == "https://img/real.jpg"


def test_metadata_reports_failures_apart_from_misses(monkeypatch):
    from romarr import metadata

    service = metadata.Metadata([{"type": "rawg", "api_key": "k"}])

    def broken(url, headers=None):
        metadata.note_provider_failure(metadata.FAILED_QUOTA)

    monkeypatch.setattr(metadata, "_get_json", broken)
    info, failures = service.identify_checked(filename="Some Game.sfc", platform="snes")
    assert not info.found and failures == ("quota",)
    monkeypatch.setattr(metadata, "_get_json", lambda url, headers=None: {"results": []})
    info, failures = service.identify_checked(filename="Some Game.sfc", platform="snes")
    assert not info.found and failures == ()
    metadata.note_provider_failure()           # outside a checked call: ignored


def test_screenscraper_not_found_is_a_miss_not_a_failure(monkeypatch):
    from romarr import metadata, retro_metadata

    cfg = {"type": "screenscraper", "dev_id": "d", "dev_password": "p"}
    service = metadata.Metadata([cfg])
    monkeypatch.setattr(retro_metadata, "_fetch",
                        lambda url, headers=None: (404, "Erreur : Jeu non trouvée !"))
    assert service.identify_checked(filename="Unknown.sfc", platform="snes")[1] == ()
    monkeypatch.setattr(retro_metadata, "_fetch", lambda url, headers=None: (0, ""))
    assert service.identify_checked(filename="Unknown.sfc", platform="snes")[1] == ("network",)
    monkeypatch.setattr(retro_metadata, "_fetch", lambda url, headers=None: (430, ""))
    assert service.identify_checked(filename="Unknown.sfc", platform="snes")[1] == ("quota",)


def test_lookups_wait_while_a_media_scrape_runs(tmp_path, lib):
    rom = write(lib / "snes" / "Game.sfc")
    service = make_service(tmp_path, lib, [folder_game(rom)])
    service.metadata = FakeMetadata({"Game": "https://img/game.jpg"})
    service._scrape_run = type("Run", (), {"state": "running"})()
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)
    assert service.metadata.asked == []
    assert service.store.cover_lookup("snes", "Game") == {}


def test_the_daily_budget_stops_lookups_until_the_next_utc_day():
    seen = []
    clock = [86400.0 * 20_000 + 3600]
    worker = folder_covers.CoverLookup(lambda job: (seen.append(job), folder_covers.LOOKED_UP)[1],
                                       pause=0, daily_budget=2, clock=lambda: clock[0])
    for n in range(3):
        worker.request(str(n), {"n": n})
    assert worker.wait(3)
    assert len(seen) == 2
    assert worker.paused_until() == 86400.0 * 20_001
    assert not worker.request("later", {})
    clock[0] = 86400.0 * 20_001 + 1
    assert worker.request("next day", {"n": 9}) and worker.wait(3)
    assert len(seen) == 3


def test_a_title_only_identity_gets_its_cover_filled_in(tmp_path, lib):
    # An import or scrape can store a title with no cover; a later lookup
    # that finds one must add it, keeping what was already said.
    rom = write(lib / "snes" / "Titled.sfc")
    service = make_service(tmp_path, lib, [folder_game(rom)])
    service.store.set_game_identity("snes", "Titled", {"title": "Titled", "year": 1994})
    service.metadata = FakeMetadata({"Titled": "https://img/titled.jpg"})
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)
    [row] = service.library_view(limit=10)["items"]
    assert row["cover"] == "https://img/titled.jpg"
    identity = service.store.game_meta("snes", "Titled")["identity"]
    assert identity["year"] == 1994 and identity["cover_url"] == "https://img/titled.jpg"


def test_a_lookup_never_replaces_a_stored_cover(tmp_path):
    from romarr.store import Store
    store = Store(tmp_path / "state.json")
    store.set_game_identity("snes", "Game", {"title": "Game", "cover_url": "https://img/verified.jpg"})
    assert not store.merge_cover_identity("snes", ["Game"], {"title": "Guess",
                                                            "cover_url": "https://img/guess.jpg"})
    assert store.game_meta("snes", "Game")["identity"]["cover_url"] == "https://img/verified.jpg"


def test_misses_are_saved_in_one_batch_and_kept_out_of_settings(tmp_path, lib, monkeypatch):
    games = [folder_game(write(lib / "snes" / f"Unknown {n}.sfc")) for n in range(5)]
    service = make_service(tmp_path, lib, games)
    service.metadata = FakeMetadata({})
    saves = []
    real_save = service.store.save
    def save(**kwargs):
        if not kwargs.get("raise_on_error"):
            saves.append(1)
        return real_save(**kwargs)

    monkeypatch.setattr(service.store, "save", save)
    gate = threading.Event()
    lookup = service._cover_lookup
    monkeypatch.setattr(service, "_cover_lookup", lambda job: (gate.wait(10), lookup(job))[1])
    try:
        service.library_view(limit=10)
    finally:
        gate.set()
    assert service._cover_lookups.wait(5)
    assert "_cover_budget" not in service.safe_settings()
    assert len(saves) == 1                       # one write for five misses
    assert len(service.store.settings["cover_lookups"]) == 5
    assert "cover_lookups" not in service.safe_settings()


def test_old_misses_are_pruned(tmp_path):
    from romarr.store import Store
    store = Store(tmp_path / "state.json")
    store.note_cover_miss("snes", "Old", 100.0, "old")
    store.note_cover_miss("snes", "New", 10_000.0, "new")
    store.settings["cover_lookups"]["snes/junk"] = "not a row"
    assert store.prune_cover_misses(5_000.0) == 2
    assert list(store.settings["cover_lookups"]) == ["snes/new"]


# -- review follow-ups ---------------------------------------------------------

def find_titled(root, launch, title):
    """`find` as the service calls it, with the game's listed name."""
    return folder_covers.CoverIndex().find(launch, root, root / "downloaded_media", title=title)


def test_a_collection_folder_is_not_an_alias_for_its_games(lib):
    # `snes/USA` holds two separate games; the library lists A and B, not USA.
    a = write(lib / "snes" / "USA" / "A.sfc")
    write(lib / "snes" / "USA" / "B.sfc")
    write(lib / "snes" / "usa.png", PNG)
    write(lib / "snes" / "gamelist.xml",
          b"<gameList><game><path>./USA</path><image>./usa.png</image></game></gameList>")
    own = write(lib / "snes" / "USA" / "images" / "A-thumb.png", PNG)
    assert find_titled(lib, a, "A") == own.resolve()
    b = lib / "snes" / "USA" / "B.sfc"
    assert find_titled(lib, b, "B") is None


def test_a_game_folder_is_still_matched_by_its_title(lib):
    cue = write(lib / "psx" / "Some Game" / "Disc 1.cue")
    art = write(lib / "psx" / "images" / "Some Game-thumb.png", PNG)
    assert find_titled(lib, cue, "Some Game") == art.resolve()
    deep = write(lib / "xbox360" / "Arcade/Content/Profile/Title/00007000/Header")
    cover = write(lib / "downloaded_media/xbox360/covers/Arcade.png", PNG)
    assert find_titled(lib, deep, "Arcade") == cover.resolve()


def test_art_where_scrape_media_saved_it_is_found(lib):
    # Scrape media names the ES-DE system after the ROM's own folder.
    rom = write(lib / "snes" / "USA" / "Game.sfc")
    write(lib / "snes" / "USA" / "Other.sfc")
    art = write(lib / "downloaded_media" / "USA" / "covers" / "Game.png", PNG)
    assert find_titled(lib, rom, "Game") == art.resolve()


def test_an_exact_name_wins_over_a_case_folded_one():
    listing = folder_covers._Folded()
    listing.add("Game-thumb.png", "Game-thumb.png")
    listing.add("game-thumb.png", "game-thumb.png")
    assert listing.best("game-thumb.png") == "game-thumb.png"
    assert listing.best("Game-thumb.png") == "Game-thumb.png"
    assert listing.best("GAME-THUMB.PNG") == "Game-thumb.png"     # fallback: first seen


@pytest.mark.skipif(os.name == "nt", reason="needs a case-sensitive filesystem")
def test_games_differing_only_in_case_keep_their_own_covers(lib):
    upper = write(lib / "snes" / "Game.sfc")
    if upper.with_name("game.sfc").exists():
        pytest.skip("needs a case-sensitive filesystem")
    lower = write(lib / "snes" / "game.sfc")
    write(lib / "snes" / "a.png", PNG)
    write(lib / "snes" / "b.png", JPG)
    write(lib / "snes" / "gamelist.xml",
          b"<gameList><game><path>./Game.sfc</path><image>./a.png</image></game>"
          b"<game><path>./game.sfc</path><image>./b.png</image></game></gameList>")
    assert find_titled(lib, upper, "Game").name == "a.png"
    assert find_titled(lib, lower, "game").name == "b.png"


@pytest.mark.parametrize(("platform", "kept"), [("linux", True), ("win32", False)])
def test_a_colon_in_a_gamelist_path_is_refused_only_on_windows(monkeypatch, platform, kept):
    monkeypatch.setattr(folder_covers.sys, "platform", platform)
    assert bool(folder_covers._relative("./Zelda: Link.gba")) is kept
    assert folder_covers._relative("C:/art.png") == ""
    assert folder_covers._relative("../art.png") == ""


@pytest.mark.skipif(os.name == "nt", reason="Windows file names cannot hold a colon")
def test_a_rom_with_a_colon_in_its_name_gets_its_cover(lib):
    rom = write(lib / "gba" / "Zelda: Link.gba")
    art = write(lib / "gba" / "images" / "Zelda: Link-thumb.png", PNG)
    assert find_titled(lib, rom, "Zelda: Link") == art.resolve()
    listed = write(lib / "gba" / "Metroid: Fusion.gba")
    front = write(lib / "gba" / "media" / "front.png", PNG)
    write(lib / "gba" / "gamelist.xml",
          b"<gameList><game><path>./Metroid: Fusion.gba</path>"
          b"<image>./media/front.png</image></game></gameList>")
    assert find_titled(lib, listed, "Metroid: Fusion") == front.resolve()


def test_a_utf16_gamelist_cannot_slip_an_entity_past_the_guard(lib):
    from romarr import scrape_media
    xml = ('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE g [<!ENTITY art "./a.png">]>'
           '<gameList><game><path>./Game.sfc</path><image>&art;</image></game></gameList>')
    raw = xml.encode("utf-16-le")
    with pytest.raises(ValueError):
        scrape_media.parse_gamelist(raw.decode("utf-8", errors="replace"))
    rom = write(lib / "snes" / "Game.sfc")
    write(lib / "snes" / "a.png", PNG)
    write(lib / "snes" / "gamelist.xml", raw)
    assert find_titled(lib, rom, "Game") is None


def test_openapi_documents_the_cover_key_and_image_responses():
    from romarr import openapi
    op = openapi.spec()["paths"]["/api/v1/library/cover"]["get"]
    key = next(p for p in op["parameters"] if p["name"] == "key")
    assert key["in"] == "query" and key["required"] is True
    assert set(op["responses"]["200"]["content"]) == {"image/png", "image/jpeg", "image/gif",
                                                      "image/webp"}
    assert "404" in op["responses"]


def test_the_shared_cover_index_is_created_once(tmp_path, lib):
    service = make_service(tmp_path, lib, [])
    barrier = threading.Barrier(8)
    seen = []

    def grab():
        barrier.wait()
        seen.append(service._folder_cover_index())

    threads = [threading.Thread(target=grab) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len({id(index) for index in seen}) == 1


@pytest.mark.parametrize(("extra", "accepted"), [(0, True), (1, False)])
def test_cover_size_boundary(lib, extra, accepted):
    art = write(lib / "snes/images/Game-thumb.png", PNG)
    with art.open("r+b") as image:
        image.truncate(folder_covers.MAX_IMAGE_BYTES + extra)
    result = folder_covers.read_image(art, (lib.resolve(),))
    assert (result is not None) is accepted
    if accepted:
        assert len(result[0]) == folder_covers.MAX_IMAGE_BYTES


def test_old_manual_import_cover_follows_exact_destination(tmp_path, lib):
    from romarr.store import Event
    renamed = write(lib / "snes/Chrono Trigger (USA).sfc")
    unrelated = write(lib / "snes/Another.sfc")
    service = make_service(tmp_path, lib, [folder_game(renamed), folder_game(unrelated)])
    service.store.set_game_identity("snes", "Chrono", {
        "title": "Chrono Trigger", "cover_url": "https://covers.example/chrono.png",
    })
    service.store.record(Event(kind="imported", platform="snes", game="Chrono",
                               detail=f"manual import (verified): {renamed} (copy) "))
    assert service.folder_cover_url(folder_game(renamed)) == "https://covers.example/chrono.png"
    assert service.folder_cover_url(folder_game(unrelated)) == ""


def test_old_import_with_ambiguous_method_marker_is_not_indexed(tmp_path, lib):
    from romarr.store import Event
    unrelated = write(lib / "snes/Other.sfc")
    imported = write(lib / "snes/Other.sfc (copy) (USA).sfc")
    service = make_service(tmp_path, lib, [folder_game(unrelated), folder_game(imported)])
    service.store.set_game_identity("snes", "Old Title", {
        "title": "Old Title", "cover_url": "https://covers.example/old-title.png",
    })
    service.store.record(Event(kind="imported", platform="snes", game="Old Title",
                               detail=f"manual import (verified): {imported} (copy)"))
    assert service.folder_cover_url(folder_game(unrelated)) == ""
    assert service._cover_import_alias(str(imported), "snes") == ""


def test_cover_budget_survives_restart(tmp_path, lib, monkeypatch):
    monkeypatch.setattr(folder_covers.CoverLookup, "DAILY_BUDGET", 1)
    for n in range(2):
        game = xbox_game(lib, f"Game {n}", f"Game {n}.iso")
        service = make_service(tmp_path, lib, [game])
        service.metadata = FakeMetadata({})
        service.library_view(limit=10)
        assert service._cover_lookups.wait(5)
        assert len(service.metadata.asked) == 1 - n
        service.close()


def test_cover_shutdown_cancels_queued_and_flushes():
    seen, saves = [], []
    started, release = threading.Event(), threading.Event()

    def lookup(job):
        started.set()
        release.wait(10)
        seen.append(job)
        return folder_covers.LOOKED_UP

    worker = folder_covers.CoverLookup(lookup, pause=60, flush=lambda: saves.append(1))
    try:
        assert worker.request("a", {"n": 1}) and started.wait(5)
        assert worker.request("b", {"n": 2})
        worker.close(timeout=0)
        assert not worker.request("c", {})
    finally:
        release.set()
    worker.close()
    assert worker.wait(1) and seen == [{"n": 1}] and saves == [1]


def test_a_looked_up_game_gets_its_year_and_genres_on_the_next_scan(tmp_path, lib):
    """Background identity writes preserve the current snapshot until a scan."""
    from romarr.metadata import GameInfo

    class Provider(FakeMetadata):
        def identify(self, **kwargs):
            self.asked.append(kwargs.get("filename"))
            return GameInfo(title="Burnout Paradise", cover_url="https://img/burnout.jpg",
                            released="2008-01-22", genres=["Racing"])

    game = xbox_game(lib, "Burnout Paradise", "Burnout Paradise/default.xex")
    service = make_service(tmp_path, lib, [game])
    service.metadata = Provider({})
    before = service._library_cache
    service._library_force = False
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)      # returns after the worker's final flush
    assert service._library_cache is before
    assert service._library_force
    generation = getattr(service, "_library_generation", 0)
    service._publish_if_current(generation, service._with_identities([game]), "", partial=False)
    [row] = service._library_cache[0]
    assert (row.year, row.genres) == (2008, ("Racing",))
    service.close()


def test_a_miss_from_older_identification_is_asked_again(tmp_path, lib):
    """`fifa14` missed before glued numbers were split; with the same search
    term the miss would have stood for 14 days after the fix shipped."""
    game = xbox_game(lib, "fifa14", "fifa14.iso")
    service = make_service(tmp_path, lib, [game])
    service.metadata = FakeMetadata({})
    service.store.note_cover_miss("xbox360", "fifa14", time.time(), "fifa14", revision=0)
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)
    assert [t for t, _ in service.metadata.asked] == ["fifa14"]   # older revision: asked again
    assert service.store.cover_lookup("xbox360", "fifa14")["revision"] == service.COVER_LOOKUP_REVISION
    service.library_view(limit=10)
    assert service._cover_lookups.wait(5)
    assert len(service.metadata.asked) == 1                       # this revision's miss stands


def test_disk_art_lookup_keeps_title_only_metadata(tmp_path, lib):
    from romarr.metadata import GameInfo

    game = folder_game(write(lib / "snes/Example.sfc"))
    service = make_service(tmp_path, lib, [game])
    service.metadata = type("Metadata", (), {
        "identify_checked": lambda self, **kwargs: (
            GameInfo(title="Example", released="2000-01-01"), set())
    })()
    job = {"platform": "snes", "name": "Example", "filename": "Example.sfc",
           "term": "example", "has_disk_art": True}
    assert service._cover_lookup(job) == folder_covers.LOOKED_UP
    assert service.store.game_meta("snes", "Example")["identity"]["released"] == "2000-01-01"
    assert not service.store.cover_lookup("snes", "Example")
    assert not service.store.merge_cover_identity("snes", ("Example",), {
        "title": "Different match", "released": "1999-01-01"
    }, allow_title_only=True)
    service.close()
