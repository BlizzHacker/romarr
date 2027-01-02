"""Repair cases from ROMarr's own check and a RAChecker handoff, merged by hash."""

import pytest

from romarr.repairs import (
    MAX_CANDIDATES,
    MAX_ITEMS,
    Candidate,
    Case,
    bases_for,
    case_state,
    cases_from_handoff,
    cases_from_scan,
    merge_cases,
    patch_bases,
)

OLD = "a" * 32        # Alien 3 (USA) (Rev 1), unsupported
USA = "b" * 32        # Alien 3 (USA), supported
EUR = "c" * 32        # Alien 3 (Europe), supported
CT_OLD = "d" * 32     # Clock Tower (Japan) (Translated), unsupported
CT_EN = "e" * 32      # Clock Tower (Japan) (En) (v1.01) (Aeon Genesis), supported
CT_BASE = "f" * 32    # Clock Tower (Japan), supported clean base

SCAN = [
    {"platform": "snes", "path": "/roms/snes/Alien 3 (USA) (Rev 1).zip", "name": "Alien 3 (USA) (Rev 1).zip",
     "hash": OLD, "game_id": 273, "title": "Alien 3", "supported": False,
     "releases": [{"name": "Alien 3 (USA)", "hash": USA, "english": "region", "patch_url": ""},
                  {"name": "Alien 3 (Europe)", "hash": EUR, "english": "region", "patch_url": ""}]},
    {"platform": "snes", "path": "/roms/snes/Super Fixture (USA).sfc", "name": "Super Fixture (USA).sfc",
     "hash": "1" * 32, "game_id": 9, "title": "Super Fixture", "supported": True, "releases": []},
    {"platform": "snes", "path": "/roms/snes/Lonely (USA).sfc", "name": "Lonely (USA).sfc",
     "hash": "2" * 32, "game_id": 10, "title": "Lonely", "supported": False, "releases": []},
]


def handoff(*items):
    return {"schema_version": 1, "catalog": {"dat_version": "x"}, "items": list(items)}


def item(game_id=2374, path="/roms/snes/Clock Tower (Japan) (Translated).zip", digest=CT_OLD, candidates=None):
    return {"platform": "snes", "game_id": game_id,
            "current_file": {"path": path, "archive_member": "Clock Tower (Japan) (Translated).sfc", "hash": digest},
            "candidates": candidates if candidates is not None else [
                {"name": "Clock Tower (Japan) (En) (v1.01) (Aeon Genesis)", "expected_hash": CT_EN.upper(),
                 "english": "explicit", "english_detail": "RetroAchievements lists this exact release with the En tag",
                 "patch_url": "https://example.org/ct.zip", "patch_base_hash": CT_BASE},
                {"name": "Clock Tower (Japan)", "expected_hash": CT_BASE, "english": "unknown",
                 "english_detail": "No English tag is recorded for the unpatched Japanese release"}]}


LIBRARY = {("snes", CT_OLD): ("/media/snes/Clock Tower (Japan) (Translated).zip",
                              "Clock Tower (Japan) (Translated).zip")}


def test_scan_cases_are_the_unsupported_files_with_a_supported_release():
    cases = cases_from_scan(SCAN)
    assert [c.key for c in cases] == [f"snes:{OLD}"], "supported files and files with no release are not cases"
    [alien] = cases
    assert alien.current_file == "/roms/snes/Alien 3 (USA) (Rev 1).zip" and alien.title == "Alien 3"
    assert alien.game_id == 273 and alien.sources == ("romarr",)
    assert [c.hash for c in alien.candidates] == [USA, EUR], "release order is kept"


def test_handoff_cases_match_the_library_by_hash_not_path():
    cases, skipped = cases_from_handoff(handoff(item()), LIBRARY)
    assert skipped == 0
    [ct] = cases
    assert ct.current_file == "/media/snes/Clock Tower (Japan) (Translated).zip", "the RAChecker path is not used"
    assert ct.current_name == "Clock Tower (Japan) (Translated).zip" and ct.sources == ("handoff",)
    assert ct.title == "Clock Tower (Japan) (Translated)", "a handoff names the game by its file"
    first, second = ct.candidates
    assert first == Candidate("Clock Tower (Japan) (En) (v1.01) (Aeon Genesis)", CT_EN, "explicit",
                              "https://example.org/ct.zip", CT_BASE), "hashes are lowercased"
    assert second.english == "" and second.patch_url == "" and second.patch_base_hash == ""


def test_a_handoff_file_ROMarr_does_not_have_keeps_its_name_and_no_path():
    cases, _ = cases_from_handoff(handoff(item()), {})
    assert cases[0].current_file == "" and cases[0].current_name == "Clock Tower (Japan) (Translated).zip"


@pytest.mark.parametrize("evidence,expected", [("explicit", "explicit"), ("inferred", "region"),
                                               ("unknown", ""), ("other", ""), (True, "")])
def test_handoff_english_evidence_maps_to_the_ranking(evidence, expected):
    # As the report writes it: `english` is the enum, `english_detail` is prose.
    candidate = {"name": "Game (USA)", "expected_hash": USA, "english": evidence,
                 "english_detail": "inferred from the release region"}
    cases, _ = cases_from_handoff(handoff(item(candidates=[candidate])), LIBRARY)
    assert cases[0].candidates[0].english == expected


@pytest.mark.parametrize("data", [None, [], {"items": []}, {"schema_version": 2, "items": []},
                                  {"schema_version": True, "items": []}, {"schema_version": 1, "items": {}}])
def test_only_a_version_1_handoff_is_read(data):
    with pytest.raises(ValueError):
        cases_from_handoff(data, LIBRARY)


def test_malformed_items_and_candidates_are_skipped():
    bad_candidates = [{"name": "", "expected_hash": USA}, {"name": "Game", "expected_hash": "nope"},
                      {"name": "Game (USA)", "expected_hash": USA, "patch_url": "http://insecure.example/p.zip",
                       "patch_base_hash": "zz"}]
    items = [
        "not an item",
        {**item(), "platform": ""},
        {**item(), "game_id": 0},
        {**item(), "game_id": True},
        {**item(), "current_file": {"path": "/x.zip", "archive_member": "", "hash": "short"}},
        {**item(), "current_file": {"path": "", "archive_member": "", "hash": CT_OLD}},
        item(candidates=[{"name": "", "expected_hash": USA}]),
        item(game_id=1, path="/roms/snes/Game (USA) (Rev 1).sfc", digest=OLD, candidates=bad_candidates),
    ]
    cases, skipped = cases_from_handoff(handoff(*items), LIBRARY)
    assert skipped == 7, "only the last item is usable"
    [game] = cases
    assert [c.name for c in game.candidates] == ["Game (USA)"], "bad candidates are dropped"
    assert game.candidates[0].patch_url == "" and game.candidates[0].patch_base_hash == "", "only https, only hex"


def test_handoff_reads_are_bounded():
    many = [item(game_id=i + 1, digest=f"{i:032x}") for i in range(MAX_ITEMS + 3)]
    cases, _ = cases_from_handoff(handoff(*many), {})
    assert len(cases) == MAX_ITEMS
    wide = [{"name": f"Game {i}", "expected_hash": f"{i:032x}"} for i in range(MAX_CANDIDATES + 5)]
    cases, _ = cases_from_handoff(handoff(item(candidates=wide)), {})
    assert len(cases[0].candidates) == MAX_CANDIDATES


def test_merge_joins_one_file_from_both_sources():
    scan = cases_from_scan([{**SCAN[0], "hash": CT_OLD, "path": "/media/snes/Clock Tower (Japan) (Translated).zip",
                             "name": "Clock Tower (Japan) (Translated).zip", "game_id": 2374, "title": "Clock Tower",
                             "releases": [{"name": "Clock Tower (Japan)", "hash": CT_BASE, "english": "",
                                           "patch_url": ""},
                                          {"name": "Clock Tower (Japan) (En) (v1.01) (Aeon Genesis)", "hash": CT_EN,
                                           "english": "region", "patch_url": ""}]}])
    from_handoff, _ = cases_from_handoff(handoff(item()), {})
    [merged] = merge_cases(scan, from_handoff)
    assert merged.sources == ("handoff", "romarr")
    assert merged.title == "Clock Tower" and merged.current_file.startswith("/media/"), "first non-empty wins"
    assert [c.hash for c in merged.candidates] == [CT_BASE, CT_EN], "first-seen order, no duplicates"
    english = next(c for c in merged.candidates if c.hash == CT_EN)
    assert english.english == "explicit", "the stronger English evidence is kept"
    assert english.patch_url == "https://example.org/ct.zip" and english.patch_base_hash == CT_BASE, "gaps filled"
    [only] = merge_cases(from_handoff, scan)
    assert only.current_file.startswith("/media/"), "a path from any source fills an empty one"


def test_merge_keeps_distinct_files_in_first_seen_order():
    scan = cases_from_scan(SCAN)
    from_handoff, _ = cases_from_handoff(handoff(item()), LIBRARY)
    assert [c.key for c in merge_cases(scan, from_handoff)] == [f"snes:{OLD}", f"snes:{CT_OLD}"]
    assert [c.key for c in merge_cases(from_handoff, scan, scan)] == [f"snes:{CT_OLD}", f"snes:{OLD}"]


def _case(current_file="/roms/snes/Alien 3 (USA) (Rev 1).zip"):
    return Case("snes", 273, "Alien 3", OLD, current_file, "Alien 3 (USA) (Rev 1).zip",
                (Candidate("Alien 3 (USA)", USA), Candidate("Alien 3 (Europe)", EUR)), ("romarr",))


def test_case_state_follows_the_library_and_wanted():
    path = "/roms/snes/Alien 3 (USA) (Rev 1).zip"
    assert case_state(_case(), library_hashes={OLD}, requested=set()) == "open"
    assert case_state(_case(), library_hashes={OLD}, requested={path}) == "requested"
    assert case_state(_case(), library_hashes={OLD, EUR}, requested={path}) == "both-present", \
        "a supported copy arrived but the old file is still there"
    assert case_state(_case(""), library_hashes={USA}, requested=set()) == "confirmed"
    assert case_state(_case(""), library_hashes=set(), requested=set()) == "missing"


def test_a_case_is_confirmed_by_any_supported_release_of_its_game():
    """A handoff lists the releases RAChecker knew; a patched translation it did not is a repair too."""
    assert case_state(_case(""), library_hashes={"f" * 32}, requested=set(),
                      supported_games={273}) == "confirmed"
    assert case_state(_case(""), library_hashes={"f" * 32}, requested=set(),
                      supported_games={274}) == "missing", "another game's file repairs nothing"
    assert case_state(_case(), library_hashes={OLD, "f" * 32}, requested=set(),
                      supported_games={273}) == "open", "while the old file is there, the case stays open"
    from dataclasses import replace
    disc_set = replace(_case(""), discs=(("Disc 1.cue", "1" * 32), ("Disc 2.cue", "2" * 32)))
    assert case_state(disc_set, library_hashes={"f" * 32}, requested=set(),
                      supported_games={273}) == "missing", "a set is repaired only by a whole supported set"


def test_to_dict_is_plain_json():
    import json

    out = _case().to_dict()
    assert json.loads(json.dumps(out)) == out
    assert out["key"] == f"snes:{OLD}" and out["sources"] == ["romarr"]
    assert out["candidates"][0] == {"name": "Alien 3 (USA)", "hash": USA, "english": "", "patch_url": "",
                                    "patch_base_hash": ""}
    assert {k for k in out} == {"key", "platform", "game_id", "title", "current_hash", "current_file",
                                "current_name", "candidates", "sources"}


def test_patch_bases_are_the_named_base_or_every_unpatched_release():
    named_base = Candidate("CT (En)", CT_EN, "explicit", "https://example.org/ct.zip", CT_BASE)
    base = Candidate("Clock Tower (Japan)", CT_BASE)
    other = Candidate("Clock Tower (Japan) (Rev 1)", "9" * 32)
    unnamed = Candidate("CT (En) v2", "8" * 32, "explicit", "https://example.org/ct2.zip")
    case = Case("snes", 2374, "Clock Tower", CT_OLD, "/x.zip", "x.zip", (named_base, base, other, unnamed), ("romarr",))
    assert patch_bases(case, named_base) == (base,), "the handoff's named base only"
    assert patch_bases(case, unnamed) == (base, other), "otherwise every unpatched release, in order"
    assert patch_bases(case, base) == (), "an unpatched release needs no base"
    assert bases_for(case, named_base.hash) == (base,)
    assert bases_for(case, unnamed.hash) == (base, other)
    assert bases_for(case, base.hash) == ()
    assert bases_for(case, "0" * 32) == ()
    lone = Case("snes", 2374, "Clock Tower", CT_OLD, "/x.zip", "x.zip", (named_base,), ("handoff",))
    assert patch_bases(lone, named_base) == (Candidate("", CT_BASE),), "a named base not listed is kept by hash"



def test_bases_for_distinguishes_two_named_patch_candidates():
    """Each patched candidate must keep its own named clean base."""
    base = Candidate("Original", CT_BASE)
    other = Candidate("Other revision", "9" * 32)
    patched = Candidate("First patch", CT_EN, "explicit", "https://example.org/1.zip", base.hash)
    patched_other = Candidate("Second patch", "8" * 32, "explicit", "https://example.org/2.zip", other.hash)
    case = Case("snes", 2374, "Clock Tower", CT_OLD, "/x.zip", "x.zip",
                (base, other, patched, patched_other), ("romarr",))
    assert bases_for(case, patched.hash) == (base,)
    assert bases_for(case, patched_other.hash) == (other,)
