"""Xbox 360 games arrive as folder layouts, not only as disc images.

A modded (RGH/JTAG) console boots Games on Demand packages, Xbox Live Arcade
packages and extracted `default.xex` folders from its hard drive, and Xenia
opens the same three. None of them has an extension to recognise, and none
works once flattened: a GoD header finds its `Data0000` parts only at
`<TitleID>/00007000/<id>.data/`. These tests pin both halves -- that the
layouts are recognised as games, and that they land with their layout intact.
"""

from __future__ import annotations

import dataclasses
import zipfile
from pathlib import Path

import pytest

from romarr.library import import_rom
from romarr.platforms import by_slug
from romarr.selection import pick_all_rom_sets, pick_rom_set

X360 = by_slug("xbox360")
PSX = by_slug("psx")

GOD_HEADER = "4D5307E6/00007000/0E2B9F1D3C9A4B6E8F00112233445566778899AA"
GOD_DATA = [f"{GOD_HEADER}.data/Data{n:04d}" for n in range(3)]
XBLA_PACKAGE = "584108A9/000D0000/8B2D1E4F6A0C3E5B7D9F1A2C4E6B8D0F1A3C5E7B9D"


#: STFS content types, as an Xbox 360 package header states them at 0x344.
XBLA_TYPE, DLC_TYPE, TITLE_UPDATE_TYPE = 0x000D0000, 0x00000002, 0x000B0000


def stfs(content_type: int = XBLA_TYPE, size: int = 4096) -> bytes:
    """A file with a minimal Xbox 360 package header: magic and content type."""
    head = bytearray(max(size, 0x348))
    head[:4] = b"LIVE"
    head[0x344:0x348] = content_type.to_bytes(4, "big")
    return bytes(head)


def _filler(name: str, size: int, fill: bytes = b"\x00") -> bytes:
    """A test file's bytes: a real package header for a content-ID name."""
    leaf = name.rsplit("/", 1)[-1]
    if "." not in leaf and len(leaf) >= 32:
        return stfs(XBLA_TYPE, size)
    return fill * size


def make_zip(path: Path, members: dict[str, bytes]) -> Path:
    """Write an in-test archive with the given member names and bytes."""
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return path


# --- recognising the layouts ------------------------------------------------

def test_a_god_package_is_one_set_with_its_data_parts():
    names = [f"Halo 3 (USA)/{GOD_HEADER}",
             *(f"Halo 3 (USA)/{part}" for part in GOD_DATA),
             "Halo 3 (USA)/readme.nfo"]

    got = pick_rom_set(names, X360)

    assert got.primary == f"Halo 3 (USA)/{GOD_HEADER}"
    assert set(got.members) == {f"Halo 3 (USA)/{GOD_HEADER}",
                                *(f"Halo 3 (USA)/{part}" for part in GOD_DATA)}
    assert got.layout_root == "Halo 3 (USA)"
    assert got.is_multi_file


def test_a_god_package_at_the_top_of_the_download_has_an_empty_root():
    got = pick_rom_set([GOD_HEADER, *GOD_DATA], X360)

    assert got.primary == GOD_HEADER
    assert got.layout_root == ""


def test_an_xbla_package_is_a_folder_even_though_it_is_one_file():
    got = pick_rom_set([XBLA_PACKAGE], X360)

    assert got.primary == XBLA_PACKAGE
    assert got.members == (XBLA_PACKAGE,)
    assert got.is_multi_file


def test_a_multi_disc_god_game_stays_one_game_with_its_update():
    disc2 = "4D5307E6/00007000/1F00000000000000000000000000000000000002"
    update = "4D5307E6/000B0000/TU_16L61V6_0000008000000.00000000000O1"
    names = [GOD_HEADER, *GOD_DATA, disc2, f"{disc2}.data/Data0000", update]

    sets = pick_all_rom_sets(names, X360)

    assert len(sets) == 1
    assert set(sets[0].members) == set(names)


def test_two_titles_in_one_download_are_two_games():
    other = "41560817/00007000/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    names = [GOD_HEADER, *GOD_DATA, other, f"{other}.data/Data0000"]

    sets = pick_all_rom_sets(names, X360)

    assert sorted(s.primary for s in sets) == sorted([GOD_HEADER, other])


def test_a_bare_god_header_beside_its_data_folder_is_a_game():
    """Many RGH releases drop the TitleID/00007000 folders.

    Taken from a real release: `<Game>/<header>` and `<header>.data/Data####`
    with box art and a readme beside them, and nothing else.
    """
    folder = "Forza Horizon 2 Presents Fast & Furious"
    header = f"{folder}/CE244B3FDB40B753497B43F6F2C90D4C4D"
    parts = [f"{header}.data/Data{n:04d}" for n in range(3)]

    got = pick_rom_set([header, *parts, "O que é Semear (Seed).jpg",
                        "IMPORTANTE!.txt"], X360)

    assert got.primary == header
    assert set(got.members) == {header, *parts}
    assert got.layout_root == folder


def test_bare_god_headers_in_one_folder_are_one_multi_disc_game():
    disc1, disc2 = "Game/AAAA1111", "Game/BBBB2222"
    names = [disc1, f"{disc1}.data/Data0000", disc2, f"{disc2}.data/Data0000"]

    sets = pick_all_rom_sets(names, X360)

    assert len(sets) == 1
    assert set(sets[0].members) == set(names)


def test_a_file_with_an_extension_is_not_a_bare_god_header():
    """Only an extensionless header owns a `.data` folder."""
    assert pick_rom_set(["notes.txt", "notes.txt.data/Data0000"], X360) is None


def test_a_bare_god_zip_lands_under_its_game_folder(tmp_path):
    downloads, lib = tmp_path / "dl", tmp_path / "lib"
    downloads.mkdir()
    header = "Forza Horizon 2/CE244B3FDB40B753497B43F6F2C90D4C4D"
    make_zip(downloads / "FH2 (RGH).zip",
             {header: b"LIVE" + b"\x00" * 4092,
              f"{header}.data/Data0000": b"\x01" * 4096,
              "readme.txt": b"hi"})

    [result] = import_rom(downloads / "FH2 (RGH).zip", X360, lib)

    assert result.ok, result.reason
    assert result.destination == lib / "xbox360" / "Forza Horizon 2"
    landed = sorted(p.relative_to(result.destination).as_posix()
                    for p in result.destination.rglob("*") if p.is_file())
    assert landed == ["CE244B3FDB40B753497B43F6F2C90D4C4D",
                      "CE244B3FDB40B753497B43F6F2C90D4C4D.data/Data0000"]


def test_an_extracted_xex_folder_is_one_set_rooted_at_its_folder():
    names = ["Gears of War/default.xex", "Gears of War/media/level1.xzp",
             "Gears of War/$SystemUpdate/su20076000_00000000",
             "Gears of War/nxeart", "Gears of War/info.nfo"]

    got = pick_rom_set(names, X360)

    assert got.primary == "Gears of War/default.xex"
    assert got.layout_root == "Gears of War"
    assert set(got.members) == set(names) - {"Gears of War/info.nfo"}


def test_a_nested_executable_belongs_to_the_outer_game():
    names = ["Game/default.xex", "Game/sub/default.xex", "Game/data.bin"]

    sets = pick_all_rom_sets(names, X360)

    assert len(sets) == 1
    assert sets[0].primary == "Game/default.xex"


def test_an_iso_still_wins_over_a_layout():
    """A release that ships an ISO imports exactly as it did before."""
    got = pick_rom_set(["Halo 3.iso", GOD_HEADER, *GOD_DATA], X360)

    assert got.primary == "Halo 3.iso"
    assert got.layout_root is None


def test_a_plain_iso_is_unchanged():
    got = pick_rom_set(["Halo 3 (USA).iso", "readme.nfo"], X360)

    assert got.members == ("Halo 3 (USA).iso",)
    assert not got.is_multi_file


def test_other_platforms_do_not_see_xbox_layouts():
    assert pick_rom_set([GOD_HEADER, *GOD_DATA], PSX) is None


def test_a_hex_folder_outside_a_content_type_is_not_a_package():
    assert pick_rom_set(["4D5307E6/notes/thing"], X360) is None


# --- importing them ----------------------------------------------------------

def test_a_god_zip_lands_with_its_layout(tmp_path):
    downloads, lib = tmp_path / "dl", tmp_path / "lib"
    downloads.mkdir()
    make_zip(downloads / "Halo 3 (USA) [GOD].zip",
             {GOD_HEADER: b"LIVE" + b"\x00" * 4092,
              **{part: b"\x01" * 4096 for part in GOD_DATA},
              "readme.nfo": b"hi"})

    [result] = import_rom(downloads / "Halo 3 (USA) [GOD].zip", X360, lib)

    assert result.ok, result.reason
    assert result.destination == lib / "xbox360" / "Halo 3 (USA) [GOD]"
    landed = sorted(p.relative_to(result.destination).as_posix()
                    for p in result.destination.rglob("*") if p.is_file())
    assert landed == sorted([GOD_HEADER, *GOD_DATA])


def test_an_xex_folder_lands_under_its_own_name(tmp_path):
    downloads, lib = tmp_path / "dl", tmp_path / "lib"
    game = downloads / "release" / "Gears of War"
    (game / "media").mkdir(parents=True)
    (game / "default.xex").write_bytes(b"XEX2" + b"\x00" * 1020)
    (game / "media" / "level1.xzp").write_bytes(b"\x02" * 2048)

    [result] = import_rom(downloads / "release", X360, lib)

    assert result.ok, result.reason
    assert result.destination == lib / "xbox360" / "Gears of War"
    assert (result.destination / "default.xex").is_file()
    assert (result.destination / "media" / "level1.xzp").is_file()


def test_an_xbla_package_lands_in_its_title_folder(tmp_path):
    downloads, lib = tmp_path / "dl", tmp_path / "lib"
    downloads.mkdir()
    make_zip(downloads / "Braid (XBLA).zip", {XBLA_PACKAGE: b"LIVE" + b"\x00" * 4092})

    [result] = import_rom(downloads / "Braid (XBLA).zip", X360, lib)

    assert result.ok, result.reason
    assert (result.destination / XBLA_PACKAGE).is_file()


# --- review findings on #698 -------------------------------------------------

def test_an_xex_folder_keeps_its_own_text_and_image_files():
    """Only release metadata is dropped; a game's own files of any type stay."""
    names = ["Game/default.xex", "Game/config.txt", "Game/media/loading.png",
             "Game/release.nfo", "Game/release.sfv"]

    got = pick_rom_set(names, X360)

    assert set(got.members) == {"Game/default.xex", "Game/config.txt",
                                "Game/media/loading.png"}


def test_two_title_ids_at_the_top_of_a_download_land_in_two_folders(tmp_path):
    downloads, lib = tmp_path / "dl", tmp_path / "lib"
    downloads.mkdir()
    other = "41560817/00007000/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    make_zip(downloads / "Pack.zip", {
        GOD_HEADER: b"LIVE" + b"\x00" * 4092,
        f"{GOD_HEADER}.data/Data0000": b"\x01" * 4096,
        other: b"LIVE" + b"\x00" * 4092,
        f"{other}.data/Data0000": b"\x01" * 4096,
    })

    results = import_rom(downloads / "Pack.zip", X360, lib)

    assert all(r.ok for r in results), [r.reason for r in results]
    assert sorted(r.destination.name for r in results) == [
        "Pack [41560817]", "Pack [4D5307E6]"]


def test_a_profile_folder_is_not_used_as_the_game_name():
    from romarr.library import multi_file_set_name

    got = pick_rom_set([f"Content/0000000000000000/{GOD_HEADER}",
                        f"Content/0000000000000000/{GOD_DATA[0]}"], X360)

    assert multi_file_set_name(got, Path("Halo 3 [GOD]"), X360) == "Halo 3 [GOD]"


def test_the_preview_shows_the_folder_the_import_writes(tmp_path):
    from romarr.import_intent import preview_import

    download = tmp_path / "dl" / "release"
    game = download / "Gears of War"
    game.mkdir(parents=True)
    (game / "default.xex").write_bytes(b"XEX2" + b"\x00" * 1020)
    lib = tmp_path / "lib"

    [item] = preview_import(download, X360, lib)["items"]
    [result] = import_rom(download, X360, lib)

    assert result.ok, result.reason
    assert Path(item["destination"]) == result.destination


def test_selected_title_matches_its_preview(tmp_path):
    from romarr.import_intent import preview_import

    lib = tmp_path / "library"
    archive = make_zip(tmp_path / "Pack.zip", {
        GOD_HEADER: b"LIVE", GOD_DATA[0]: b"data", XBLA_PACKAGE: b"LIVE",
    })
    selected = [GOD_HEADER]
    preview = preview_import(archive, X360, lib, selected_primaries=selected)
    item = next(i for i in preview["items"] if i["primary"] == GOD_HEADER)
    [result] = import_rom(archive, X360, lib, selected_primaries=selected)
    assert result.ok, result.reason
    assert Path(item["destination"]) == result.destination == lib / "xbox360" / "Pack"


def test_bare_package_inside_data_named_parent():
    header = "Games.data/Game/AAAABBBB"
    members = [header, f"{header}.data/Data0000", f"{header}.data/Data0001"]
    [game] = pick_all_rom_sets([*members, "Games.data/Game/cover.jpg"], X360)
    assert game.primary == header
    assert set(game.members) == set(members)


def test_layout_path_policy_accepts_only_relative_components():
    from romarr.library import _validate_layout_path

    _validate_layout_path("Games.data/Example Game")
    for component in ("", ".", "..", "C:", "Game. ", "/", "Game/./media", "Game/../media"):
        with pytest.raises(ValueError, match="unsafe layout path"):
            _validate_layout_path(component)


@pytest.mark.parametrize(("primary", "asset", "name"), [
    ("./Game/default.xex", "Game/media/readme.txt", "Game"),
    ("./default.xex", "./media/readme.txt", "Pack"),
])
def test_xex_zip_accepts_leading_dot_prefix(tmp_path, primary, asset, name):
    from romarr.import_intent import preview_import

    archive = make_zip(tmp_path / "Pack.zip", {primary: b"XEX2", asset: b"asset"})
    lib = tmp_path / "lib"
    [item] = preview_import(archive, X360, lib)["items"]
    [result] = import_rom(archive, X360, lib)
    assert item["primary"] == primary
    assert result.ok, result.reason
    assert Path(item["destination"]) == result.destination == lib / "xbox360" / name
    assert (result.destination / "default.xex").read_bytes() == b"XEX2"
    assert (result.destination / "media" / "readme.txt").read_bytes() == b"asset"


# --- the folder library lists what was imported -----------------------------

def _folder_library(root: Path, files: dict[str, int], **config):
    """A folder library over `root` holding `files` of the given sizes."""
    from romarr.libraries import FolderConfig, FolderLibrary

    for name, size in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_filler(name, size))
    return FolderLibrary(FolderConfig(root=str(root), **config))


def test_the_library_lists_a_god_game_by_its_header(tmp_path):
    folder = "xbox360/Halo 3 (USA) [GOD]"
    lib = _folder_library(tmp_path, {
        f"{folder}/{GOD_HEADER}": 4096,
        **{f"{folder}/{part}": 8192 for part in GOD_DATA},
        "xbox360/Sonic.iso": 4096,
    })

    games = {g.name: g for g in lib.games()}

    assert set(games) == {"Halo 3 (USA) [GOD]", "Sonic"}
    assert games["Halo 3 (USA) [GOD]"].platform == "xbox360"
    assert games["Halo 3 (USA) [GOD]"].file_name == GOD_HEADER.rsplit("/", 1)[-1]


def test_the_library_lists_bare_god_and_xbla_games(tmp_path):
    bare = "xbox360/Forza Horizon 2/CE244B3FDB40B753497B43F6F2C90D4C4D"
    lib = _folder_library(tmp_path, {
        bare: 4096, f"{bare}.data/Data0000": 8192,
        f"xbox360/Braid/{XBLA_PACKAGE}": 4096,
    })

    assert sorted(g.name for g in lib.games()) == ["Braid", "Forza Horizon 2"]


def test_the_library_launches_an_xex_game_from_default_xex(tmp_path):
    """Not from whichever `.xex` is largest."""
    lib = _folder_library(tmp_path, {
        "xbox360/Gears of War/default.xex": 1024,
        "xbox360/Gears of War/media/movie.xex": 9000,
    })

    [game] = lib.games()

    assert game.name == "Gears of War"
    assert game.file_name == "default.xex"


def test_an_extensionless_file_is_still_not_a_game_by_itself(tmp_path):
    lib = _folder_library(tmp_path, {"xbox360/Stuff/README": 100,
                                     "snes/Mario/LICENSE": 100})

    assert lib.games() == []


def test_package_header_detection_is_xbox_only_and_honors_overrides(tmp_path):
    lib = _folder_library(tmp_path, {
        "roms/360-custom/Arcade/000D0000/PACKAGE": 4096,
        "snes/Mario/README": 100,
        "snes/Mario/README.data/asset": 100,
        "snes/Mario/000D0000/other": 100,
        "xbox360/Stuff/000D0000/README": 100,
        "snes/Real.sfc": 4096,
    }, platform_folders={"xbox360": "roms/360-custom", "snes": "xbox360"})
    assert {(game.name, game.platform) for game in lib.games()} == {
        ("Arcade", "xbox360"), ("Real", "snes"),
    }


def test_package_probe_read_failure_makes_scan_incomplete(tmp_path, monkeypatch):
    from romarr.libraries import FolderScanError

    header = "xbox360/Arcade/PACKAGE"
    lib = _folder_library(tmp_path, {header: 4096, f"{header}.data/Data0000": 8192})
    original = Path.lstat

    def lstat(path, *args, **kwargs):
        if path == tmp_path / f"{header}.data":
            raise PermissionError("simulated read error")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(FolderScanError) as exc:
        list(lib.iter_games())
    assert exc.value.folder_failures == ("PermissionError",)


# --- bare XBLA packages: one STFS file, no folders, no `.data` ----------------

BARE_XBLA = "Castlevania HD/652844FE3155A56E8CE9CA6EF3D78208784BB55558"


def test_a_bare_xbla_package_is_a_game():
    """From a real release: the package sits alone in a game folder.

    No `<TitleID>/000D0000/` folders and no `.data` part, beside the release's
    own cover art, readme and shortcut.
    """
    got = pick_rom_set([BARE_XBLA, "O que é Semear (Seed).jpg",
                        "IMPORTANTE!.txt", "Mais Jogos Para Xbox 360 Aqui .url"], X360)

    assert got.primary == BARE_XBLA
    assert got.members == (BARE_XBLA,)
    assert got.layout_root == "Castlevania HD"


def test_a_short_hex_name_alone_is_not_a_package():
    """Without a `.data` folder, only a full-length content ID counts."""
    assert pick_rom_set(["Game/DEADBEEF", "Game/CAFEBABE00112233"], X360) is None


def test_a_bare_xbla_zip_imports_under_its_game_folder(tmp_path):
    downloads, lib = tmp_path / "dl", tmp_path / "lib"
    downloads.mkdir()
    make_zip(downloads / "Castlevania HD (XBLA).zip",
             {BARE_XBLA: stfs(), "IMPORTANTE!.txt": b"hi"})

    [result] = import_rom(downloads / "Castlevania HD (XBLA).zip", X360, lib)

    assert result.ok, result.reason
    assert result.destination == lib / "xbox360" / "Castlevania HD"
    assert [p.name for p in result.destination.iterdir()] == [BARE_XBLA.rsplit("/", 1)[1]]


def test_a_bare_xbla_zip_inside_a_download_folder_is_imported(tmp_path):
    download = tmp_path / "downloads"
    download.mkdir()
    make_zip(download / "Castlevania HD.zip", {BARE_XBLA: stfs()})
    results = import_rom(download, X360, tmp_path / "library")
    assert len(results) == 1 and results[0].ok


def test_the_library_lists_a_bare_xbla_package(tmp_path):
    lib = _folder_library(tmp_path, {f"xbox360/{BARE_XBLA}": 4096,
                                     "snes/Thing/652844FE3155A56E8CE9CA6EF3D78208784BB55558": 4096})

    assert [(g.name, g.platform) for g in lib.games()] == [("Castlevania HD", "xbox360")]


# --- DLC and title updates are never the game --------------------------------

RE0 = "Resident Evil Zero HD Remaster/43430842"
RE0_GOD = f"{RE0}/00007000/413DC07A91E2F8D22EBE"
RE0_DLC = f"{RE0}/00000002/46C80D1B96C09AC0241A306CF774AE3644C0863543"


def test_a_dlc_package_is_not_the_launch_file(tmp_path):
    """From a real release: an 8 MB DLC package beside a 45 KB GoD header.

    The DLC's content-ID name must not make it a game header, or the library
    launches the largest one -- the DLC.
    """
    lib = _folder_library(tmp_path, {
        f"xbox360/{RE0_GOD}": 4096,
        f"xbox360/{RE0_GOD}.data/Data0000": 8192,
        f"xbox360/{RE0_DLC}": 65536,
    })

    [game] = lib.games()

    assert game.name == "Resident Evil Zero HD Remaster"
    assert game.file_name == RE0_GOD.rsplit("/", 1)[1]


def test_a_dlc_only_download_is_not_a_game():
    assert pick_rom_set([RE0_DLC], X360) is None
    assert pick_rom_set(["Pack/000B0000/" + "A" * 40], X360) is None


def test_a_god_game_keeps_its_dlc_when_imported():
    got = pick_rom_set([RE0_GOD, f"{RE0_GOD}.data/Data0000", RE0_DLC], X360)

    assert got.primary == RE0_GOD
    assert RE0_DLC in got.members


# --- media for folder games -------------------------------------------------

GOD = "Forza Horizon 2/CE244B3FDB40B753497B43F6F2C90D4C4D"

def _scrape_service(tmp_path, files: dict[str, int]):
    """A folder library with media scraping on, read from real files."""
    from romarr.app import ROMarr

    library = tmp_path / "roms"
    for rel, size in files.items():
        path = library / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_filler(rel, size, b"x"))
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                      "LIBRARY_PATH": str(library)})
    service.store.put_item("libraries", {"id": "shelf", "name": "Shelf", "type": "folder",
                                         "enable": True, "path": str(library),
                                         "is_default": True, "scrape_media": "legacy"})
    service.reload_libraries()
    [(_cfg, backend)] = service.game_libraries
    games = [dataclasses.replace(g, source="Shelf") for g in backend.games()]
    service._library_cache = (games, 0, "")
    return service, library


def test_scrape_media_keys_folder_games_on_their_folder(tmp_path):
    """GoD, bare XBLA and extracted XEX games are scraped, each under its own
    folder name, into the system's images folder and gamelist."""
    import xml.etree.ElementTree as ET

    from romarr import scrape_media

    service, library = _scrape_service(tmp_path, {
        f"xbox360/{GOD}": 4096, f"xbox360/{GOD}.data/Data0000": 8192,
        f"xbox360/{BARE_XBLA}": 4096,
        "xbox360/Halo 3/default.xex": 4096,
        "xbox360/Gears of War/default.xex": 4096,
    })
    preview = service.scrape_library_preview("shelf")
    assert sorted(item["title"] for item in preview["items"]) == [
        "Castlevania HD", "Forza Horizon 2", "Gears of War", "Halo 3"]

    rows = service._scrape_rows(service._scrape_library_cfg("shelf"))
    items = scrape_media.plan(rows, "legacy", ("cover",))
    identities = {"Halo 3": "halo", "Gears of War": "gears",
                  "Forza Horizon 2": "forza", "Castlevania HD": "cv"}
    fetched = {}

    def identify(item):
        key = identities[item["title"]]
        return {"title": item["title"], "cover_url": f"https://example.test/{key}"}

    def fetch(url):
        fetched[url] = True
        return b"\x89PNG\r\n\x1a\n" + url.encode().ljust(32, b"\0")

    state = scrape_media.run(items, identify, style="legacy", kinds=("cover",),
                             fetch=fetch, pause=0)
    assert state.saved == 4

    images = sorted(p.name for p in (library / "xbox360" / "images").iterdir())
    assert images == ["Castlevania HD-thumb.png", "Forza Horizon 2-thumb.png",
                      "Gears of War-thumb.png", "Halo 3-thumb.png"]
    paths = {g.findtext("thumbnail"): g.findtext("path") for g in
             ET.parse(library / "xbox360" / "gamelist.xml").getroot().iter("game")}
    assert paths["./images/Halo 3-thumb.png"] == "./Halo 3/default.xex"
    assert paths["./images/Castlevania HD-thumb.png"] == f"./{BARE_XBLA}"
    assert paths["./images/Forza Horizon 2-thumb.png"] == f"./{GOD}"
    assert not list(library.rglob("default-*"))
    assert not (library / "xbox360" / "Halo 3" / "images").exists()


def test_exported_gamelist_points_into_the_game_folder(tmp_path):
    from romarr import frontends

    service, _ = _scrape_service(tmp_path, {
        f"xbox360/{GOD}": 4096, f"xbox360/{GOD}.data/Data0000": 8192})
    [row] = service.frontend_rows("xbox360")
    xml = frontends.to_gamelist([row])
    assert f"<path>./{GOD}</path>" in xml


# --- scoring: the platform's own name is platform evidence -------------------

def _release(title: str):
    from romarr.selection import Release
    return Release(title=title, size=5_000_000_000, seeders=10, categories=(1000,),
                   download_url="https://example.test/t", protocol="torrent")


#: Real Xbox 360 release titles from a live search, frozen. Each names the
#: console one way or another; none carries an extension.
REAL_X360_RELEASES = [
    ("Forza Horizon 2", "Forza Horizon 2  Xbox 360 (2014) [JTAG RGH]"),
    ("Forza Horizon 2", "Forza Horizon 2 - Xbox 360 (2014) [JTAG-RGH]"),
    ("Forza Horizon 2", "Forza.Horizon.2.XBOX360-iMARS"),
    ("Call of Duty Black Ops II", "Call Of Duty Black ops II (Xbox 360)(Jtag/RGH)(GoD)"),
    ("FIFA 16", "fifa 16 xbox 360 rf"),
    ("Sonic the Hedgehog", "sonic-the-hedgehog-2006-xbox-360"),
    ("NBA 2K18", "NBA 2K18 (Xbox360)"),
    ("BioShock Infinite", "BioShock Infinite (XBOX360) JTAG-RGH"),
    ("BioShock Infinite", "BioShock.Infinite.XBOX360-COMPLEX"),
]


@pytest.mark.parametrize(("wanted", "title"), REAL_X360_RELEASES)
def test_naming_the_console_scores_the_same_however_it_is_spelled(wanted, title):
    """`Xbox 360` with a space used to count as no platform evidence at all
    (-40 and no +30), so it ranked 70 points under `XBOX360`."""
    from romarr.selection import judge

    got = judge(_release(title), wanted, X360)

    assert got.points == 90, got
    assert any("names Xbox 360" in why for _, why in got.reasons)


def test_spellings_of_one_release_rank_together():
    """The release a user actually grabbed ranked last among its own copies."""
    from romarr.selection import score

    titles = [t for want, t in REAL_X360_RELEASES if want == "Forza Horizon 2"]
    scores = {t: score(_release(t), "Forza Horizon 2", X360) for t in titles}

    assert len(set(scores.values())) == 1, scores


def test_a_platform_and_year_after_a_dash_is_not_a_subtitle():
    from romarr.selection import title_matches

    assert title_matches("Forza Horizon 2 - Xbox 360 (2014) [JTAG-RGH]", "Forza Horizon 2")
    assert title_matches("Sonic the Hedgehog - Xbox 360 (2006)", "Sonic the Hedgehog")
    assert title_matches("Resident Evil 5 - PlayStation 3 (2009)", "Resident Evil 5")


def test_a_real_subtitle_after_a_dash_still_rejects():
    from romarr.selection import title_matches

    assert not title_matches("Halo 3 - ODST (2009) [JTAG-RGH]", "Halo 3")
    assert not title_matches("Forza Horizon 2 - Storm Island (2014)", "Forza Horizon 2")
    assert not title_matches("Castlevania - Xbox Collection 2010", "Castlevania")


@pytest.mark.parametrize("pick", ["43430842/00000002", "43430842/00000002/46C80D1B96C09AC0241A306CF774AE3644C0863543",
                                  "43430842/000B0000"])
def test_manual_import_refuses_xbox360_add_on_content_picked_alone(tmp_path, pick):
    """Picked on its own, a DLC package looks like a bare XBLA game: the
    folder that marks it as DLC is the one being imported (seen on Unraid)."""
    from romarr.app import ROMarr

    library = tmp_path / "library"
    library.mkdir()
    release = tmp_path / "Resident Evil Zero HD Remaster"
    for rel in ("43430842/00000002/46C80D1B96C09AC0241A306CF774AE3644C0863543",
                "43430842/000B0000/TU00000001"):
        (release / rel).parent.mkdir(parents=True, exist_ok=True)
        (release / rel).write_bytes(b"LIVE" + b"\0" * 64)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(library)})
    service.store.put_item("libraries", {"type": "folder", "name": "Shelf",
                           "enable": True, "path": str(library), "is_default": True})
    service.reload_libraries()

    result = service.adopt(str(release / pick), "xbox360")

    assert result["ok"] is False and "DLC" in result["reason"]
    assert list(library.rglob("*")) == []


def test_is_xbox360_add_on_leaves_games_alone():
    from romarr.selection import is_xbox360_add_on

    assert is_xbox360_add_on("/x/43430842/00000002")
    assert is_xbox360_add_on(r"C:\x\43430842\000B0000\TU1")
    assert not is_xbox360_add_on("/x/43430842/00007000/HEADER")
    assert not is_xbox360_add_on("/x/Castlevania HD/652844FE0D0C7D7C5E8E0F3D4D3A1A2B3C4D5E6F58")
    assert not is_xbox360_add_on("/x/Resident Evil Zero HD Remaster")


def test_a_scene_repack_of_the_console_release_is_not_a_pc_repack():
    """`REPACK` is the scene's tag for a fixed re-release. Seen live: the
    best-seeded Forza Horizon 2 copy was rejected as "names another
    platform (repack)"."""
    from romarr.selection import judge, score

    plain = score(_release("Forza.Horizon.2.XBOX360-iMARS"), "Forza Horizon 2", X360)
    assert score(_release("Forza.Horizon.2.REPACK.XBOX360-iMARS"), "Forza Horizon 2", X360) == plain
    for pc in ("Forza Horizon 2 [FitGirl Repack]", "Forza Horizon 2 Repack",
               "Forza Horizon 2 XBOX360 FitGirl Repack", "Forza.Horizon.2.XBOX360.REPACK-DODI"):
        assert judge(_release(pc), "Forza Horizon 2", X360).points < 0, pc
    # Repacker names are words, not substrings: "Kaos" is a repacker, "Chaos" a title.
    chaos = score(_release("Chaos.Legion.REPACK.XBOX360-iMARS"), "Chaos Legion", X360)
    assert chaos == score(_release("Chaos.Legion.XBOX360-iMARS"), "Chaos Legion", X360)


# --- a bare package's own header decides what it is ---------------------------

PKG_A = "652844FE3155A56E8CE9CA6EF3D78208784BB55558"
PKG_B = "58410A4C0E7B9C2D1A3F5E6D7C8B9A0F1E2D3C4B5A"


def test_a_package_header_says_whether_it_is_a_game():
    from romarr.selection import xbox360_package_is_game

    assert xbox360_package_is_game(stfs(XBLA_TYPE)) is True
    assert xbox360_package_is_game(stfs(0x00007000)) is True           # Games on Demand
    assert xbox360_package_is_game(stfs(DLC_TYPE)) is False
    assert xbox360_package_is_game(stfs(TITLE_UPDATE_TYPE)) is False
    assert xbox360_package_is_game(b"\x00" * 0x400) is False           # not a package
    assert xbox360_package_is_game(None) is None                       # unreadable: names decide
    assert xbox360_package_is_game(b"LIVE") is None                    # too short to say


def test_two_bare_xbla_packages_import_as_two_games(tmp_path):
    """CodeRabbit on #706: both were one set, published as a single game."""
    downloads, lib = tmp_path / "dl", tmp_path / "lib"
    pack = downloads / "XBLA Pack"
    pack.mkdir(parents=True)
    (pack / PKG_A).write_bytes(stfs())
    (pack / PKG_B).write_bytes(stfs())

    sets = pick_all_rom_sets([PKG_A, PKG_B], X360)
    assert sorted(s.members for s in sets) == [(PKG_B,), (PKG_A,)]

    results = import_rom(pack, X360, lib)
    assert all(r.ok for r in results), [r.reason for r in results]
    assert len({r.destination for r in results}) == 2


def test_two_bare_xbla_packages_under_same_title_id_get_distinct_destinations(tmp_path):
    from romarr.library import multi_file_set_name

    groups = pick_all_rom_sets([f"12345678/Games/{name}" for name in (PKG_A, PKG_B)], X360)
    assert len(groups) == 2
    names = {multi_file_set_name(group, tmp_path / "download", X360, groups) for group in groups}
    assert names == {f"Games [{name}]" for name in (PKG_A, PKG_B)}


def test_two_xex_folders_with_one_executable_get_distinct_destinations(tmp_path):
    from romarr.library import multi_file_set_name

    groups = pick_all_rom_sets(["A/Sample/default.xex", "B/Sample/default.xex"], X360)
    assert len(groups) == 2
    names = {multi_file_set_name(group, tmp_path / "download", X360, groups) for group in groups}
    assert names == {"Sample [A - Sample]", "Sample [B - Sample]"}


def test_a_stripped_dlc_package_on_disk_is_not_a_game(tmp_path):
    """Named like an XBLA package but its header says DLC: never a game."""
    downloads, lib = tmp_path / "dl", tmp_path / "lib"
    release = downloads / "Castlevania HD DLC"
    release.mkdir(parents=True)
    (release / PKG_A).write_bytes(stfs(DLC_TYPE))

    results = import_rom(release, X360, lib)
    assert not any(r.ok for r in results)

    shelf = tmp_path / "shelf"
    (shelf / "xbox360" / "Castlevania HD").mkdir(parents=True)
    (shelf / "xbox360" / "Castlevania HD" / PKG_A).write_bytes(stfs(TITLE_UPDATE_TYPE))
    from romarr.libraries import FolderConfig, FolderLibrary
    assert FolderLibrary(FolderConfig(root=str(shelf))).games() == []


def test_a_library_needs_a_readable_header_for_a_bare_xbla_name(tmp_path):
    shelf = tmp_path / "shelf"
    folder = shelf / "xbox360" / "Sample Game"
    folder.mkdir(parents=True)
    package = folder / PKG_A
    package.write_bytes(b"LIVE")
    from romarr.libraries import FolderConfig, FolderLibrary
    lib = FolderLibrary(FolderConfig(root=str(shelf)))
    assert lib.games() == []
    package.write_bytes(stfs())
    assert [game.name for game in lib.games()] == ["Sample Game"]
