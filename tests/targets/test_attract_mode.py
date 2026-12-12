"""Attract-Mode: emulator files and romlists in its own format."""

from __future__ import annotations

from romarr.targets import engine, get
from romarr.targets.base import Context
from romarr.targets.plugins.attract_mode import COLUMNS


def _plan(tmp_path, **options):
    rom = tmp_path / "Super Metroid (USA).sfc"
    rom.write_bytes(b"x")
    rows = [{"title": "Super Metroid; Deluxe", "platform": "snes", "filename": rom.name,
             "path": str(rom), "releasedate": "19940319", "developer": "Nintendo",
             "genre": "Action"}]
    target = get("attract-mode")
    ctx = Context(target.clean_options(options), "/home/me/.attract")
    return engine.plan(target, rows, ctx, include=("games", "settings"))


def test_layout_and_files(tmp_path):
    plan = _plan(tmp_path)
    rels = {op.rel for op in plan.ops}
    assert rels == {"roms/snes/Super Metroid (USA).sfc", "emulators/snes.cfg", "romlists/snes.txt"}


def test_emulator_file_points_at_the_device_folder(tmp_path):
    cfg = next(op for op in _plan(tmp_path, executable="/usr/bin/retroarch").ops
               if op.rel == "emulators/snes.cfg").content.decode()
    keys = dict(line.split(None, 1) for line in cfg.splitlines() if line and not line.startswith("#"))
    assert keys["executable"] == "/usr/bin/retroarch"
    assert keys["rompath"] == "/home/me/.attract/roms/snes"
    assert keys["romext"] == ".sfc"
    assert keys["system"] == "snes"


def test_romlist_has_the_header_and_no_stray_separators(tmp_path):
    text = next(op for op in _plan(tmp_path).ops
                if op.rel == "romlists/snes.txt").content.decode()
    header, row = text.splitlines()
    assert header == "#" + ";".join(COLUMNS)
    fields = row.split(";")
    assert len(fields) == len(COLUMNS)
    assert fields[:2] == ["Super Metroid (USA)", "Super Metroid, Deluxe"]
    assert fields[4] == "1994" and fields[5] == "Nintendo" and fields[6] == "Action"
