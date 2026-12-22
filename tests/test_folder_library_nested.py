"""Folder libraries: the platform is the folder under the root, a folder inside
a platform is one game, and an emulator's own storage is not a game (#324)."""
import os
from pathlib import Path

from romarr.libraries import FolderConfig, FolderLibrary

NCA = "6b37623b1b74cc73e13d1a13c0bb87d0.nca"


def library(root, *files, sizes=None):
    for rel in files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"r" * (sizes or {}).get(rel, 3))
    return FolderLibrary(FolderConfig(root=str(root)))


def platforms(lib):
    return {g.name: g.platform for g in lib.iter_games()}


def games(lib):
    return {g.name: g for g in lib.iter_games()}


def test_platform_is_the_folder_under_the_root_however_deep_the_file(tmp_path):
    lib = library(tmp_path, "switch/Zelda/update/Zelda v1.2.nsp", "nes/Contra.nes")
    assert platforms(lib) == {"Zelda": "switch", "Contra": "nes"}


def test_romm_roms_folder_is_not_a_platform(tmp_path):
    """RomM's library layout puts every platform under roms/."""
    lib = library(tmp_path, "roms/snes/Super Metroid.smc", "roms/gba/Advance Wars.gba",
                  "roms/dc/Shenmue/Shenmue.gdi", "roms/dc/Shenmue/track01.bin")
    assert platforms(lib) == {"Super Metroid": "snes", "Advance Wars": "gba",
                              "Shenmue": "dc"}


def test_a_file_at_the_root_has_no_platform(tmp_path):
    lib = library(tmp_path, "Loose.sfc")
    assert platforms(lib) == {"Loose": ""}


def test_a_disc_game_folder_is_one_game_launched_by_its_sheet(tmp_path):
    game = "dc/Shenmue (NA, Rev 1.003)"
    lib = library(tmp_path, f"{game}/track01.bin", f"{game}/track02.raw",
                  f"{game}/track03.bin", f"{game}/Shenmue v1.003 (1999)(Sega).gdi")
    found = games(lib)
    assert list(found) == ["Shenmue (NA, Rev 1.003)"], "dots in a title are not an extension"
    assert found["Shenmue (NA, Rev 1.003)"].file_name == "Shenmue v1.003 (1999)(Sega).gdi"
    assert found["Shenmue (NA, Rev 1.003)"].extension == ".gdi"
    assert lib.count() == 1


def test_a_switch_folder_with_update_and_dlc_is_one_game_launched_by_its_base(tmp_path):
    game = "switch/Sonic Mania + DLC [NSP]"
    base = f"{game}/Sonic Mania [01009aa000faa000][v0].nsp"
    lib = library(tmp_path, base, f"{game}/Sonic Mania [UPD][01009aa000faa800][v131].nsp",
                  f"{game}/Sonic Mania [Encore DLC][01009aa000fab001].nsp",
                  sizes={base: 50})
    found = games(lib)
    assert list(found) == ["Sonic Mania + DLC [NSP]"]
    assert found["Sonic Mania + DLC [NSP]"].local_path == str(tmp_path / base)
    assert found["Sonic Mania + DLC [NSP]"].platform == "switch"


def test_an_es_de_folder_named_like_a_file_loses_the_suffix(tmp_path):
    lib = library(tmp_path, "dos/Cosmic Spacehead.dos/CS.EXE", "dos/Cosmic Spacehead.dos/DATA/X.BIN")
    assert platforms(lib) == {"Cosmic Spacehead": "dos"}


def test_a_folder_of_separate_cartridges_stays_file_by_file(tmp_path):
    """`snes/USA/` is somebody's grouping, not a game called USA."""
    lib = library(tmp_path, "snes/USA/Super Metroid (USA).sfc",
                  "snes/USA/Chrono Trigger (USA).sfc", "nes/Hacks/Deep/Contra Hack.nes")
    assert platforms(lib) == {"Super Metroid (USA)": "snes",
                              "Chrono Trigger (USA)": "snes",
                              "Hacks": "nes"}
    assert lib.count() == 3


def test_revisions_of_one_cartridge_are_one_game(tmp_path):
    lib = library(tmp_path, "gba/Pokemon Emerald/Pokemon Emerald (USA).gba",
                  "gba/Pokemon Emerald/Pokemon Emerald (USA) [Rev 1].gba")
    assert platforms(lib) == {"Pokemon Emerald": "gba"}


def test_the_limit_counts_games_not_files(tmp_path):
    lib = library(tmp_path, *(f"dc/Game {i}/track0{t}.bin" for i in range(3) for t in range(1, 4)))
    assert len(lib.games(limit=2)) == 2
    assert lib.count() == 3


def test_switch_nand_content_inside_a_game_folder_is_not_a_game(tmp_path):
    game = "switch/Some Game [PC]"
    lib = library(tmp_path, f"{game}/Some Game.nsp",
                  f"{game}/user/nand/user/Contents/registered/00000000/{NCA}",
                  f"{game}/user/nand/system/Contents/registered/0000000C/{NCA}",
                  f"{game}/user/nand/user/Contents/placehld/{NCA}")
    found = games(lib)
    assert list(found) == ["Some Game [PC]"]
    assert found["Some Game [PC]"].file_name == "Some Game.nsp"
    assert lib.count() == 1


def test_hidden_folders_such_as_the_collection_spool_are_not_read(tmp_path):
    lib = library(tmp_path, ".romarr-collection-spool/job1/Chrono Trigger.sfc",
                  "snes/.trash/Old.sfc", "snes/Chrono Trigger.sfc")
    assert platforms(lib) == {"Chrono Trigger": "snes"}


def test_a_user_folder_named_registered_is_still_read(tmp_path):
    """Only the NAND store under Contents/ is skipped, not any folder of that name."""
    lib = library(tmp_path, "snes/registered/Super Metroid.smc",
                  "snes/registered/Chrono Trigger.smc")
    assert platforms(lib) == {"Super Metroid": "snes", "Chrono Trigger": "snes"}


def test_an_empty_game_folder_is_not_a_game(tmp_path):
    (tmp_path / "psx" / "Front Mission 3").mkdir(parents=True)
    lib = library(tmp_path, "psx/Front Mission 3/readme.txt", "psx/Other.chd")
    assert platforms(lib) == {"Other": "psx"}
    assert os.path.isdir(tmp_path / "psx" / "Front Mission 3")


# -- review follow-ups (CodeRabbit on #326) ------------------------------------

def test_zipped_cartridges_in_a_grouping_folder_stay_separate_games(tmp_path):
    lib = library(tmp_path, "snes/USA/Super Metroid (USA).zip",
                  "snes/USA/Chrono Trigger (USA).zip")
    assert platforms(lib) == {"Super Metroid (USA)": "snes", "Chrono Trigger (USA)": "snes"}


def test_zipped_revisions_of_one_cartridge_are_still_one_game(tmp_path):
    lib = library(tmp_path, "gba/Pokemon Emerald/Pokemon Emerald (USA).zip",
                  "gba/Pokemon Emerald/Pokemon Emerald (USA) [Rev 1].zip")
    assert platforms(lib) == {"Pokemon Emerald": "gba"}


def test_a_disc_game_folder_of_archives_is_still_one_game(tmp_path):
    lib = library(tmp_path, "psx/Final Fantasy VII/Final Fantasy VII (Disc 1).zip",
                  "psx/Final Fantasy VII/Final Fantasy VII (Disc 2).zip",
                  "psx/Final Fantasy VII/Bonus Disc.zip")
    assert platforms(lib) == {"Final Fantasy VII": "psx"}


def test_one_huge_directory_is_read_only_up_to_the_cap(tmp_path):
    lib = library(tmp_path, *(f"dos/Big Game/DATA/F{i}.EXE" for i in range(30)))
    lib.GAME_FOLDER_MAX_FILES = 10
    exts = lib._extensions()
    files = lib._game_files(tmp_path / "dos" / "Big Game", exts, [])
    assert len(files) == 10


def test_romm_platform_roms_layout_keeps_roms_as_a_container(tmp_path):
    """RomM's `<platform>/roms/<game>` layout: `roms` is not a game."""
    lib = library(tmp_path, "psx/roms/Tekken.chd", "psx/roms/Final Fantasy VII.chd",
                  "dc/roms/Shenmue/Shenmue.gdi", "dc/roms/Shenmue/track01.bin")
    assert platforms(lib) == {"Tekken": "psx", "Final Fantasy VII": "psx", "Shenmue": "dc"}


def test_genesis_bin_cartridges_in_a_grouping_folder_stay_separate(tmp_path):
    lib = library(tmp_path, "genesis/USA/Sonic.bin", "genesis/USA/Golden Axe.bin")
    assert platforms(lib) == {"Sonic": "genesis", "Golden Axe": "genesis"}


def test_a_disc_game_folder_of_bin_tracks_is_still_one_game(tmp_path):
    lib = library(tmp_path, "psx/Ridge Racer/Track 01.bin", "psx/Ridge Racer/Track 02.bin")
    assert platforms(lib) == {"Ridge Racer": "psx"}


def _wiiu_title(folder: Path, title_id: str) -> None:
    """An installable Wii U title: metadata, a ticket and numbered contents."""
    folder.mkdir(parents=True)
    head = b"\x00\x01\x00\x04".ljust(0x18C, b"\0") + bytes.fromhex(title_id)
    (folder / "title.tmd").write_bytes(head.ljust(0x200, b"\0"))
    (folder / "title.tik").write_bytes(b"ticket")
    for name in ("00000000.app", "00000001.app", "00000001.h3"):
        (folder / name).write_bytes(b"content")


def test_an_installable_wiiu_title_is_one_game(tmp_path):
    """A folder of `.app` files has no ROM-looking file, and was never listed."""
    _wiiu_title(tmp_path / "wiiu" / "Mario Kart 8 (USA)", "000500001010ec00")
    (tmp_path / "wiiu" / "Castlevania.wua").write_bytes(b"wua")
    games = {g.name: g for g in library(tmp_path).iter_games()}
    assert set(games) == {"Mario Kart 8 (USA)", "Castlevania"}
    game = games["Mario Kart 8 (USA)"]
    assert game.platform == "wiiu"
    assert game.folder == str(tmp_path / "wiiu" / "Mario Kart 8 (USA)")


def test_wiiu_updates_and_dlc_are_not_games(tmp_path):
    """They are laid out like a game, and only the title ID tells them apart."""
    wiiu = tmp_path / "wiiu"
    _wiiu_title(wiiu / "Mario Kart 8 (v64)", "0005000e1010ec00")
    _wiiu_title(wiiu / "Mario Kart 8 (DLC)", "0005000c1010ec00")
    _wiiu_title(wiiu / "Splatoon", "0005000010176900")
    _wiiu_title(wiiu / "Splatoon" / "update", "0005000e10176900")
    assert [g.name for g in library(tmp_path).iter_games()] == ["Splatoon"]


def test_a_title_tmd_counts_only_inside_a_wiiu_game_folder(tmp_path):
    """Not on another platform, not loose in the platform folder, not damaged."""
    _wiiu_title(tmp_path / "wii" / "Some Channel", "0005000010176900")
    _wiiu_title(tmp_path / "wiiu" / "Good", "0005000010176900")
    (tmp_path / "wiiu" / "Good" / "title.tmd").replace(tmp_path / "wiiu" / "title.tmd")
    (tmp_path / "wiiu" / "Short").mkdir()
    (tmp_path / "wiiu" / "Short" / "title.tmd").write_bytes(b"\x00\x01\x00\x04")
    assert list(library(tmp_path).iter_games()) == []
