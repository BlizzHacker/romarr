"""Curation tools over a RomM catalogue: lists, set maths, builder, import, audits."""

import pytest

from romarr import romm_curation as rc


def rom(rid, platform, name, fs_path=None, **extra):
    return {"id": rid, "platform_slug": platform, "platform_fs_slug": platform,
            "fs_path": fs_path or f"roms/{platform}", "fs_name": name,
            "name": extra.pop("title", name.rsplit(".", 1)[0]), **extra}


ROMS = [
    rom(1, "gba", "Advance Wars (USA).gba", title="Advance Wars"),
    rom(2, "gba", "Advance Wars (Europe).gba", title="Advance Wars"),
    rom(3, "fbneo", "sf2.zip", "roms/fbneo/cps1", title="Street Fighter II"),
    rom(4, "mame", "sf2.zip", title="Street Fighter II"),
    rom(5, "snes", "Mother 2 (Japan) [T-En].sfc", title="Mother 2"),
    rom(6, "snes", "Mother 2 (Japan).sfc", title="Mother 2"),
    rom(7, "genesis", "Sonic (Europe).md", title="Sonic", regions=["Europe"]),
    rom(8, "psx", "Game (USA) (Disc 1).bin", title="Game"),
    rom(9, "gba", "Mystery.gba", is_unidentified=True),
]
COLS = [{"key": "manual:1", "id": 1, "name": "Favourites", "rom_ids": [1, 3]},
        {"key": "manual:2", "id": 2, "name": "Arcade", "rom_ids": [3, 4]}]


def test_export_lines_and_tsv():
    text = rc.export([ROMS[2]])
    assert text == "[fbneo/cps1] sf2.zip | Street Fighter II\n"
    tsv = rc.export([ROMS[2]], "tsv").splitlines()
    assert tsv[0] == "platform\tsubfolder\tfile\ttitle" and tsv[1].startswith("fbneo\tcps1\tsf2.zip")


def test_editorial_mode_merges_arcade_romsets_across_emulators():
    fb, mame = [ROMS[2]], [ROMS[3]]
    assert rc.set_op(fb, mame, "and", "strict") == []
    assert len(rc.set_op(fb, mame, "and", "editorial")) == 1
    assert len(rc.set_op(ROMS[:2], [], "or", "editorial")) == 1  # USA and Europe are one game
    with pytest.raises(ValueError):
        rc.set_op(fb, mame, "xor")


def test_builder_expressions():
    both = {"op": "and", "of": [{"collection": "Favourites"}, {"collection": "Arcade"}]}
    assert [r["id"] for r in rc.build(both, ROMS, COLS)] == [3]
    not_fav = {"op": "and", "of": [{"platform": "gba"}, {"op": "not", "of": [{"collection": "manual:1"}]}]}
    assert sorted(r["id"] for r in rc.build(not_fav, ROMS, COLS)) == [2, 9]
    with pytest.raises(ValueError):
        rc.build({"collection": "Nope"}, ROMS, COLS)
    with pytest.raises(ValueError):
        rc.build({"op": "xor", "of": []}, ROMS, COLS)


def test_list_import_matches_and_flags_problems():
    entries, errors = rc.parse_list(
        "# my picks\n[gba] Advance Wars (USA).gba | Advance Wars\n[fbneo/cps1] sf2.zip\n"
        "[snes] Mother 2 (Japan).sfc\n[n64] Nothing.z64\nno platform here\n")
    assert len(entries) == 4 and errors == ["line 6: start it with [platform]"]
    found = rc.match_list(entries, ROMS)
    assert sorted(r["id"] for r in found["found"]) == [1, 3, 6]
    assert found["not_found"] == ["[n64] Nothing.z64"]
    loose = rc.match_list(rc.parse_list("[gba] Advance Wars.gba")[0], ROMS)
    assert loose["ambiguous"] and not loose["found"]  # USA and Europe both match by title
    assert rc.match_list(rc.parse_list("[gba] Advance Wars.gba")[0], ROMS, strict=True)["not_found"]


def test_tsv_list_with_a_platform_column():
    entries, errors = rc.parse_list("platform\tfile\ttitle\ngba\tMystery.gba\t\n")
    assert not errors and entries[0]["file"] == "Mystery.gba"


def test_audits(tmp_path):
    (tmp_path / "roms" / "gba").mkdir(parents=True)
    (tmp_path / "roms" / "gba" / "Advance Wars (USA).gba").write_bytes(b"x")
    (tmp_path / "roms" / "gba" / "Stray.gba").write_bytes(b"x")
    coverage = rc.audit_coverage(ROMS[:2], COLS, library_root=tmp_path, projected_ids={1})
    assert coverage["uncollected"]["count"] == 1
    assert coverage["unprojected"]["items"] == ["[gba] Advance Wars (Europe).gba | Advance Wars"]
    assert coverage["romm_ghosts"]["count"] == 1
    assert coverage["unindexed_files"]["items"] == ["roms/gba/Stray.gba"]
    dupes = rc.audit_duplicates(ROMS)
    assert dupes["variants"]["count"] == 1
    assert dupes["translations_and_hacks"]["items"][0]["patched"] == ["Mother 2 (Japan) [T-En].sfc"]
    hygiene = rc.audit_hygiene(ROMS, library_root=None)
    assert hygiene["pal_only"]["count"] == 1 and hygiene["loose_disc_files"]["count"] == 1
    assert hygiene["unidentified"]["count"] == 1
    arcade = rc.audit_arcade(ROMS, "fbneo", "mame", library_root=None)
    assert arcade["both"] == 1 and not arcade["only_a"]


def test_linear_parsers_match_the_old_patterns():
    from romarr.romm_curation import _cue_files, _list_line, _strip_tags
    assert _strip_tags("Sonic (USA) [!] (Rev 1)") == "Sonic"
    assert _strip_tags("Half (open") == "Half (open"
    assert _strip_tags("(" * 5000 + "x") == "(" * 5000 + "x"
    assert _list_line("[snes/hacks] Mario.sfc | Super Mario") == ("snes/hacks", "Mario.sfc", "Super Mario")
    assert _list_line("[snes] a|b") == ("snes", "a|b", "")
    assert _list_line("[snes]") is None
    assert _cue_files('FILE "Track 01.bin" BINARY\n  file t2.bin WAVE\nTRACK 01 AUDIO') == ["Track 01.bin", "t2.bin"]
