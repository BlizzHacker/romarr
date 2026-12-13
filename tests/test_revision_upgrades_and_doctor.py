"""Tests for the Revision Upgrade Engine and Library Doctor health analyzer."""

from __future__ import annotations

from romarr.library_doctor import scan_library_health
from romarr.revision_upgrades import (
    TIER_BAD_DUMP,
    TIER_BETA,
    TIER_PROTO,
    TIER_RETAIL,
    classify_release,
    compare_upgrade,
    scan_upgrade_candidates,
)


def test_classify_release_tiers_and_revisions():
    assert classify_release("Super Mario 64 (USA) [b1].z64").tier == TIER_BAD_DUMP
    assert classify_release("Zelda (USA) (Proto).z64").tier == TIER_PROTO
    assert classify_release("Metroid (USA) (Beta 2).sfc").tier == TIER_BETA
    r1 = classify_release("Ocarina of Time (USA) (Rev 1).z64")
    r2 = classify_release("Ocarina of Time (USA) (Rev 2).z64")
    assert r1.tier == TIER_RETAIL and r2.tier == TIER_RETAIL
    assert r2.revision > r1.revision


def test_compare_upgrade_beta_to_retail_and_rev_bumps():
    u1 = compare_upgrade("Chrono Trigger (USA) (Beta).sfc", "Chrono Trigger (USA).sfc")
    assert u1["upgrade"] is True
    assert "beta -> retail" in u1["reasons"][0]

    u2 = compare_upgrade("GoldenEye 007 (USA) (Rev A).z64", "GoldenEye 007 (USA) (Rev B).z64")
    assert u2["upgrade"] is True
    assert "Rev A -> Rev B" in u2["reasons"][0]

    downgrade = compare_upgrade("Super Metroid (USA).sfc", "Super Metroid (USA) (Proto).sfc")
    assert downgrade["upgrade"] is False


def test_scan_upgrade_candidates_reports_non_retail_games():
    res = scan_upgrade_candidates([
        {"id": "1", "name": "Star Fox 2 (Beta)", "file_name": "Star Fox 2 (USA) (Beta).sfc", "platform": "snes"},
        {"id": "2", "name": "Super Metroid", "file_name": "Super Metroid (USA).sfc", "platform": "snes"},
    ])
    assert res["scanned"] == 2
    assert res["upgradeable_count"] == 1
    assert res["opportunities"][0]["current_tier"] == "beta"


def test_library_doctor_detects_broken_cue_empty_files_duplicates_and_savings(tmp_path):
    psx = tmp_path / "psx"
    psx.mkdir()
    # Broken .cue pointing to missing .bin
    (psx / "BrokenGame.cue").write_text('FILE "MissingTrack.bin" BINARY\n  TRACK 01 MODE2/2352\n', encoding="utf-8")
    # Valid .cue + .bin
    (psx / "GoodGame.cue").write_text('FILE "GoodGame.bin" BINARY\n', encoding="utf-8")
    (psx / "GoodGame.bin").write_bytes(b"\x00" * (12 * 1024 * 1024))
    # Empty 0-byte file
    snes = tmp_path / "snes"
    snes.mkdir()
    (snes / "Corrupt.sfc").write_bytes(b"")
    # Duplicate multi-region titles
    (snes / "Super Metroid (USA).sfc").write_bytes(b"A" * 4096)
    (snes / "Super Metroid (Europe).sfc").write_bytes(b"B" * 4096)

    report = scan_library_health(tmp_path)
    assert report["ok"] is True
    assert report["summary"]["broken_cues"] == 1
    assert report["summary"]["empty_files"] == 1
    assert report["summary"]["duplicate_groups"] == 1
    assert report["summary"]["compressible_disc_count"] == 1
    assert report["summary"]["estimated_compression_savings_bytes"] > 0
    assert 0 <= report["health_score"] < 100


def test_library_doctor_preserves_multidisc_titles_and_normalizes_dotted_versions(tmp_path):
    psx = tmp_path / "psx"
    psx.mkdir()
    (psx / "Final Fantasy VII (USA) (Disc 1).chd").write_bytes(b"1" * 1024)
    (psx / "Final Fantasy VII (USA) (Disc 2).chd").write_bytes(b"2" * 1024)
    report = scan_library_health(tmp_path)
    assert report["summary"]["duplicate_groups"] == 0
    assert classify_release("Game (v1.0).rom").revision == classify_release("Game (v1.0.0).rom").revision


def test_doctor_respects_env_max_files_and_reports_truncation(tmp_path, monkeypatch):
    for i in range(12):
        p = tmp_path / "snes" / f"Game {i} (USA).sfc"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1024)
    monkeypatch.setenv("ROMARR_DOCTOR_MAX_FILES", "10")
    res = scan_library_health(tmp_path)
    assert res["ok"] is True
    assert res["truncated"] is True
    assert res["total_files"] == 10
    assert res["max_files"] == 10

    monkeypatch.setenv("ROMARR_DOCTOR_MAX_FILES", "50")
    full = scan_library_health(tmp_path)
    assert full["truncated"] is False
    assert full["total_files"] == 12
    assert full["max_files"] == 50


def test_doctor_avoids_false_duplicates_for_folders_tracks_and_variant_tags(tmp_path):
    files = [
        "vic20/Clowns (Japan, USA) (En) (Joystick).a0",
        "vic20/Clowns (Japan, USA) (En) (Paddle).a0",
        "vic20/Cannonball Blitz (Japan, USA) (En)/Cannonball Blitz (Japan, USA) (En).a0",
        "vic20/Cannonball Blitz (Japan, USA) (En)/Cannonball Blitz (Japan, USA) (En).20",
        "gc/Pokemon Colosseum (USA).rvz",
        "gc/Pokemon Colosseum (USA) (Bonus Disc).rvz",
        "psx/Gran Turismo 2 (USA) (Arcade Mode) (Rev 1).chd",
        "psx/Gran Turismo 2 (USA) (Simulation Mode) (Rev 2).chd",
        "dreamcast/Deep Fighter (USA) (Disc 1)/Deep Fighter (USA) (Disc 1) (Track 01).bin",
        "dreamcast/Deep Fighter (USA) (Disc 1)/Deep Fighter (USA) (Disc 1) (Track 02).bin",
        "wii/Sonic The Hedgehog 2 (USA) (SMD) (Virtual Console).wad",
        "wii/Sonic The Hedgehog 2 (USA) (SMS) (Virtual Console).wad",
        "wii/Punch-Out!! (USA) (Rev 1).rvz",
        "wii/Punch-Out!! (USA) (NES) (Virtual Console).wad",
    ]
    for rel in files:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1024)

    res = scan_library_health(tmp_path)
    assert res["duplicate_groups"] == []
    assert res["health_score"] == 100

    # Real duplicate in the platform root (same game, different revision) is still caught
    (tmp_path / "snes").mkdir(exist_ok=True)
    (tmp_path / "snes" / "Super Mario World (USA).sfc").write_bytes(b"a" * 2048)
    (tmp_path / "snes" / "Super Mario World (USA) (Rev 1).sfc").write_bytes(b"b" * 2048)
    res2 = scan_library_health(tmp_path)
    assert len(res2["duplicate_groups"]) == 1
    assert res2["duplicate_groups"][0]["platform"] == "snes"
    assert res2["duplicate_groups"][0]["count"] == 2
