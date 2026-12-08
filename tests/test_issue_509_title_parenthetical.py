"""A parenthetical before the region group is part of the title (#509)."""

from romarr.collections import Policy, build_plan
from romarr.dat import base_title, parse_dat, title_end
from romarr.revision_upgrades import normalize_base_title

PAKS = [
    "4 Games on One Game Pak (Nickelodeon Movies) (USA)",
    "4 Games on One Game Pak (Nicktoons) (USA)",
    "4 Games on One Game Pak (Racing) (USA) (En,Fr,De,Es,It)",
]


def test_distinct_cartridges_keep_distinct_base_titles():
    assert len({base_title(n) for n in PAKS}) == 3
    assert len({normalize_base_title(n + ".gba") for n in PAKS}) == 3
    assert base_title(PAKS[1]) == "4 Games on One Game Pak (Nicktoons)"


def test_tags_after_the_region_still_collapse():
    assert base_title("Contra (USA) (Rev 1)") == base_title("Contra (Japan)") == "Contra"
    assert normalize_base_title("Contra (USA) (Rev 1).nes") == "contra"
    assert base_title("Resident Evil 4 (USA) (Disc 2)") == "Resident Evil 4 (Disc 2)"
    assert base_title("Galaxian (World) (Namcot Collection, Namco Museum Archives Vol 1)") == "Galaxian"


def test_names_without_a_region_behave_as_before():
    assert title_end("Some Game (set 2)") == -1
    assert base_title("Some Game (set 2)") == "Some Game"
    assert normalize_base_title("Some Game (set 2).zip") == "some game"


def test_one_game_one_rom_keeps_all_three_cartridges():
    dat = parse_dat("<datafile><header><name>GBA</name></header>"
                    + "".join(f'<game name="{n}"/>' for n in PAKS)
                    + "</datafile>")
    plan = build_plan(dat, {PAKS[1]: "verified"}, Policy(regions=("usa", "world")))
    statuses = {row.name: row.status for row in plan.titles}
    assert statuses == {PAKS[0]: "missing", PAKS[1]: "verified", PAKS[2]: "missing"}
