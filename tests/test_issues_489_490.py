"""Regression tests for issues #489 (Igir link+extract rejection) and #490 (--prefer-revision, --prefer-retail, report MISSING/UNUSED)."""

from __future__ import annotations

from pathlib import Path

from romarr import hub
from romarr.hub import build_igir_command, igir_profile_from_settings
from romarr.ui import page


# --- Issue #489: link + extract mutual exclusion & checkbox override ---

def test_489_hardlink_mode_never_emits_extract_or_zip():
    profile = igir_profile_from_settings({"prefer_hardlinks": True})
    cmd = build_igir_command({**profile, "dry_run": False})

    assert cmd[0] == "igir"
    assert "link" in cmd
    assert "copy" not in cmd
    assert "extract" not in cmd
    assert "zip" not in cmd
    assert "test" in cmd
    assert "report" in cmd


def test_489_unticking_hardlinks_in_request_restores_copy_extract_even_when_saved_on():
    saved_profile = igir_profile_from_settings({"prefer_hardlinks": True})
    # Simulates POST /api/v1/hub/igir merging body={prefer_hardlinks: False, dry_run: False}
    merged = {**saved_profile, "prefer_hardlinks": False, "dry_run": False}
    cmd = build_igir_command(merged)

    assert "copy" in cmd
    assert "extract" in cmd
    assert "link" not in cmd
    assert "test" in cmd
    assert "report" in cmd


def test_489_explicit_link_and_extract_in_commands_defensively_strips_extract_and_zip():
    cmd = build_igir_command({
        "commands": ["link", "extract", "zip", "test", "report"],
        "dry_run": False,
    })
    assert "link" in cmd
    assert "extract" not in cmd
    assert "zip" not in cmd
    assert "test" in cmd
    assert "report" in cmd


def test_489_run_igir_falls_back_to_copy_extract_when_input_has_archives(tmp_path: Path, monkeypatch):
    inp = tmp_path / "roms"
    inp.mkdir()
    (inp / "Super Mario Land (USA).zip").write_bytes(b"PK\x03\x04fakezip")

    res = hub.run_igir({
        "input_dirs": [str(inp)],
        "output_dir": str(tmp_path / "out"),
        "dat_dirs": [str(tmp_path / "dats")],
        "prefer_hardlinks": True,
        "dry_run": False,
        "preview_only": True,
    })
    assert res["ok"] is True
    assert res.get("archive_fallback") is True
    assert "warning" in res and "archive" in res["warning"].lower()
    assert "copy extract" in res["command"]
    assert "link " not in res["command"]


# --- Issue #490: --prefer-revision newer, --prefer-retail, report MISSING/UNUSED ---

def test_490_single_1g1r_defaults_to_prefer_revision_newer_and_prefer_retail():
    cmd = build_igir_command({"dry_run": True})
    assert "--single" in cmd
    assert "--prefer-revision" in cmd
    assert cmd[cmd.index("--prefer-revision") + 1] == "newer"
    assert "--prefer-retail" in cmd


def test_490_prefer_revision_supports_older_and_none():
    cmd_older = build_igir_command({"prefer_revision": "older", "dry_run": True})
    assert cmd_older[cmd_older.index("--prefer-revision") + 1] == "older"

    cmd_none = build_igir_command({"prefer_revision": "", "prefer_retail": False, "dry_run": True})
    assert "--prefer-revision" not in cmd_none
    assert "--prefer-retail" not in cmd_none


def test_490_parse_igir_report_csv_extracts_missing_and_unused(tmp_path: Path):
    csv_path = tmp_path / "igir-test.csv"
    csv_path.write_text(
        "DAT Name,Game Name,Status,ROM Files,Input Files\n"
        "SNES,Donkey Kong Country (USA),MISSING,Donkey Kong Country (USA).sfc,\n"
        "SNES,Mega Man X (USA),FOUND,Mega Man X (USA).sfc,/in/Mega Man X (USA).sfc\n"
        "SNES,,UNUSED,,/in/Donkey Kong Country (USA) (Rev 2).sfc\n",
        encoding="utf-8",
    )
    parsed = hub.parse_igir_report_csv(csv_path)
    assert parsed["counts"]["MISSING"] == 1
    assert parsed["counts"]["FOUND"] == 1
    assert parsed["counts"]["UNUSED"] == 1
    assert len(parsed["missing"]) == 1
    assert parsed["missing"][0]["game"] == "Donkey Kong Country (USA)"
    assert len(parsed["unused"]) == 1
    assert "Rev 2" in parsed["unused"][0]["file"]


def test_490_ui_exposes_revision_and_retail_controls():
    html = page()
    assert "igir-rev" in html
    assert "igir-retail" in html


def test_igir_timeout_defaults_and_can_be_set_by_operator(monkeypatch, tmp_path):
    """The production subprocess uses seconds from the environment or an explicit override."""
    import subprocess

    timeouts = []

    def expire(*args, timeout, **kwargs):
        timeouts.append(timeout)
        raise subprocess.TimeoutExpired(args[0], timeout)

    monkeypatch.setattr(hub, "igir_status", lambda: {"available": True, "binary": "igir"})
    monkeypatch.setattr(hub, "HOME", tmp_path / "rom-hub")  # /opt is read-only on a Mac
    monkeypatch.setattr(subprocess, "run", expire)
    cfg = {"commands": ["copy"]}
    monkeypatch.delenv("ROMARR_IGIR_TIMEOUT", raising=False)
    assert not hub.run_igir(cfg)["ok"]
    monkeypatch.setenv("ROMARR_IGIR_TIMEOUT", "7200")
    assert hub.run_igir(cfg)["error"] == "Igir timed out after 7200 seconds"
    assert not hub.run_igir(cfg, timeout=90)["ok"]
    for invalid in ("oops", "0", "-10"):
        monkeypatch.setenv("ROMARR_IGIR_TIMEOUT", invalid)
        assert not hub.run_igir(cfg)["ok"]

    assert timeouts == [600, 7200, 90, 600, 600, 600]
