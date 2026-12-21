"""Flycast: one folder per Dreamcast game, dc_boot.bin in data/, ContentPath merged."""

from __future__ import annotations

from romarr.targets import engine, get
from romarr.targets.base import Context
from romarr.targets.plugins.flycast import content_path_merge, join_paths, split_paths


def test_the_list_format_round_trips_flycasts_quoting():
    assert split_paths('/a;/b b;"/c;d";"""/e"') == ["/a", "/b b", "/c;d", '"/e']
    assert join_paths(["/a", "/b b", "/c;d", '"/e']) == '/a;/b b;"/c;d";"""/e"'
    assert split_paths("") == [] and split_paths(None) == []


def test_games_folder_is_added_to_the_existing_content_path():
    before = ("[config]\nDreamcast.ContentPath = /home/me/dc\nDreamcast.Region = 1\n\n"
              "[window]\nfullscreen = yes\n")
    after = content_path_merge(before, "/srv/flycast/games")
    assert "Dreamcast.ContentPath = /home/me/dc;/srv/flycast/games\n" in after
    assert "Dreamcast.Region = 1" in after and "fullscreen = yes" in after
    assert content_path_merge(after, "/srv/flycast/games") == after


def test_a_new_cfg_gets_a_config_section():
    assert content_path_merge("", "C:/Flycast/games") == \
        "[config]\nDreamcast.ContentPath = C:/Flycast/games\n"


def test_each_game_gets_its_own_folder_with_its_tracks_and_the_bios(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    gdi = lib / "Sonic Adventure (USA).gdi"
    gdi.write_text("3\n1 0 4 2352 track01.bin 0\n")
    (lib / "track01.bin").write_bytes(b"t")
    chd = lib / "Shenmue (USA) (Disc 2).chd"
    chd.write_bytes(b"c")
    bios = tmp_path / "bios"
    bios.mkdir()
    (bios / "dc_boot.bin").write_bytes(b"b")
    rows = [{"title": "Sonic Adventure", "platform": "dreamcast", "filename": gdi.name, "path": str(gdi)},
            {"title": "Shenmue", "platform": "dc", "filename": chd.name, "path": str(chd)}]
    target = get("flycast")
    plan = engine.plan(target, rows, Context(target.clean_options({}), "/home/me/flycast"),
                       include=("games", "bios", "settings"), bios_folders=[bios])
    rels = {op.rel for op in plan.ops}
    assert "games/Sonic Adventure (USA)/Sonic Adventure (USA).gdi" in rels
    assert "games/Sonic Adventure (USA)/track01.bin" in rels
    assert "games/Shenmue (USA)/Shenmue (USA) (Disc 2).chd" in rels
    assert "data/dc_boot.bin" in rels
    cfg = next(op for op in plan.ops if op.rel == "emu.cfg")
    assert "Dreamcast.ContentPath = /home/me/flycast/games" in cfg.content.decode()


def test_cfg_can_be_left_alone():
    target = get("flycast")
    plan = engine.plan(target, [], Context(target.clean_options({"cfg": False})),
                       include=("settings",))
    assert plan.ops == []
