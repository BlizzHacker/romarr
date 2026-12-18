"""xemu: games in games/, ROMs in bios/, xemu.toml merged as TOML strings."""

from __future__ import annotations

import tomllib

from romarr.targets import engine, get
from romarr.targets.base import Context
from romarr.targets.plugins.xemu import toml_string


def _plan(tmp_path, options=None, root="/home/me/.local/share/xemu/xemu"):
    iso = tmp_path / "Halo (USA).iso"
    iso.write_bytes(b"x")
    bios = tmp_path / "bios"
    bios.mkdir(exist_ok=True)
    (bios / "mcpx_1.0.bin").write_bytes(b"m")
    (bios / "Complex_4627v1.03.bin").write_bytes(b"c")
    target = get("xemu")
    ctx = Context(target.clean_options(options or {}), root, target.device_path_style(root))
    rows = [{"title": "Halo", "platform": "xbox", "filename": iso.name, "path": str(iso)}]
    return engine.plan(target, rows, ctx, include=("games", "bios", "settings"), bios_folders=[bios])


def test_games_roms_and_games_dir(tmp_path):
    ops = {op.rel: op for op in _plan(tmp_path).ops}
    assert {"games/Halo (USA).iso", "bios/mcpx_1.0.bin", "bios/Complex_4627.bin", "xemu.toml"} == set(ops)
    data = tomllib.loads(ops["xemu.toml"].content.decode())
    assert data == {"general": {"games_dir": "/home/me/.local/share/xemu/xemu/games"}}


def test_rom_paths_only_when_asked_and_windows_paths_stay_valid_toml(tmp_path):
    root = "C:\\Users\\me\\AppData\\Roaming\\xemu\\xemu"
    ops = {op.rel: op for op in _plan(tmp_path, {"use_bios": True}, root).ops}
    data = tomllib.loads(ops["xemu.toml"].content.decode())
    assert data["general"]["games_dir"] == root + "\\games"
    assert data["sys"]["files"]["bootrom_path"] == root + "\\bios\\mcpx_1.0.bin"
    assert data["sys"]["files"]["flashrom_path"] == root + "\\bios\\Complex_4627.bin"


def test_an_existing_toml_keeps_its_settings():
    target = get("xemu")
    merge = target.files([], Context(target.clean_options({}), "/x"))[0].merge
    before = ("[general]\nshow_welcome = false\ngames_dir = '/old'\n\n"
              "[sys.files]\nbootrom_path = \"/keep/mcpx.bin\"\n")
    after = merge(before)
    data = tomllib.loads(after)
    assert data["general"] == {"show_welcome": False, "games_dir": "/x/games"}
    assert data["sys"]["files"]["bootrom_path"] == "/keep/mcpx.bin"
    assert merge(after) == after


def test_toml_string_quotes_paths_safely():
    assert tomllib.loads("a = " + toml_string("it's \\ here"))["a"] == "it's \\ here"
