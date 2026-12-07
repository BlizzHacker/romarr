"""GameVault as a library backend (competitor gap #10)."""
from __future__ import annotations

from pathlib import Path

import pytest

from romarr import gamevault as gv
from romarr.libraries import LIBRARY_TYPES, GameVaultLibrary, build_library_from_config
from romarr.library import ImportResult


@pytest.mark.parametrize("title,ext,version,year,expected", [
    ("Hollow Knight", ".zip", "", "", "Hollow Knight.zip"),
    ("Hollow Knight", ".zip", "1.5.78", 2017, "Hollow Knight (v1.5.78) (2017).zip"),
    ("Fallout 3 (GOTY)", "7z", "v1.7", "", "Fallout 3 [GOTY] (v1.7).7z"),
    ('Bad: Name? <x>', ".iso", "latest", "17", "Bad Name x.iso"),
    ("con", ".zip", "", "", "con_.zip"),
    ("   ", ".zip", "", "", ""),
])
def test_filename_follows_gamevaults_convention(title, ext, version, year, expected):
    assert gv.filename(title, ext, version=version, year=year) == expected


def test_version_in_needs_exactly_one():
    assert gv.version_in("Hollow.Knight.v1.5.78-GOG") == "1.5.78"
    assert gv.version_in("Game.v1.0.Update.v1.2") == ""
    assert gv.version_in("Game-REPACK") == ""


def test_rename_outcomes_renames_pc_files_only(tmp_path):
    lib = tmp_path / "files" / "win"
    lib.mkdir(parents=True)
    single = lib / "hollow_knight_setup.zip"
    single.write_bytes(b"x")
    folder = lib / "Install Set"
    folder.mkdir()
    taken = lib / "Celeste (v1.4).zip"
    taken.write_bytes(b"y")
    other = lib / "celeste.zip"
    other.write_bytes(b"z")
    outcomes = [ImportResult(True, single), ImportResult(True, folder),
                ImportResult(False, None, "failed")]
    out = gv.rename_outcomes(outcomes, "win", "Hollow Knight (2017 Edition)",
                             release="Hollow.Knight.v1.5.78-GOG")
    assert out[0].destination == lib / "Hollow Knight [2017 Edition] (v1.5.78).zip"
    assert out[0].destination.exists() and not single.exists()
    assert out[1].destination == folder and out[2] is outcomes[2]
    # An existing name is never overwritten, and other platforms are untouched.
    kept = gv.rename_outcomes([ImportResult(True, other)], "win", "Celeste", release="Celeste.v1.4")
    assert kept[0].destination == other and taken.read_bytes() == b"y"
    snes = lib / "mario.sfc"
    snes.write_bytes(b"r")
    assert gv.rename_outcomes([ImportResult(True, snes)], "snes", "Mario")[0].destination == snes


def test_library_type_builds_a_folder_backend(tmp_path):
    assert LIBRARY_TYPES["gamevault"]["label"] == "GameVault"
    assert not any(f["name"] == "url" for f in LIBRARY_TYPES["gamevault"]["fields"])
    lib = build_library_from_config({"type": "gamevault", "path": str(tmp_path)})
    assert isinstance(lib, GameVaultLibrary) and lib.configured and lib.name == "GameVault"


def test_docs_explain_the_limits():
    text = (Path(__file__).resolve().parent.parent / "docs" / "GAMEVAULT.md").read_text(encoding="utf-8")
    assert "PC games only" in text and "Title (vX) (Year).ext" in text


def test_487_early_access_tag_added_to_gamevault_filename(tmp_path):
    assert gv.is_early_access("Hades.II.Early.Access.v0.9-TENOKE") is True
    assert gv.is_early_access("Palworld (Early Access)") is True
    assert gv.is_early_access("Hollow.Knight.v1.5.78-GOG") is False
    assert gv.filename("Hades II", ".zip", version="0.9", year=2024, early_access=True) == (
        "Hades II (v0.9) (EarlyAccess) (2024).zip"
    )

    lib = tmp_path / "files" / "win"
    lib.mkdir(parents=True)
    src = lib / "hades2_ea.zip"
    src.write_bytes(b"ea")
    out = gv.rename_outcomes(
        [ImportResult(True, src)],
        "win",
        "Hades II",
        release="Hades.II.Early.Access.v0.9-TENOKE",
        year=2024,
    )
    assert out[0].destination == lib / "Hades II (v0.9) (EarlyAccess) (2024).zip"
    assert out[0].destination.exists()
