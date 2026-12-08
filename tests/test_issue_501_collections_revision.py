"""Owned revisions satisfy missing 1G1R collection titles."""

import pytest

from romarr.collections import Policy, build_plan
from romarr.dat import parse_dat

PARENT = "Donkey Kong Country (Europe) (En,Fr,De) (Rev 1)"
WINNER = "Donkey Kong Country (USA)"
REV1 = "Donkey Kong Country (USA) (Rev 1)"
REV2 = "Donkey Kong Country (USA) (Rev 2)"
BETA = "Donkey Kong Country (USA) (Beta)"
TRANSLATION = "Donkey Kong Country (USA) (En) (T-En)"


@pytest.fixture
def dat():
    """Create a parent and its USA revisions."""
    clones = (WINNER, REV1, REV2, BETA, TRANSLATION)
    games = [f'<game name="{PARENT}"/>'] + [
        f'<game name="{name}" cloneof="{PARENT}"/>' for name in clones
    ]
    return parse_dat('<datafile><header><name>Test</name></header>'
                     + ''.join(games) + '</datafile>')


def test_owned_revision_satisfies_winner(dat):
    plan = build_plan(dat, {REV2: "verified"}, Policy(regions=("usa", "world")))
    assert len(plan.titles) == 1
    row = plan.titles[0]
    assert (row.name, row.status) == (REV2, "verified")
    assert plan.counts()["have"] == 1
    assert plan.missing() == []
    assert REV2 not in dict(row.discarded)
    assert dict(row.discarded)[WINNER] == f"owned dump of this game is {REV2}"
    assert f"; owned: {REV2}" in row.chosen_because


def test_missing_winner_remains_selected(dat):
    row = build_plan(dat, {}, Policy(regions=("usa", "world"))).titles[0]
    assert (row.name, row.status) == (WINNER, "missing")


def test_present_winner_is_unchanged(dat):
    policy = Policy(regions=("usa", "world"))
    baseline = build_plan(dat, {}, policy).titles[0]
    row = build_plan(dat, {WINNER: "verified", REV2: "verified"}, policy).titles[0]
    assert (row.name, row.status) == (WINNER, "verified")
    assert row.discarded == baseline.discarded
    assert row.chosen_because == baseline.chosen_because


def test_one_game_one_rom_off_keeps_individual_statuses(dat):
    plan = build_plan(dat, {REV2: "verified"}, Policy(one_game_one_rom=False))
    statuses = {row.name: row.status for row in plan.titles}
    assert statuses[WINNER] == "missing"
    assert statuses[REV1] == "missing"
    assert statuses[REV2] == "verified"


@pytest.mark.parametrize("present, expected", [
    ({REV1: "bad", REV2: "unknown"}, (REV2, "unknown")),
    ({REV1: "unknown", REV2: "unknown"}, (REV1, "unknown")),
    ({REV1: "bad", REV2: "verified"}, (REV2, "verified")),
])
def test_owned_sibling_verdict_priority_and_tie_break(dat, present, expected):
    row = build_plan(dat, present, Policy(regions=("usa", "world"))).titles[0]
    assert (row.name, row.status) == expected


def test_language_preference_path_uses_owned_sibling(dat):
    policy = Policy(regions=("usa", "world"), preferred_languages=("en",))
    row = build_plan(dat, {REV2: "verified"}, policy).titles[0]
    assert (row.name, row.status) == (REV2, "verified")


def test_translation_row_is_not_satisfied_by_sibling(dat):
    policy = Policy(regions=("usa", "world"), translation_policy="prefer")
    row = build_plan(dat, {REV2: "verified"}, policy).titles[0]
    assert row.is_translation
    assert (row.name, row.status) == (TRANSLATION, "missing")


def test_excluded_beta_sibling_does_not_satisfy_winner(dat):
    row = build_plan(dat, {BETA: "verified"}, Policy(regions=("usa", "world"))).titles[0]
    assert (row.name, row.status) == (WINNER, "missing")


def test_worse_region_sibling_does_not_satisfy_winner(dat):
    row = build_plan(dat, {PARENT: "verified"}, Policy(regions=("usa", "europe"))).titles[0]
    assert (row.name, row.status) == (WINNER, "missing")


def _lang_dat(names_and_clone):
    """A DAT from (name, cloneof) pairs."""
    games = "".join(f'<game name="{n}"' + (f' cloneof="{c}"' if c else "") + "/>"
                    for n, c in names_and_clone)
    return parse_dat(f"<datafile><header><name>Test</name></header>{games}</datafile>")


def test_owned_french_only_clone_does_not_satisfy_an_english_row():
    parent = "Game (Japan) (En)"
    english = "Game (USA) (En)"
    french = "Game (USA) (Fr)"
    dat = _lang_dat([(parent, ""), (english, parent), (french, parent)])
    policy = Policy(regions=("usa",), preferred_languages=("en",))
    row = next(r for r in build_plan(dat, {french: "verified"}, policy).titles
               if not r.is_translation)
    assert (row.name, row.status) == (english, "missing")


def test_owned_translation_does_not_satisfy_the_original_row():
    original = "Game (Japan) (En)"
    trans = "Game (USA) (En) (T-En)"
    dat = _lang_dat([(original, ""), (trans, original)])
    policy = Policy(regions=("usa", "japan"), preferred_languages=("en",),
                    translation_policy="keep_both")
    plan = build_plan(dat, {trans: "verified"}, policy)
    originals = [r for r in plan.titles if not r.is_translation]
    assert originals and all(r.name != trans for r in originals)
    assert any(r.status == "missing" for r in originals)


def test_owned_sibling_recomputes_outside_preference(dat):
    """A Europe parent wins on French; the owned USA revision is inside regions."""
    policy = Policy(regions=("usa", "world"), preferred_languages=("fr", "en"))
    row = build_plan(dat, {REV2: "verified"}, policy).titles[0]
    assert (row.name, row.status) == (REV2, "verified")
    assert row.outside_preference is False
