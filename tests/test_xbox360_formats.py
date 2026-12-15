"""Xbox 360 games arrive as folder layouts, not only as disc images.

A modded (RGH/JTAG) console boots Games on Demand packages, Xbox Live Arcade
packages and extracted `default.xex` folders from its hard drive, and Xenia
opens the same three. None of them has an extension to recognise, and none
works once flattened: a GoD header finds its `Data0000` parts only at
`<TitleID>/00007000/<id>.data/`. These tests pin both halves -- that the
layouts are recognised as games, and that they land with their layout intact.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from romarr.library import import_rom
from romarr.platforms import by_slug
from romarr.selection import pick_all_rom_sets, pick_rom_set

X360 = by_slug("xbox360")
PSX = by_slug("psx")

GOD_HEADER = "4D5307E6/00007000/0E2B9F1D3C9A4B6E8F00112233445566778899AA"
GOD_DATA = [f"{GOD_HEADER}.data/Data{n:04d}" for n in range(3)]
XBLA_PACKAGE = "584108A9/000D0000/8B2D1E4F6A0C3E5B7D9F1A2C4E6B8D0F1A3C5E7B9D"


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
