"""The read-only preview: what would be converted, what cannot be, and why.

Every fixture is synthetic bytes in a temp folder. The plan must never write,
and must never be silent: each file ends in a status with a reason.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from format_support import make_cue_set, make_gdi_set, make_iso, write
from romarr import format_catalog, format_plan
from romarr.format_plan import (
    ALREADY, BLOCKED, KEEP, READY, RESTORE, UNSUPPORTED, plan, recommendation,
)


def snapshot(root: Path) -> dict:
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*"))}


def one(result, name_part: str):
    hits = [i for i in result.items if name_part in i.source]
    assert len(hits) == 1, [i.source for i in result.items]
    return hits[0]


# ----------------------------------------------------- recommendations --

def test_recommendation_names_the_players_for_a_platform():
    table = recommendation("ps2")
    names = {p["player"] for p in table["players"]}
    assert names == {"pcsx2", "opl"}
    assert table["player"] == "pcsx2"      # the default
    assert recommendation("ps2", "opl")["player"] == "opl"


def test_recommendation_says_which_formats_cannot_be_written():
    wiiu = recommendation("wiiu")["players"][0]
    formats = {f["id"]: f for f in wiiu["formats"]}
    assert formats["wua"]["supported"] is False
    assert "WUX" in formats["wua"]["why_not"]
    assert formats["wux"]["supported"] is True
    assert formats["wua"]["recommended"] and not formats["wux"]["recommended"]


def test_no_recommendation_for_a_platform_with_none():
    assert recommendation("3do")["players"] == []


# ------------------------------------------------------------- reading --

def test_plan_writes_nothing(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game (USA)", sbi=True, extras=True)
    before = snapshot(root)
    plan(root, platform="psx")
    assert snapshot(root) == before
    assert not [p for p in tmp_path.rglob("*") if p.name.startswith(".")]


def test_ps1_cue_set_becomes_a_chd_for_duckstation(tmp_path):
    root = tmp_path / "psx"
    cue = make_cue_set(root, "Game (USA)", tracks=3)
    item = one(plan(root, platform="psx"), "Game (USA).cue")
    assert (item.status, item.format, item.mode, item.tool) == \
        (READY, "chd-cd", "createcd", "chdman")
    assert item.player == "duckstation"
    assert item.payload[0] == str(cue) and len(item.payload) == 4
    assert item.input_bytes == cue.stat().st_size + 3 * 2352 * 3
    assert item.expected_output == str(root / "Game (USA).chd")
    assert "round trip" in item.verification and item.cleanup_possible


def test_platform_comes_from_the_folder_when_not_given(tmp_path):
    root = tmp_path / "library" / "PlayStation"
    make_cue_set(root, "Game")
    result = plan(tmp_path / "library")
    assert one(result, "Game.cue").platform == "psx"


def test_an_ambiguous_file_with_no_platform_is_unsupported_not_guessed(tmp_path):
    make_cue_set(tmp_path / "stuff", "Game")
    item = one(plan(tmp_path / "stuff"), "Game.cue")
    assert item.status == UNSUPPORTED and item.code == "platform-unknown"


def test_the_player_changes_the_answer(tmp_path):
    root = tmp_path / "ps2"
    make_iso(root, "Small")
    make_iso(root, "Big", size=800_000_000, sparse=True)
    pcsx2 = plan(root, platform="ps2")
    assert one(pcsx2, "Small").format == "chd-cd"
    assert one(pcsx2, "Big").format == "chd-dvd"
    opl = plan(root, platform="ps2", player="opl")
    assert one(opl, "Small").format == "zso" and one(opl, "Big").format == "zso"
    assert one(opl, "Big").mode == "zso_compress"


def test_a_real_wii_wants_wbfs_which_romarr_cannot_write(tmp_path):
    root = tmp_path / "wii"
    make_iso(root, "Game")
    item = one(plan(root, platform="wii", player="usb-loader-gx"), "Game.iso")
    assert item.status == UNSUPPORTED and item.code == "no-tool"
    assert "WBFS" in item.reason
    dolphin = one(plan(root, platform="wii"), "Game.iso")
    assert (dolphin.status, dolphin.format) == (READY, "rvz")


def test_wiiu_recommends_wua_which_is_unsupported_and_offers_wux(tmp_path):
    root = tmp_path / "wiiu"
    write(root / "Game.wud", b"x" * 4096)
    item = one(plan(root, platform="wiiu"), "Game.wud")
    assert item.status == UNSUPPORTED and item.format == "wua"
    assert [a["format"] for a in item.alternatives] == ["wux"]
    chosen = one(plan(root, platform="wiiu", format_override="wux"), "Game.wud")
    assert (chosen.status, chosen.mode) == (READY, "jwud_compress")


def test_ps1_eboot_is_an_explicit_unsupported(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    item = one(plan(root, platform="psx", player="psp-pops"), "Game.cue")
    assert item.status == UNSUPPORTED and item.code == "no-tool"
    assert "PBP" in item.reason


def test_a_format_the_player_does_not_read_is_refused(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    item = one(plan(root, platform="psx", format_override="rvz"), "Game.cue")
    assert item.status == UNSUPPORTED and item.code == "format-not-read"


@pytest.mark.parametrize("name", ["Game.ccd", "Game.mds", "Game.cdi", "Game.nrg"])
def test_images_chdman_cannot_read_are_unsupported(tmp_path, name):
    root = tmp_path / "psx"
    write(root / name, b"x")
    item = one(plan(root, platform="psx"), name)
    assert item.status == UNSUPPORTED and item.code == "unsupported-image"


def test_a_bin_without_a_cue_is_unsupported(tmp_path):
    root = tmp_path / "psx"
    write(root / "orphan.bin", b"x" * 100)
    item = one(plan(root, platform="psx"), "orphan.bin")
    assert item.status == UNSUPPORTED and "cue sheet" in item.reason


def test_a_cue_naming_a_missing_track_is_an_incomplete_set(tmp_path):
    root = tmp_path / "psx"
    cue = make_cue_set(root, "Game", tracks=2)
    (root / "Game (Track 2).bin").unlink()
    item = one(plan(root, platform="psx"), "Game.cue")
    assert item.status == UNSUPPORTED and item.code == "incomplete-set"
    assert "Track 2" in item.reason and cue.exists()


@pytest.mark.parametrize("path", ["../outside.bin", "/etc/passwd", "C:\\x\\a.bin"])
def test_a_cue_cannot_name_files_outside_its_folder(tmp_path, path):
    root = tmp_path / "library" / "psx"
    write(tmp_path / "library" / "outside.bin", b"secret")
    write(root / "Game.cue", f'FILE "{path}" BINARY\n  TRACK 01 MODE1/2352\n'.encode())
    item = one(plan(root, platform="psx"), "Game.cue")
    assert item.status == UNSUPPORTED and item.code == "incomplete-set"
    assert str(tmp_path / "library" / "outside.bin") not in item.payload


def test_symlinks_are_not_followed_out_of_the_folder(tmp_path):
    outside = write(tmp_path / "elsewhere" / "Game.iso", b"x" * 100)
    root = tmp_path / "ps2"
    root.mkdir()
    os.symlink(outside, root / "Link.iso")
    assert plan(root, platform="ps2").items == []


def test_an_unknown_player_or_platform_says_so(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    assert one(plan(root, platform="psx", player="nope"), "Game.cue").code == "unknown-player"
    odd = tmp_path / "3do"
    make_cue_set(odd, "Game")
    assert one(plan(odd, platform="3do"), "Game.cue").code == "no-recommendation"
    assert "does not know" in " ".join(plan(odd, platform="zzz").notes)


# ----------------------------------------------------- compressed sources --

def test_a_source_already_in_the_players_format_is_left_alone(tmp_path):
    root = tmp_path / "psx"
    write(root / "Game.chd", b"x" * 100)
    item = one(plan(root, platform="psx"), "Game.chd")
    assert item.status == ALREADY and item.action == "none"


def test_a_source_in_another_compressed_format_is_not_recompressed(tmp_path):
    root = tmp_path / "ps2"
    write(root / "Game.cso", b"x" * 100)
    item = one(plan(root, platform="ps2"), "Game.cso")
    assert item.status == UNSUPPORTED and item.code == "compressed-source"
    assert "Decompress" in item.reason


def test_switch_player_needs_plain_files(tmp_path):
    root = tmp_path / "switch"
    write(root / "Game.nsz", b"x" * 100)
    write(root / "Other.nsp", b"x" * 100)
    result = plan(root, platform="switch")
    assert one(result, "Game.nsz").status == RESTORE
    assert one(result, "Other.nsp").status == KEEP
    storage = plan(root, platform="switch", player="storage")
    assert one(storage, "Other.nsp").format == "nsz"
    assert one(storage, "Game.nsz").status == ALREADY


# --------------------------------------------------------------- savings --

def test_estimated_savings_are_a_range_and_say_so(tmp_path):
    root = tmp_path / "psp"
    make_iso(root, "Game", size=1_000_000)
    result = plan(root, platform="psp")
    item = one(result, "Game.iso")
    low, high = item.estimated_saving_bytes
    assert 0 < low < high < item.input_bytes
    totals = result.totals()
    assert totals["estimated_saving_bytes"] == [low, high]
    assert totals["convertible_bytes"] == 1_000_000
    assert "only after converting" in totals["estimate_basis"]


def test_totals_count_unsupported_by_code(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Good")
    write(root / "Bad.ccd", b"x")
    totals = plan(root, platform="psx").totals()
    assert totals["by_status"] == {READY: 1, UNSUPPORTED: 1}
    assert totals["unsupported_by_code"] == {"unsupported-image": 1}


# ------------------------------------------------------------- companions --

def test_companions_are_classified_and_never_deleted(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game", sbi=True, extras=True)
    item = one(plan(root, platform="psx"), "Game.cue")
    roles = {Path(c.path).name: c for c in item.companions}
    assert roles["Game.sbi"].role == "libcrypt"
    assert "stays beside the output" in roles["Game.sbi"].action
    for name in ("Game.srm", "Game.nfo", "Game.jpg"):
        assert "never deleted" in roles[name].action
    assert roles["Game.srm"].role == "save"


def test_a_patch_beside_a_rom_is_warned_about(tmp_path):
    root = tmp_path / "snes"
    write(root / "Game.sfc", b"x" * 100)
    write(root / "Game.ips", b"PATCH")
    item = one(plan(root, platform="snes"), "Game.sfc")
    assert any("patch" in w for w in item.warnings)


# --------------------------------------------------------------- playlists --

def test_an_m3u_ties_discs_together(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game (Disc 1)")
    make_cue_set(root, "Game (Disc 2)")
    write(root / "Game.m3u", b"Game (Disc 1).cue\nGame (Disc 2).cue\n")
    result = plan(root, platform="psx")
    assert len(result.sets) == 1
    found = result.sets[0]
    assert found["playlist"].endswith("Game.m3u") and len(found["discs"]) == 2
    assert found["problems"] == []
    assert one(result, "Disc 1).cue").playlist.endswith("Game.m3u")
    names = {Path(c.path).name for i in result.items for c in i.companions}
    assert "Game.m3u" in names


def test_a_playlist_naming_a_missing_disc_is_flagged(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game (Disc 1)")
    write(root / "Game.m3u", b"Game (Disc 1).cue\nGame (Disc 2).cue\n")
    found = plan(root, platform="psx").sets[0]
    assert any("Disc 2" in p and "not there" in p for p in found["problems"])


def test_a_playlist_with_an_absolute_or_escaping_entry_is_flagged(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game (Disc 1)")
    write(root / "Game.m3u", b"Game (Disc 1).cue\n/mnt/other/Game (Disc 2).cue\n..\\x.cue\n")
    problems = " ".join(plan(root, platform="psx").sets[0]["problems"])
    assert "absolute path" in problems and "climbs out" in problems


def test_discs_with_no_playlist_are_a_set_that_needs_one(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game (Disc 1 of 3)")
    make_cue_set(root, "Game (Disc 3 of 3)")
    found = plan(root, platform="psx").sets[0]
    assert found["title"] == "Game" and found["declared_total"] == 3
    problems = " ".join(found["problems"])
    assert "disc 2 is missing" in problems and "no .m3u" in problems
    assert found["suggested_playlist"] == ["Game (Disc 1 of 3).chd", "Game (Disc 3 of 3).chd"]


def test_a_mixed_set_is_called_out(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game (Disc 1)")
    write(root / "Game (Disc 2).ccd", b"x")
    write(root / "Game.m3u", b"Game (Disc 1).cue\nGame (Disc 2).ccd\n")
    problems = " ".join(plan(root, platform="psx").sets[0]["problems"])
    assert "would not all convert" in problems


# ------------------------------------------------------------- the engine --

def test_tool_availability_marks_items_blocked(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    ready = one(plan(root, platform="psx", available_tools=frozenset({"chdman"})), "Game.cue")
    assert ready.status == READY and ready.tool_ready is True
    blocked = one(plan(root, platform="psx", available_tools=frozenset()), "Game.cue")
    assert (blocked.status, blocked.code, blocked.tool_ready) == \
        (BLOCKED, "tool-unavailable", False)
    unknown = one(plan(root, platform="psx"), "Game.cue")
    assert unknown.tool_ready is None


def test_nsz_says_it_needs_keys(tmp_path):
    root = tmp_path / "switch"
    write(root / "Game.nsp", b"x" * 100)
    item = one(plan(root, platform="switch", player="storage",
                    available_tools=frozenset()), "Game.nsp")
    assert item.status == BLOCKED and "prod.keys" in item.reason


def test_an_existing_output_is_never_overwritten(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    write(root / "Game.chd", b"already here")
    item = one(plan(root, platform="psx"), "Game.cue")
    assert item.status == BLOCKED and item.code == "output-exists"


def test_output_dir_moves_the_expected_output(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game", sbi=True)
    dest = tmp_path / "out"
    item = one(plan(root, platform="psx", output_dir=dest), "Game.cue")
    assert item.expected_output == str(dest / "Game.chd")
    sbi = [c for c in item.companions if c.role == "libcrypt"][0]
    assert "copied beside the output" in sbi.action


def test_a_gdi_set_is_verified_as_unverifiable(tmp_path):
    root = tmp_path / "dc"
    make_gdi_set(root, "disc")
    item = one(plan(root, platform="dc"), "disc.gdi")
    assert (item.status, item.format) == (READY, "chd-gd")
    assert item.cleanup_possible is False
    assert item.verification.startswith("none:")
    assert any("cannot be verified" in w for w in item.warnings)


def test_cartridge_roms_get_an_archive_for_the_player(tmp_path):
    root = tmp_path / "snes"
    write(root / "Game.sfc", b"x" * 1000)
    assert one(plan(root, platform="snes"), "Game.sfc").format == "zip"
    assert one(plan(root, platform="snes", player="retroarch"), "Game.sfc").format == "7z"


def test_3ds_extensions_map_to_z3ds(tmp_path):
    root = tmp_path / "3ds"
    for name in ("A.cci", "B.cia", "C.3ds"):
        write(root / name, b"x" * 100)
    result = plan(root, platform="3ds")
    assert one(result, "A.cci").expected_output.endswith("A.zcci")
    assert one(result, "B.cia").expected_output.endswith("B.zcia")
    assert one(result, "C.3ds").expected_output.endswith("C.zcci")


def test_the_report_credits_the_upstream_and_serialises(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    report = plan(root, platform="psx").to_dict()
    assert report["upstream"]["repo"].endswith("DevYukine/rom-converto")
    assert report["upstream"]["license"] == "MIT"
    import json
    json.dumps(report)


def test_every_writable_format_has_a_mode_and_tool():
    for fmt in format_catalog.FORMATS.values():
        if fmt.plain or fmt.unsupported:
            assert not fmt.mode
        else:
            assert fmt.mode and fmt.tool, fmt.id
    assert format_plan.ACCEPTS["pbp"]
