"""Tests for optional completed-downloads watch folder auto-import."""

from __future__ import annotations

from romarr.watch_import import detect_platform, import_watch_folder


def test_detect_platform_from_extension_and_tags(tmp_path):
    assert detect_platform(tmp_path / "It Takes Two [010092A0172E4000][v0].nsp") == "switch"
    assert detect_platform(tmp_path / "Secret Agent Clank.cso") == "psp"
    assert detect_platform(tmp_path / "Mytran Wars.iso", parent_hint="[PSP] Mytran Wars [FULL]") == "psp"
    assert detect_platform(tmp_path / "Game (PS2).iso") == "ps2"
    assert detect_platform(tmp_path / "readme.txt") is None
    assert detect_platform(tmp_path / "Game.nsp.!qB") is None


def test_import_watch_folder_moves_and_cleans_empty_subdir(tmp_path):
    watch = tmp_path / "downloads"
    lib = tmp_path / "roms"
    (watch / "It Takes Two [NSP]").mkdir(parents=True)
    lib.mkdir()

    src = watch / "It Takes Two [NSP]" / "It Takes Two [010092A0172E4000][v0].nsp"
    src.write_bytes(b"PFS0" + b"\x00" * 128)
    psp = watch / "Secret Agent Clank.cso"
    psp.write_bytes(b"CISO" + b"\x00" * 64)

    res = import_watch_folder(watch, lib, move=True, min_age_seconds=0)
    assert len(res["imported"]) == 2
    assert set(res["platforms"]) == {"switch", "psp"}
    assert (lib / "switch" / src.name).exists()
    assert (lib / "psp" / psp.name).exists()
    assert not src.exists()
    assert not psp.exists()
    assert not (watch / "It Takes Two [NSP]").exists()


def test_import_watch_folder_copy_mode_preserves_source_and_skips_partial(tmp_path):
    watch = tmp_path / "downloads"
    lib = tmp_path / "roms"
    (watch / "Active Download").mkdir(parents=True)
    lib.mkdir()

    partial_dir = watch / "Active Download"
    (partial_dir / "Game.nsp").write_bytes(b"PFS0" + b"\x00" * 64)
    (partial_dir / "Game.nsp.!qB").write_bytes(b"partial")

    ready = watch / "Super Metroid.sfc"
    ready.write_bytes(b"\x01" * 256)

    res = import_watch_folder(watch, lib, move=False, min_age_seconds=0)
    assert len(res["imported"]) == 1
    assert res["platforms"] == ["snes"]
    assert (lib / "snes" / "Super Metroid.sfc").exists()
    assert ready.exists()
    assert not (lib / "switch" / "Game.nsp").exists()


def test_import_watch_folder_refuses_overlapping_library_path(tmp_path):
    lib = tmp_path / "roms"
    lib.mkdir()
    res = import_watch_folder(lib, lib, move=True, min_age_seconds=0)
    assert res["imported"] == []
    assert res["errors"]
