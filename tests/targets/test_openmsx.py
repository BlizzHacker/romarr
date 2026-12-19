"""openMSX: games into share/software, system ROMs into share/systemroms."""

from __future__ import annotations

from romarr.targets import engine, get
from romarr.targets.base import Context


def test_games_and_system_roms_go_to_the_default_file_pools(tmp_path):
    rows = []
    for platform, name in (("msx", "Knightmare (Japan).rom"), ("msx2", "Aleste 2 (Disk 1).dsk")):
        path = tmp_path / name
        path.write_bytes(b"g")
        rows.append({"title": name, "platform": platform, "filename": name, "path": str(path)})
    bios = tmp_path / "bios"
    bios.mkdir()
    for name in ("MSX.ROM", "MSX2.ROM", "disk.rom"):
        (bios / name).write_bytes(name.encode())
    target = get("openmsx")
    plan = engine.plan(target, rows, Context(target.clean_options({}), "/home/me/.openMSX"),
                       include=("games", "bios"), bios_folders=[bios])
    rels = sorted(op.rel for op in plan.ops)
    assert rels == ["share/software/msx/Knightmare (Japan).rom",
                    "share/software/msx2/Aleste 2 (Disk 1).dsk",
                    "share/systemroms/DISK.ROM", "share/systemroms/MSX.ROM",
                    "share/systemroms/MSX2.ROM"]


def test_other_platforms_are_left_out(tmp_path):
    rom = tmp_path / "x.sfc"
    rom.write_bytes(b"s")
    target = get("openmsx")
    plan = engine.plan(target, [{"title": "x", "platform": "snes", "filename": "x.sfc", "path": str(rom)}],
                       Context(target.clean_options({})), include=("games",))
    assert plan.ops == [] and plan.skipped
