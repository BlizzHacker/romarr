"""Folder-library covers read back from scraped art on disk, and served safely."""
from __future__ import annotations

import os
import threading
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


def test_new_art_is_seen_after_the_directory_changes(lib):
    index = folder_covers.CoverIndex()
    rom = write(lib / "snes" / "Game.sfc")
    (lib / "snes" / "images").mkdir()
    assert index.find(rom, lib, lib / "downloaded_media") is None
    art = write(lib / "snes" / "images" / "Game-thumb.png", PNG)
    stamp = (lib / "snes" / "images").stat().st_mtime_ns + 10_000_000
    os.utime(lib / "snes" / "images", ns=(stamp, stamp))
    assert index.find(rom, lib, lib / "downloaded_media") == art.resolve()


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
