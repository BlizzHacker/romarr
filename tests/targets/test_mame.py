"""MAME: sets into roms/, and rompath in mame.ini merged without losing folders."""

from __future__ import annotations

from romarr.targets import engine, get
from romarr.targets.base import Context
from romarr.targets.plugins.mame import rompath_merge


def test_rompath_is_added_to_the_existing_list():
    before = ("#\n# CORE SEARCH PATH OPTIONS\n#\nhomepath                  .\n"
              "rompath                   roms;D:\\Arcade\nhashpath                  hash\n")
    after = rompath_merge(before, "E:/ROMarr/roms")
    assert "rompath                   roms;D:\\Arcade;E:/ROMarr/roms\n" in after
    assert after.replace("roms;D:\\Arcade;E:/ROMarr/roms", "roms;D:\\Arcade") == before
    assert rompath_merge(after, "E:/ROMarr/roms") == after


def test_quoted_paths_with_spaces_stay_quoted():
    after = rompath_merge('rompath "C:/My Roms"\n', "/srv/mame roms")
    assert after == 'rompath "C:/My Roms;/srv/mame roms"\n'


def test_an_inline_comment_stays_outside_the_list():
    after = rompath_merge("rompath roms;D:\\Arcade # local sets\n", "E:/x")
    assert after == "rompath roms;D:\\Arcade;E:/x # local sets\n"
    quoted = rompath_merge('rompath "C:/Hash #1" # mine\n', "/y")
    assert quoted == 'rompath "C:/Hash #1;/y" # mine\n'


def test_a_windows_destination_gets_windows_paths():
    target = get("mame")
    ctx = Context(target.clean_options({}), "E:\\MAME", target.device_path_style("E:\\MAME"))
    assert ctx.device_path("roms") == "E:\\MAME\\roms"
    assert target.device_path_style("/home/me/.mame") == "posix"


def test_a_missing_rompath_keeps_the_default_folder():
    assert rompath_merge("", "/x/roms") == "rompath                   roms;/x/roms\n"
    assert rompath_merge("homepath .\r\n", "/x/roms") == \
        "homepath .\r\n\r\nrompath                   roms;/x/roms\r\n"


def test_sets_go_flat_into_roms_with_the_neo_geo_bios(tmp_path):
    rom = tmp_path / "sf2.zip"
    rom.write_bytes(b"z")
    bios = tmp_path / "bios"
    bios.mkdir()
    (bios / "neogeo.zip").write_bytes(b"n")
    mslug = tmp_path / "mslug.zip"
    mslug.write_bytes(b"m")
    rows = [{"title": "Street Fighter II", "platform": "arcade", "filename": "sf2.zip", "path": str(rom)},
            {"title": "Metal Slug", "platform": "neogeomvs", "filename": "mslug.zip", "path": str(mslug)}]
    target = get("mame")
    plan = engine.plan(target, rows, Context(target.clean_options({}), "/home/me/mame"),
                       include=("games", "bios", "settings"), bios_folders=[bios])
    rels = {op.rel: op for op in plan.ops}
    assert {"roms/sf2.zip", "roms/mslug.zip", "roms/neogeo.zip", "mame.ini"} == set(rels)
    assert "/home/me/mame/roms" in rels["mame.ini"].content.decode()


def test_ini_can_be_left_alone(tmp_path):
    target = get("mame")
    plan = engine.plan(target, [], Context(target.clean_options({"ini": False})),
                       include=("settings",))
    assert plan.ops == []
