"""MiSTer: core folders, per-game folders for CD cores, boot ROM names, saves."""

from __future__ import annotations

from romarr.targets import engine, get
from romarr.targets.base import Context


def _rows(tmp_path, *items):
    rows = []
    for platform, name in items:
        path = tmp_path / platform / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(platform.encode())
        rows.append({"title": name, "platform": platform, "filename": name, "path": str(path)})
    return rows


def _plan(tmp_path, rows, include=("games",), all_bios=False, **options):
    target = get("mister")
    return engine.plan(target, rows, Context(target.clean_options(options), "/media/fat"),
                       include=include, bios_folders=[tmp_path / "bios"], all_bios=all_bios)


def test_cartridge_games_go_straight_into_the_core_folder(tmp_path):
    rows = _rows(tmp_path, ("snes", "Super Metroid (USA).sfc"), ("gba", "Golden Sun (USA).gba"),
                 ("genesis", "Sonic (USA).md"))
    rels = sorted(op.rel for op in _plan(tmp_path, rows).ops)
    assert rels == ["games/GBA/Golden Sun (USA).gba", "games/MegaDrive/Sonic (USA).md",
                    "games/SNES/Super Metroid (USA).sfc"]


def test_older_genesis_core_folder_is_an_option(tmp_path):
    rows = _rows(tmp_path, ("genesis-slash-megadrive", "Sonic (USA).md"))
    plan = _plan(tmp_path, rows, megadrive_folder="Genesis")
    assert plan.ops[0].rel == "games/Genesis/Sonic (USA).md"


def test_cd_games_get_one_folder_per_game_with_every_disc(tmp_path):
    rows = _rows(tmp_path, ("psx", "Final Fantasy VII (USA) (Disc 1).chd"),
                 ("psx", "Final Fantasy VII (USA) (Disc 2).chd"))
    rels = sorted(op.rel for op in _plan(tmp_path, rows).ops)
    assert rels == ["games/PSX/Final Fantasy VII (USA)/Final Fantasy VII (USA) (Disc 1).chd",
                    "games/PSX/Final Fantasy VII (USA)/Final Fantasy VII (USA) (Disc 2).chd"]


def test_bios_files_are_renamed_to_the_boot_rom_the_core_loads(tmp_path):
    bios = tmp_path / "bios"
    bios.mkdir()
    (bios / "scph5501.bin").write_bytes(b"psx")
    (bios / "syscard3.pce").write_bytes(b"pce")
    plan = _plan(tmp_path, [], include=("bios",), all_bios=True)
    assert {op.rel for op in plan.ops} >= {"games/PSX/boot.rom", "games/TGFX16-CD/cd_bios.rom"}
    names = {m["name"] for m in plan.missing_bios}
    assert "lynxboot.img" in names


def test_saves_go_to_the_sd_card_saves_folder_only(tmp_path):
    rows = _rows(tmp_path, ("snes", "Zelda (USA).sfc"))
    (tmp_path / "snes" / "Zelda (USA).srm").write_bytes(b"save")
    plan = _plan(tmp_path, rows, include=("games", "saves"))
    assert "saves/SNES/Zelda (USA).sav" in {op.rel for op in plan.ops}
    usb = _plan(tmp_path, rows, include=("games", "saves"), storage="usb")
    assert not [op for op in usb.ops if op.kind == "save"]


def test_arcade_is_not_claimed():
    assert "arcade" not in get("mister").platforms()


def test_discs_named_with_a_dash_share_a_folder(tmp_path):
    rows = _rows(tmp_path, ("psx", "Game - Disc 1.chd"), ("psx", "Game - Disc 2.chd"))
    rels = sorted(op.rel for op in _plan(tmp_path, rows).ops if op.kind == "game")
    assert rels == ["games/PSX/Game/Game - Disc 1.chd", "games/PSX/Game/Game - Disc 2.chd"]


def test_each_cue_disc_keeps_its_own_tracks(tmp_path):
    rows = []
    for disc in (1, 2):
        folder = tmp_path / f"d{disc}"
        folder.mkdir()
        cue = folder / f"Game (Disc {disc}).cue"
        cue.write_text('FILE "Track 01.bin" BINARY\n  TRACK 01 MODE2/2352\n')
        (folder / "Track 01.bin").write_bytes(bytes([disc]))
        rows.append({"title": "Game", "platform": "psx", "filename": cue.name, "path": str(cue)})
    rels = sorted(op.rel for op in _plan(tmp_path, rows).ops)
    assert "games/PSX/Game (Disc 1)/Track 01.bin" in rels
    assert "games/PSX/Game (Disc 2)/Track 01.bin" in rels
