"""Files deeper than <platform>/<file> keep their platform and are not games
when they belong to an emulator's own storage (issue #324)."""
from romarr.libraries import FolderConfig, FolderLibrary

NCA = "6b37623b1b74cc73e13d1a13c0bb87d0.nca"


def library(root, *files):
    for rel in files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"rom")
    return FolderLibrary(FolderConfig(root=str(root)))


def platforms(lib):
    return {g.name: g.platform for g in lib.iter_games()}


def test_platform_is_the_folder_under_the_root_however_deep_the_file(tmp_path):
    lib = library(tmp_path, "snes/USA/Super Metroid.smc",
                  "switch/Zelda/update/Zelda v1.2.nsp", "nes/Contra.nes")
    assert platforms(lib) == {"Super Metroid": "snes",
                              "Zelda v1.2": "switch", "Contra": "nes"}


def test_romm_roms_folder_is_not_a_platform(tmp_path):
    """RomM's library layout puts every platform under roms/."""
    lib = library(tmp_path, "roms/snes/Super Metroid.smc", "roms/gba/Advance Wars.gba")
    assert platforms(lib) == {"Super Metroid": "snes", "Advance Wars": "gba"}


def test_a_file_at_the_root_has_no_platform(tmp_path):
    lib = library(tmp_path, "Loose.sfc")
    assert platforms(lib) == {"Loose": ""}


def test_switch_nand_content_inside_a_game_folder_is_not_a_game(tmp_path):
    game = "switch/Some Game [PC]"
    lib = library(tmp_path, f"{game}/Some Game.nsp",
                  f"{game}/user/nand/user/Contents/registered/00000000/{NCA}",
                  f"{game}/user/nand/system/Contents/registered/0000000C/{NCA}",
                  f"{game}/user/nand/user/Contents/placehld/{NCA}")
    assert platforms(lib) == {"Some Game": "switch"}
    assert lib.count() == 1


def test_hidden_folders_such_as_the_collection_spool_are_not_read(tmp_path):
    lib = library(tmp_path, ".romarr-collection-spool/job1/Chrono Trigger.sfc",
                  "snes/.trash/Old.sfc", "snes/Chrono Trigger.sfc")
    assert platforms(lib) == {"Chrono Trigger": "snes"}


def test_a_user_folder_named_registered_is_still_read(tmp_path):
    """Only the NAND store under Contents/ is skipped, not any folder of that name."""
    lib = library(tmp_path, "snes/registered/Super Metroid.smc")
    assert platforms(lib) == {"Super Metroid": "snes"}
