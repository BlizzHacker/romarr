"""Regression tests for issues #459 (Igir settings/filters) and #460 (No-Intro language inference)."""

from __future__ import annotations

from romarr.collections import Policy, build_plan
from romarr.dat import parse_dat
from romarr.hub import build_igir_command, igir_profile_from_settings
from romarr.ui import page


_NOINTRO_XML = """<?xml version="1.0"?>
<datafile>
  <header><name>Nintendo - Game Boy (Parent-Clone)</name></header>
  <game name="A-mazing Tater (USA)">
    <rom name="A-mazing Tater (USA).gb" size="65536" crc="11111111"/>
  </game>
  <game name="Adventure Island (USA, Europe)">
    <rom name="Adventure Island (USA, Europe).gb" size="65536" crc="22222222"/>
  </game>
  <game name="French Canada Only (Canada) (Fr)">
    <rom name="French Canada Only (Canada) (Fr).gb" size="65536" crc="33333333"/>
  </game>
  <game name="Japan Only (Japan)">
    <rom name="Japan Only (Japan).gb" size="65536" crc="44444444"/>
  </game>
  <game name="Multi Cart (Europe) (En,Fr,De)">
    <rom name="Multi Cart (Europe) (En,Fr,De).gb" size="65536" crc="55555555"/>
  </game>
</datafile>
"""


def test_460_nointro_dat_without_language_attrs_keeps_english_region_titles():
    dat = parse_dat(_NOINTRO_XML)
    policy = Policy(
        regions=("usa", "world"),
        region_mode="strict",
        preferred_languages=("en",),
        translation_policy="fill",
        translation_langs=("en",),
    )
    plan = build_plan(dat, {}, policy)
    names = {t.name for t in plan.titles}

    # Untagged USA / USA,Europe dumps are English by No-Intro convention
    assert "A-mazing Tater (USA)" in names
    assert "Adventure Island (USA, Europe)" in names
    # Explicitly non-English (Canada) (Fr) must stay excluded
    assert "French Canada Only (Canada) (Fr)" not in names
    # Japan-only stays out of USA/World strict plan
    assert "Japan Only (Japan)" not in names
    assert len(plan.titles) == 2


def test_459_igir_profile_uses_saved_settings_and_emits_strict_and_clean_flags():
    profile = igir_profile_from_settings({
        "preferred_regions": ["USA", "World", "Europe", "Australia", "UK"],
        "preferred_languages": ["en"],
        "dat_path": "/data/dats",
        "prefer_hardlinks": True,
        "region_mode": "strict",
    })
    assert profile["prefer_regions"] == ["USA", "WORLD", "EUR", "AUS", "UK"]
    assert profile["prefer_languages"] == ["EN"]
    assert profile["dat_dirs"] == ["/data/dats"]
    assert profile["prefer_hardlinks"] is True
    assert profile["strict_regions"] is True

    cmd = build_igir_command({
        **profile,
        "strict_languages": True,
        "no_unlicensed": True,
        "no_bios": True,
        "dry_run": False,
    })
    assert cmd[0] == "igir"
    assert "link" in cmd and "copy" not in cmd
    assert "--filter-region" in cmd
    assert cmd[cmd.index("--filter-region") + 1] == "USA,WORLD,EUR,AUS,UK"
    # Strict languages rank with --prefer-language, never Igir's hard
    # --filter-language gate, which drops "(En-US,En-GB,Fr,...)" names (#507).
    assert "--filter-language" not in cmd
    assert cmd[cmd.index("--prefer-language") + 1] == "EN"
    assert "--no-unlicensed" in cmd
    assert "--no-bios" in cmd

    # Dry-run drops write commands and runs read-only test + report
    dry = build_igir_command({**profile, "dry_run": True})
    assert "link" not in dry and "copy" not in dry
    assert "test" in dry and "report" in dry


def test_459_ui_exposes_igir_language_strict_clean_and_link_controls():
    html = page()
    for elem_id in ("igir-lang", "igir-strict", "igir-clean", "igir-link"):
        assert elem_id in html, f"missing {elem_id} in UI"
