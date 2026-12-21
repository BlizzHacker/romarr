"""The send-to engine: paths stay inside, nothing is deleted, settings merge."""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path

import pytest

from romarr.targets import base, engine
from romarr.targets.base import BiosFile, Context, Generated, Option, Target, canon
from romarr.targets.plugins.common import alpha_bucket, clean_title, ini_merge, json_merger


# ------------------------------------------------------------------ names

@pytest.mark.parametrize("raw,want", [
    ("Zelda: Link's Awakening (USA).gb", "Zelda_ Link's Awakening (USA).gb"),
    ("a/b\\c?.nes", "a_b_c_.nes"),
    ("CON.nes", "_CON.nes"),
    ("trailing. ", "trailing"),
    ("", "game"),
    ("..", "game"),
])
def test_safe_component(raw, want):
    assert base.safe_component(raw) == want


def test_safe_component_keeps_extension_when_shortening():
    name = "x" * 400 + ".chd"
    out = base.safe_component(name, max_bytes=100)
    assert out.endswith(".chd") and len(out.encode()) <= 100


@pytest.mark.parametrize("bad", ["", "/abs", "../up", "a/../b", "a//b", "C:/x", "a\\b", "a/./b"])
def test_check_rel_refuses_escapes(bad):
    with pytest.raises(ValueError):
        base.check_rel(bad)


def test_canon_maps_library_server_slugs_to_romarr():
    assert canon("genesis") == "genesis-slash-megadrive"
    assert canon("TG16") == "turbografx16--1"
    assert canon("psx") == "psx"


def test_device_path_styles():
    assert Context({}, "/media/fat").device_path("games/NES/a.nes") == "/media/fat/games/NES/a.nes"
    win = Context({}, "E:\\", path_style="windows").device_path("roms/nes/a.nes")
    assert win == "E:\\roms\\nes\\a.nes"


def test_titles_and_buckets():
    assert clean_title("Super Metroid (USA, Europe) [!]") == "Super Metroid"
    assert alpha_bucket("The Legend of Zelda (USA)") == "L"
    assert alpha_bucket("1942 (Japan)") == "#"


# -------------------------------------------------------------- INI / JSON

def test_ini_merge_changes_keys_in_place_and_keeps_the_rest():
    before = "; mine\n[General]\nISOPaths = 0\nTheme = dark\n\n[Other]\nx = 1\n"
    after = ini_merge(before, {"General": {"ISOPaths": "1", "ISOPath0": "/g"},
                               "New": {"a": "b"}})
    assert after.startswith("; mine\n[General]\nISOPaths = 1\nTheme = dark\nISOPath0 = /g\n\n[Other]\nx = 1\n")
    assert after.endswith("[New]\na = b\n")
    assert ini_merge(after, {"General": {"ISOPaths": "1", "ISOPath0": "/g"},
                             "New": {"a": "b"}}) == after


def test_ini_merge_top_level_keys_and_crlf():
    after = ini_merge("a = 1\r\n[S]\r\nb = 2\r\n", {None: {"a": "9", "c": "3"}, "S": {"b": "5"}})
    assert after == "a = 9\r\nc = 3\r\n[S]\r\nb = 5\r\n"


def test_ini_merge_into_empty_file():
    assert ini_merge("", {"Paths": {"Bios": "/b"}}) == "[Paths]\nBios = /b\n"


def test_json_merger_refuses_files_it_cannot_read():
    merge = json_merger(lambda d: {**d, "a": 1})
    assert json.loads(merge('{"b": 2}')) == {"a": 1, "b": 2}
    with pytest.raises(ValueError):
        merge("not json")
    with pytest.raises(ValueError):
        merge("[1, 2]")


# -------------------------------------------------------------- the engine

class Demo(Target):
    slug = "demo"
    name = "Demo"
    summary = "A test target."
    credit = "Tests."
    sends = ("games", "bios", "saves", "settings")
    options = (Option("flag", "Flag", kind="bool", default=False),)
    folders = {"nes": "NES", "psx": "PSX"}

    def bios(self, ctx):
        return [BiosFile("psx", "scph1001.bin", "BIOS/scph1001.bin",
                         md5=hashlib.md5(b"good").hexdigest()),
                BiosFile("nes", "disksys.rom", "BIOS/disksys.rom", required=False)]

    def save_path(self, row, game_rel, save_name, ctx):
        return base.join("SAVES", save_name)

    def files(self, placed, ctx):
        names = "\n".join(p.device_path for p in placed)
        return [Generated("list.txt", names + "\n"),
                Generated("demo.ini", "[Paths]\nGames = /x\n",
                          merge=lambda old: ini_merge(old, {"Paths": {"Games": "/x"}}))]


@pytest.fixture()
def library(tmp_path):
    lib = tmp_path / "lib"
    (lib / "nes").mkdir(parents=True)
    (lib / "psx").mkdir()
    (lib / "nes" / "Mario (USA).nes").write_bytes(b"N" * 64)
    (lib / "nes" / "Mario (USA).srm").write_bytes(b"save")
    (lib / "psx" / "Game.cue").write_text('FILE "Game (Track 1).bin" BINARY\n  TRACK 01 MODE2/2352\n'
                                          'FILE "../escape.bin" BINARY\n')
    (lib / "psx" / "Game (Track 1).bin").write_bytes(b"B" * 100)
    bios = tmp_path / "bios"
    bios.mkdir()
    (bios / "SCPH1001.BIN").write_bytes(b"good")
    rows = [
        {"title": "Mario", "platform": "nes", "filename": "Mario (USA).nes",
         "path": str(lib / "nes" / "Mario (USA).nes")},
        {"title": "Game", "platform": "psx", "filename": "Game.cue",
         "path": str(lib / "psx" / "Game.cue")},
        {"title": "Missing", "platform": "nes", "filename": "gone.nes",
         "path": str(lib / "nes" / "gone.nes")},
        {"title": "Other", "platform": "n64", "filename": "x.z64", "path": str(lib / "x.z64")},
    ]
    return rows, bios


def test_plan_places_games_companions_bios_saves_and_settings(library):
    rows, bios = library
    plan = engine.plan(Demo(), rows, Context({}, "/dev"),
                       include=("games", "bios", "saves", "settings"), bios_folders=[bios])
    paths = {op.rel: op.kind for op in plan.ops}
    assert paths == {"NES/Mario (USA).nes": "game", "SAVES/Mario (USA).srm": "save",
                     "PSX/Game.cue": "game", "PSX/Game (Track 1).bin": "companion",
                     "BIOS/scph1001.bin": "bios", "list.txt": "settings", "demo.ini": "settings"}
    reasons = {s["title"]: s["reason"] for s in plan.skipped}
    assert "not on this server" in reasons["Missing"]
    assert "no folder" in reasons["Other"]
    assert [m["name"] for m in plan.missing_bios] == ["disksys.rom"]
    summary = plan.summary()
    json.dumps(summary)
    assert summary["games"] == 2


def test_bios_with_the_wrong_checksum_is_reported_not_sent(library, tmp_path):
    rows, bios = library
    (bios / "SCPH1001.BIN").write_bytes(b"bad dump")
    plan = engine.plan(Demo(), rows, Context({}), include=("games", "bios"), bios_folders=[bios])
    assert not [op for op in plan.ops if op.kind == "bios"]
    assert any("MD5" in m["reason"] for m in plan.missing_bios)


def test_apply_writes_then_is_idempotent_and_never_deletes(library, tmp_path):
    rows, bios = library
    dest = tmp_path / "card"
    dest.mkdir()
    (dest / "keep.txt").write_text("mine")
    plan = engine.plan(Demo(), rows, Context({}), include=("games", "bios", "saves", "settings"),
                       bios_folders=[bios])
    first = engine.apply(plan, dest)
    assert first.errors == [] and first.written == len(plan.ops)
    assert (dest / "PSX" / "Game (Track 1).bin").read_bytes() == b"B" * 100
    second = engine.apply(plan, dest)
    assert second.written == 0 and second.unchanged == len(plan.ops)
    assert (dest / "keep.txt").read_text() == "mine"
    assert not list(dest.rglob("*.tmp"))


def test_existing_files_are_kept_and_saves_are_never_replaced(library, tmp_path):
    rows, bios = library
    dest = tmp_path / "card"
    (dest / "NES").mkdir(parents=True)
    (dest / "SAVES").mkdir()
    (dest / "NES" / "Mario (USA).nes").write_bytes(b"different")
    (dest / "SAVES" / "Mario (USA).srm").write_bytes(b"newer progress")
    (dest / "list.txt").write_text("my own list\n")
    plan = engine.plan(Demo(), rows, Context({}), include=("games", "saves", "settings"))
    result = engine.apply(plan, dest)
    kept = {k["path"] for k in result.kept}
    assert kept == {"NES/Mario (USA).nes", "SAVES/Mario (USA).srm", "list.txt"}
    forced = engine.apply(plan, dest, overwrite=True)
    assert (dest / "NES" / "Mario (USA).nes").read_bytes() == b"N" * 64
    assert (dest / "SAVES" / "Mario (USA).srm").read_bytes() == b"newer progress"
    assert (dest / "list.txt.romarr-backup").read_text() == "my own list\n"
    assert "list.txt.romarr-backup" in forced.backups


def test_settings_merge_keeps_a_backup_once(library, tmp_path):
    rows, _ = library
    dest = tmp_path / "card"
    dest.mkdir()
    (dest / "demo.ini").write_text("[Paths]\nGames = /old\nTheme = mine\n")
    plan = engine.plan(Demo(), rows, Context({}), include=("settings",))
    result = engine.apply(plan, dest)
    assert result.merged == 1
    assert (dest / "demo.ini").read_text() == "[Paths]\nGames = /x\nTheme = mine\n"
    assert (dest / "demo.ini.romarr-backup").read_text() == "[Paths]\nGames = /old\nTheme = mine\n"
    again = engine.apply(plan, dest)
    assert again.merged == 0 and again.unchanged >= 1


def test_unreadable_settings_are_left_alone(tmp_path):
    class JsonTarget(Demo):
        def files(self, placed, ctx):
            return [Generated("cfg.json", "{}", merge=json_merger(lambda d: {**d, "x": 1}))]
    dest = tmp_path / "card"
    dest.mkdir()
    (dest / "cfg.json").write_text("garbage")
    result = engine.apply(engine.plan(JsonTarget(), [], Context({}), include=("settings",)), dest)
    assert result.errors and (dest / "cfg.json").read_text() == "garbage"


def test_a_symlink_on_the_device_cannot_carry_a_write_outside(library, tmp_path):
    rows, _ = library
    dest = tmp_path / "card"
    dest.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (dest / "NES").symlink_to(outside, target_is_directory=True)
    except OSError as error:
        if getattr(error, "winerror", None) != 1314:
            raise
        pytest.skip("The Windows test account cannot create symbolic links")
    plan = engine.plan(Demo(), rows, Context({}), include=("games",))
    result = engine.apply(plan, dest)
    assert any(e["path"].startswith("NES/") for e in result.errors)
    assert not list(outside.iterdir())


def test_hardlink_falls_back_to_copy(library, tmp_path):
    rows, _ = library
    dest = tmp_path / "card"
    dest.mkdir()
    plan = engine.plan(Demo(), rows[:1], Context({}), include=("games",))
    result = engine.apply(plan, dest, link=True)
    assert result.linked + result.written == 1
    assert (dest / "NES" / "Mario (USA).nes").read_bytes() == b"N" * 64


def test_cancel_stops_between_files(library, tmp_path):
    rows, _ = library
    dest = tmp_path / "card"
    dest.mkdir()
    plan = engine.plan(Demo(), rows, Context({}), include=("games",))
    result = engine.apply(plan, dest, cancelled=lambda: True)
    assert result.cancelled and result.written == 0


def test_bad_paths_from_a_target_are_dropped_with_a_warning(library):
    class Bad(Demo):
        def game_path(self, row, ctx):
            return "../escape/" + row["filename"]
    plan = engine.plan(Bad(), library[0][:1], Context({}), include=("games",))
    assert plan.ops == [] and plan.warnings


def test_two_games_for_one_path_keep_the_first(tmp_path):
    a = tmp_path / "a" / "x.nes"
    b = tmp_path / "b" / "X.NES"
    for p in (a, b):
        p.parent.mkdir()
        p.write_bytes(b"1")
    rows = [{"title": "A", "platform": "nes", "filename": "x.nes", "path": str(a)},
            {"title": "B", "platform": "nes", "filename": "X.NES", "path": str(b)}]
    plan = engine.plan(Demo(), rows, Context({}), include=("games",))
    assert [op.title for op in plan.ops] == ["A"]
    assert plan.skipped[0]["title"] == "B"


def test_check_destination_refuses_system_library_and_missing(tmp_path):
    lib = tmp_path / "lib"
    (lib / "sub").mkdir(parents=True)
    with pytest.raises(engine.Refused):
        engine.check_destination("", [])
    with pytest.raises(engine.Refused):
        engine.check_destination("relative/path", [])
    with pytest.raises(engine.Refused):
        engine.check_destination(str(tmp_path / "nope"), [])
    with pytest.raises(engine.Refused):
        engine.check_destination(str(lib / "sub"), [lib])
    if os.name != "nt":
        with pytest.raises(engine.Refused):
            engine.check_destination("/", [])
        with pytest.raises(engine.Refused):
            engine.check_destination("/etc", [])
    ok = tmp_path / "card"
    ok.mkdir()
    assert engine.check_destination(str(ok), [lib]) == Path(os.path.realpath(ok))


@pytest.mark.skipif(os.name == "nt", reason="POSIX system trees")
def test_destination_and_confinement_reject_resolved_system_tree(tmp_path, monkeypatch):
    from romarr import path_guard

    system = tmp_path / "private" / "etc"
    child = system / "settings"
    child.mkdir(parents=True)
    alias = tmp_path / "etc"
    alias.symlink_to(system, target_is_directory=True)
    monkeypatch.setattr(path_guard, "_SYSTEM_TREES", (str(alias),))

    for path in (alias, system, alias / child.name, child):
        assert not path_guard.usable_root(str(path))
        with pytest.raises(engine.Refused, match="system folder"):
            engine.check_destination(str(path))


def test_bundle_holds_settings_and_bios_and_lists_games(library):
    rows, bios = library
    plan = engine.plan(Demo(), rows, Context({}), include=("games", "bios", "settings"),
                       bios_folders=[bios])
    data = engine.bundle(plan)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
        listing = archive.read("ROMARR-FILES.tsv").decode()
    assert {"list.txt", "demo.ini", "BIOS/scph1001.bin", "ROMARR-FILES.tsv"} <= names
    assert "NES/Mario (USA).nes" in listing and "NES/Mario (USA).nes" not in names


def test_options_are_checked_against_the_target():
    target = Demo()
    assert target.clean_options({"flag": True}) == {"flag": True}
    assert target.clean_options(None) == {"flag": False}
    with pytest.raises(ValueError):
        target.clean_options({"flag": "yes"})
    with pytest.raises(ValueError):
        target.clean_options({"other": 1})


def test_targets_can_read_a_game_header(tmp_path):
    class ById(Demo):
        header_bytes = 6

        def game_path(self, row, ctx):
            ident = row.get("_header", b"").decode("ascii", "replace") or "none"
            return base.join("NES", ident, row["filename"])
    rom = tmp_path / "a.nes"
    rom.write_bytes(b"RMGE01" + b"\0" * 100)
    row = {"title": "A", "platform": "nes", "filename": "a.nes", "path": str(rom)}
    plan = engine.plan(ById(), [row], Context({}), include=("games",))
    assert plan.ops[0].rel == "NES/RMGE01/a.nes"
    assert "_header" not in row


def test_a_playlist_brings_its_cues_and_their_tracks(tmp_path):
    from romarr.targets import engine as eng
    from romarr.targets.base import Context, Target

    class Flat(Target):
        slug = "flat-m3u"
        name = "Flat"
        folders = {"psx": "psx"}

    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "Game.m3u").write_text("Game (Disc 1).cue\nGame (Disc 2).cue\nGame.m3u\n")
    for disc in (1, 2):
        (lib / f"Game (Disc {disc}).cue").write_text(f'FILE "Game (Disc {disc}).bin" BINARY\n')
        (lib / f"Game (Disc {disc}).bin").write_bytes(b"x")
    row = {"title": "Game", "platform": "psx", "filename": "Game.m3u", "path": str(lib / "Game.m3u")}
    target = Flat()
    plan = eng.plan(target, [row], Context(target.clean_options({})), include=("games",))
    assert sorted(op.rel for op in plan.ops) == [
        "psx/Game (Disc 1).bin", "psx/Game (Disc 1).cue",
        "psx/Game (Disc 2).bin", "psx/Game (Disc 2).cue", "psx/Game.m3u"]
