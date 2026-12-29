"""Revision advice keeps RetroAchievements support and recommends the supported release."""

from __future__ import annotations

from romarr.revision_upgrades import compare_upgrade, scan_upgrade_candidates

ORIGINAL = "Alien 3 (USA).sfc"
REV1 = "Alien 3 (USA) (Rev 1).zip"


def test_compare_without_support_data_is_unchanged():
    out = compare_upgrade(ORIGINAL, REV1)
    assert out["upgrade"] is True, "Rev 1 is newer by name"
    assert "retroachievements" not in out, "no new key when no support data is given"


def test_a_supported_original_is_not_advised_away():
    out = compare_upgrade(ORIGINAL, REV1, supported=["Alien 3 (USA)"])
    assert out["upgrade"] is False, "Rev 1 would lose RetroAchievements support"
    assert out["retroachievements"] == {"current": True, "candidate": False}
    assert any("RetroAchievements" in r for r in out["reasons"]), out["reasons"]


def test_an_unsupported_revision_is_advised_toward_the_supported_one():
    out = compare_upgrade(REV1, ORIGINAL, supported=["Alien 3 (USA)"])
    assert out["upgrade"] is True, "the older original is the supported release"
    assert out["retroachievements"] == {"current": False, "candidate": True}
    assert any("RetroAchievements" in r for r in out["reasons"]), out["reasons"]


def test_support_on_both_or_neither_side_keeps_the_name_order():
    both = compare_upgrade(ORIGINAL, REV1, supported=["Alien 3 (USA)", "Alien 3 (USA) (Rev 1)"])
    assert both["upgrade"] is True and both["retroachievements"] == {"current": True, "candidate": True}
    neither = compare_upgrade(ORIGINAL, REV1, supported=["Alien 3 (Europe)"])
    assert neither["upgrade"] is True and neither["retroachievements"] == {"current": False, "candidate": False}
    empty = compare_upgrade(REV1, ORIGINAL, supported=[])
    assert empty["upgrade"] is False, "an empty list supports nothing, so names decide"
    assert empty["retroachievements"] == {"current": False, "candidate": False}


def test_release_names_match_without_extension_case_or_extra_spaces():
    out = compare_upgrade("ALIEN 3  (usa).zip", REV1, supported=["alien 3 (USA).sfc"])
    assert out["retroachievements"] == {"current": True, "candidate": False}
    assert out["upgrade"] is False


GAMES = [
    {"id": "1", "name": "Alien 3", "file_name": REV1, "platform": "snes"},
    {"id": "2", "name": "Star Fox 2", "file_name": "Star Fox 2 (USA) (Beta).sfc", "platform": "snes"},
    {"id": "3", "name": "Metroid Beta", "file_name": "Metroid (USA) (Beta).sfc", "platform": "snes"},
    {"id": "4", "name": "Zombies", "file_name": "Zombies Ate My Neighbors (USA).zip", "platform": "snes"},
]
RA = {
    "1": {"supported": False, "releases": ["Alien 3 (USA)", "Alien 3 (Europe)"]},
    "2": {"supported": True, "releases": ["Star Fox 2 (USA) (Beta)"]},
    "4": {"supported": False, "releases": []},
}


def test_a_dotted_version_is_part_of_the_name_not_an_extension():
    for supported in ("Alien 3 (USA) v1.0", "Alien 3 (USA) v1.0.sfc"):
        out = compare_upgrade("Alien 3 (USA) v1.0.sfc", REV1, supported=[supported])
        assert out["retroachievements"]["current"] is True and out["upgrade"] is False, (supported, out)


def test_scan_without_support_data_is_unchanged():
    out = scan_upgrade_candidates(GAMES)
    assert set(out) == {"scanned", "upgradeable_count", "tier_breakdown", "opportunities"}
    assert [o["id"] for o in out["opportunities"]] == ["2", "3"], "only the betas"
    assert all("target_release" not in o for o in out["opportunities"])


def test_scan_recommends_the_top_supported_release_for_an_unsupported_file():
    out = scan_upgrade_candidates(GAMES, retroachievements=RA)
    by_id = {o["id"]: o for o in out["opportunities"]}
    alien = by_id["1"]
    assert alien["target_release"] == "Alien 3 (USA)", "the first release, in the caller's criteria order"
    assert alien["retroachievements"] == "unsupported"
    assert alien["current_revision"] == "Rev 1" and alien["target_tier"] == "retail"
    assert "Alien 3 (USA)" in alien["reason"] and "RetroAchievements" in alien["reason"]


def test_scan_keeps_a_supported_file_and_falls_back_without_support_data():
    out = scan_upgrade_candidates(GAMES, retroachievements=RA)
    ids = [o["id"] for o in out["opportunities"]]
    assert "2" not in ids, "a supported beta keeps its achievements"
    assert "3" in ids and "target_release" not in out["opportunities"][ids.index("3")], "no entry: tier rule"
    assert "4" not in ids, "unsupported, but nothing supported to recommend"
    assert ids == ["1", "3"], "library order is kept"
    assert out["upgradeable_count"] == 2
    assert out["retroachievements_checked"] == 3 and out["retroachievements_supported"] == 1


def test_scan_caps_the_list_but_counts_everything():
    many = [{"id": str(i), "name": "Alien 3", "file_name": REV1, "platform": "snes"} for i in range(600)]
    support = {str(i): {"supported": False, "releases": ["Alien 3 (USA)"]} for i in range(600)}
    out = scan_upgrade_candidates(many, retroachievements=support)
    assert out["upgradeable_count"] == 600 and len(out["opportunities"]) == 500


def test_the_target_tier_is_the_target_release_tier():
    games = [{"id": "1", "name": "Star Fox 2", "file_name": "Star Fox 2 (USA).sfc", "platform": "snes"}]
    out = scan_upgrade_candidates(games, retroachievements={
        "1": {"supported": False, "releases": ["Star Fox 2 (USA) (Beta)"]}})
    assert out["opportunities"][0]["target_tier"] == "beta"


def test_the_same_game_id_in_two_libraries_is_two_files():
    from romarr.revision_upgrades import scan_upgrade_candidates, support_key
    rows = [{"id": "1", "library_id": "a", "file_name": "Alien 3 (USA).sfc"},
            {"id": "1", "library_id": "b", "file_name": "Alien 3 (USA) (Rev 1).sfc"}]
    support = {support_key("1", "a"): {"supported": True, "releases": []},
               support_key("1", "b"): {"supported": False, "releases": ["Alien 3 (USA)"]}}
    out = scan_upgrade_candidates(rows, retroachievements=support)
    assert [o["title"] for o in out["opportunities"]] == ["Alien 3 (USA) (Rev 1).sfc"], out["opportunities"]
    assert out["retroachievements_supported"] == 1
