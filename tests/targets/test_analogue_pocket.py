"""Analogue Pocket: Assets/<platform>/common for games and BIOS, Saves for saves."""

from __future__ import annotations

from romarr.targets import engine, get
from romarr.targets.base import Context


def _plan(tmp_path, items, include=("games",), all_bios=False):
    rows = []
    for platform, name in items:
        path = tmp_path / platform / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        rows.append({"title": name, "platform": platform, "filename": name, "path": str(path)})
    target = get("analogue-pocket")
    return engine.plan(target, rows, Context({}), include=include,
                       bios_folders=[tmp_path / "bios"], all_bios=all_bios), rows


def test_games_go_to_the_platform_common_folder(tmp_path):
    plan, _ = _plan(tmp_path, [("gba", "Metroid Fusion (USA).gba"), ("genesis", "Sonic (USA).md"),
                               ("fds", "Zelda (Japan).fds")])
    assert sorted(op.rel for op in plan.ops) == [
        "Assets/gba/common/Metroid Fusion (USA).gba",
        "Assets/genesis/common/Sonic (USA).md",
        "Assets/nes/common/Famicom Disk System/Zelda (Japan).fds",
    ]


def test_bios_names_and_saves(tmp_path):
    bios = tmp_path / "bios"
    bios.mkdir()
    (bios / "gba_bios.bin").write_bytes(b"b")
    (bios / "disksys.rom").write_bytes(b"f")
    plan, _ = _plan(tmp_path, [], include=("bios",), all_bios=True)
    assert {op.rel for op in plan.ops} == {"Assets/gba/common/gba_bios.bin",
                                           "Assets/nes/common/fds.bios"}
    (tmp_path / "gb").mkdir()
    (tmp_path / "gb" / "Tetris (World).srm").write_bytes(b"s")
    plan, _ = _plan(tmp_path, [("gb", "Tetris (World).gb")], include=("games", "saves"))
    assert "Saves/gb/common/Tetris (World).sav" in {op.rel for op in plan.ops}


def test_neo_geo_and_arcade_are_not_claimed():
    platforms = get("analogue-pocket").platforms()
    assert not {"arcade", "neogeoaes", "neogeomvs"} & set(platforms)
