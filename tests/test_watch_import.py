"""Tests for optional completed-downloads watch folder auto-import."""

from __future__ import annotations

from romarr.watch_import import detect_platform, import_watch_folder


def test_detect_platform_from_extension_and_tags(tmp_path):
    assert detect_platform(tmp_path / "It Takes Two [010092A0172E4000][v0].nsp") == "switch"
    assert detect_platform(tmp_path / "Sonic.md") == "genesis-slash-megadrive"
    assert detect_platform(tmp_path / "README.md") is None
    assert detect_platform(tmp_path / "Bonk.pce") == "turbografx16--1"
    # Shared extensions (.rvz, .cso, .xex) require explicit platform tags
    assert detect_platform(tmp_path / "Untagged.rvz") is None
    assert detect_platform(tmp_path / "Mario [GameCube].rvz") == "ngc"
    assert detect_platform(tmp_path / "Galaxy [Wii].rvz") == "wii"
    assert detect_platform(tmp_path / "Game [PS2].cso") == "ps2"
    assert detect_platform(tmp_path / "Secret Agent Clank [PSP].cso") == "psp"
    # Title words like "Switch" must not override explicit bracketed platform tags
    assert detect_platform(tmp_path / "Kill Switch (USA) (PS2).iso") == "ps2"
    assert detect_platform(tmp_path / "Game.iso", parent_hint="PlayStation 2") == "ps2"
    assert detect_platform(tmp_path / "Mytran Wars.iso", parent_hint="[PSP] Mytran Wars [FULL]") == "psp"
    assert detect_platform(tmp_path / "readme.txt") is None
    assert detect_platform(tmp_path / "Game.nsp.!qB") is None
    assert detect_platform(tmp_path / "Game.gdi") is None


def test_import_watch_folder_moves_and_cleans_empty_subdir(tmp_path):
    watch = tmp_path / "downloads"
    lib = tmp_path / "roms"
    (watch / "It Takes Two [NSP]").mkdir(parents=True)
    lib.mkdir()

    src = watch / "It Takes Two [NSP]" / "It Takes Two [010092A0172E4000][v0].nsp"
    src.write_bytes(b"PFS0" + b"\x00" * 128)
    psp = watch / "Secret Agent Clank [PSP].cso"
    psp.write_bytes(b"CISO" + b"\x00" * 64)

    res = import_watch_folder(watch, lib, move=True, min_age_seconds=0)
    assert len(res["imported"]) == 2
    assert set(res["platforms"]) == {"switch", "psp"}
    assert (lib / "switch" / src.name).exists()
    assert (lib / "psp" / psp.name).exists()
    assert not src.exists()
    assert not psp.exists()
    assert not (watch / "It Takes Two [NSP]").exists()


def test_import_watch_folder_no_clobber_and_partial_sibling_and_disc_sheets(tmp_path):
    watch = tmp_path / "downloads"
    lib = tmp_path / "roms"
    watch.mkdir()
    (lib / "snes").mkdir(parents=True)

    # Existing destination is NEVER overwritten even if watched file is larger
    existing = lib / "snes" / "Super Metroid.sfc"
    existing.write_bytes(b"OLD")
    larger = watch / "Super Metroid.sfc"
    larger.write_bytes(b"NEW-LARGER-DATA")

    # Top-level file with sibling partial marker is skipped
    (watch / "Game.nsp").write_bytes(b"PFS0" + b"\x00" * 64)
    (watch / "Game.nsp.aria2").write_bytes(b"meta")

    # Multi-file disc sheet folder is skipped (never flattened)
    disc_dir = watch / "Alpha [PSX]"
    disc_dir.mkdir()
    (disc_dir / "Alpha.cue").write_text('FILE "track01.bin" BINARY\n', encoding="utf-8")
    (disc_dir / "track01.bin").write_bytes(b"\x00" * 64)

    res = import_watch_folder(watch, lib, move=True, min_age_seconds=0)
    assert res["imported"] == []
    assert existing.read_bytes() == b"OLD"
    assert larger.exists()
    assert (watch / "Game.nsp").exists()
    assert (disc_dir / "Alpha.cue").exists()


def test_import_watch_folder_respects_platform_folders_and_nested_layout(tmp_path):
    watch = tmp_path / "downloads"
    lib = tmp_path / "roms"
    watch.mkdir()
    lib.mkdir()
    (watch / "Sonic.gen").write_bytes(b"\x01" * 128)

    res = import_watch_folder(
        watch,
        lib,
        move=False,
        layout="nested",
        platform_folders={"genesis-slash-megadrive": "MegaDrive"},
        min_age_seconds=0,
    )
    assert len(res["imported"]) == 1
    assert (lib / "MegaDrive" / "roms" / "Sonic.gen").exists()


def test_import_watch_folder_refuses_overlapping_library_path(tmp_path):
    lib = tmp_path / "roms"
    lib.mkdir()
    res = import_watch_folder(lib, lib, move=True, min_age_seconds=0)
    assert res["imported"] == []
    assert res["errors"]
