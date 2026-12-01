"""Upstream recommendation changes are validated before they can be defaults.

The fixtures here are small synthetic documents shaped like rom-converto's
"Recommended formats" section; none of upstream's text is reproduced.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from romarr import emulators, format_catalog, format_upstream as up, platforms
from romarr.format_catalog import FORMATS, NON_CATALOG_TARGETS, load

DOC = """# Formats

## Recommended formats

| Console / media | Recommended format | Target and limits |
|---|---|---|
{rows}

## Organize targets
| Not | A | Row |
"""

ROWS = {
    "3ds": "| Nintendo 3DS | Z3DS (`.zcci`) | something |",
    "gc-wii": "| GameCube / Wii | RVZ | something |",
    "wiiu": "| Wii U | WUA | something |",
    "switch": "| Switch | NSP / XCI for playback | NSZ is storage |",
    "psx": "| PlayStation | CHD | something |",
    "ps2": "| PlayStation 2 | CHD for emulation; ZSO for hardware | something |",
    "psp": "| PSP | CSO | something |",
    "saturn": "| Saturn | CHD | something |",
    "dc": "| Dreamcast | CHD | something |",
    "xbox": "| Xbox | XISO (`.iso`) | something |",
    "xbox360": "| Xbox 360 | ZAR | something |",
    "laserdisc": "| LaserDisc | CHD | something |",
}


def doc(**changes) -> str:
    rows = dict(ROWS)
    for key, value in changes.items():
        if value is None:
            rows.pop(key)
        else:
            rows[key] = value
    return DOC.format(rows="\n".join(rows.values()))


def changes_for(text: str):
    candidate = up.parse_table(text)
    return {c.row: c for c in up.validate(up.diff(candidate), candidate)}


# ----------------------------------------------------------------- parsing --

def test_the_table_is_parsed_into_families():
    rows = up.parse_table(doc())
    assert rows["ps2"].families == {"chd", "zso"}
    assert rows["switch"].families == {"nsp", "xci"}      # not the NSZ in the other column
    assert rows["xbox"].families == {"xiso"}
    assert rows["3ds"].families == {"z3ds"}
    assert rows["laserdisc"].console == "LaserDisc"


def test_a_document_with_no_table_is_reported_not_trusted():
    assert up.parse_table("# Formats\nnothing here\n") == {}
    result = up.check("# Formats\n")
    assert result["table_found"] is False


# ------------------------------------------------------------------- diffing --

def test_an_unchanged_upstream_changes_nothing():
    assert changes_for(doc()) == {}
    result = up.check(doc(), commit=load()["upstream"]["doc_commit"])
    assert result["drift"] is False and result["rows_seen"] == len(ROWS)


def test_a_moved_upstream_commit_is_drift_even_with_the_same_table():
    assert up.check(doc(), commit="deadbeef")["drift"] is True


def test_a_format_ROMarr_can_write_and_has_proof_for_is_promotable():
    found = changes_for(doc(psp="| PSP | CSO; CHD | x |"))["psp"]
    assert found.added == {"chd"} and found.promotable and found.blockers == []


def test_a_format_ROMarr_cannot_write_is_blocked():
    found = changes_for(doc(saturn="| Saturn | CHD; PBP | x |"))["saturn"]
    assert not found.promotable
    assert any("cannot write pbp" in b for b in found.blockers)


def test_a_format_with_no_round_trip_evidence_is_blocked():
    found = changes_for(doc(psx="| PlayStation | CHD; XISO | x |"))["psx"]
    assert any("no round-trip evidence" in b for b in found.blockers)


def test_an_unrecognised_format_word_blocks_the_change():
    found = changes_for(doc(psp="| PSP | Frobnitz | x |"))["psp"]
    assert any("frobnitz" in b for b in found.blockers)


def test_a_format_ROMarr_has_never_heard_of_is_blocked():
    found = changes_for(doc(xbox360="| Xbox 360 | ZAR; NKIT | x |"))["xbox360"]
    assert not found.promotable


def test_a_new_console_is_a_change_to_review():
    found = changes_for(doc(extra="| Neo Geo CD | CHD | x |"))["neo-geo-cd"]
    assert found.kind == "added-row" and found.added == {"chd"}


def test_a_dropped_recommendation_is_flagged_for_review():
    found = changes_for(doc(saturn=None))["saturn"]
    assert found.kind == "removed-row"
    assert any("review" in w for w in found.warnings)
    shrunk = changes_for(doc(ps2="| PlayStation 2 | CHD | x |"))["ps2"]
    assert shrunk.removed == {"zso"} and shrunk.warnings


def test_a_console_romarr_declined_is_not_a_change():
    assert "laserdisc" not in changes_for(doc(laserdisc="| LaserDisc | CHD; AVI | x |"))
    assert "laserdisc" in load()["declined_rows"]


def test_defaults_never_come_from_the_network_or_the_checker():
    """The runtime table is the file; checking upstream does not edit it."""
    before = format_catalog.load()["platforms"]["psp"]["players"]["ppsspp"]["formats"][:]
    up.check(doc(psp="| PSP | CHD | x |"))
    assert format_catalog.load()["platforms"]["psp"]["players"]["ppsspp"]["formats"] == before


# ------------------------------------------------------ the table is sound --

def test_every_player_is_a_known_emulator_or_loader():
    known = {entry[0] for entry in emulators.CATALOG} | NON_CATALOG_TARGETS
    data = load()
    players = {p for e in data["platforms"].values() for p in e["players"]}
    players |= set(data["cartridge"]["players"])
    assert players <= known, players - known


def test_every_platform_and_format_in_the_table_exists():
    data = load()
    for slug, entry in data["platforms"].items():
        assert platforms.by_slug(slug), slug
        assert entry["default_player"] in entry["players"], slug
        for key, spec in entry["players"].items():
            assert spec["basis"] in ("rom-converto", "romarr"), (slug, key)
            assert spec["note"], (slug, key)
            for fid in spec["formats"] + spec.get("also_reads", []):
                assert fid in FORMATS, (slug, key, fid)
            if spec["basis"] == "rom-converto":
                assert spec.get("upstream_row"), (slug, key)
    for spec in data["cartridge"]["players"].values():
        assert all(f in FORMATS for f in spec["formats"])


def test_validated_families_are_ones_romarr_can_write_and_restore():
    for family in load()["validated"]:
        formats = [f for f in FORMATS.values() if f.family == family]
        assert any(f.writable and f.restore_mode and not f.unverifiable
                   for f in formats), family


def test_upstream_attribution_is_recorded_in_the_data():
    meta = load()["upstream"]
    assert meta["repo"] == "https://github.com/DevYukine/rom-converto"
    assert meta["license"] == "MIT" and meta["doc_commit"]


def test_the_docs_credit_rom_converto_and_its_licence():
    text = (Path(__file__).resolve().parent.parent / "docs" / "CONVERSION.md").read_text(
        encoding="utf-8")
    assert "DevYukine/rom-converto" in text and "MIT" in text
    assert "docs/formats.md" in text


@pytest.mark.network
def test_the_live_upstream_document_still_parses():
    import urllib.request
    url = ("https://raw.githubusercontent.com/DevYukine/rom-converto/main/"
           "docs/formats.md")
    with urllib.request.urlopen(url, timeout=30) as reply:      # noqa: S310
        text = reply.read().decode("utf-8")
    result = up.check(text)
    assert result["table_found"] and result["rows_seen"] >= 8
