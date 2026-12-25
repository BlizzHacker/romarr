"""Xbox 360 releases that searches refused although they were the right game.

The titles and sizes come from a sweep of real searches and are frozen here;
no test reaches an indexer.
"""

from __future__ import annotations

import pytest

from romarr.platforms import by_slug
from romarr.profiles import ReleaseProfile
from romarr.selection import Release, best_release, judge, title_matches

MB = 1 << 20
XBOX360 = by_slug("xbox360")


def _release(title: str, size_mb: int = 7000, *, seeders: int = 5,
             categories: tuple[int, ...] = (1050,)) -> Release:
    """One indexer result."""
    return Release(title=title, size=size_mb * MB, seeders=seeders, categories=categories,
                   download_url="magnet:?xt=urn:btih:" + "ab" * 20, protocol="torrent",
                   indexer="LimeTorrents")


# --- a game named like a junk tag -------------------------------------------

@pytest.mark.parametrize("title", ["Prototype 2 Xbox 360", "Prototype.2.XBOX360-COMPLEX"])
def test_a_game_called_prototype_is_not_a_prototype_dump(title: str):
    """Every release of Prototype 2 used to lose 120 points for its own name."""
    verdict = judge(_release(title, 4567), "Prototype 2", XBOX360)
    assert verdict.accepted, verdict.why()


@pytest.mark.parametrize("title", ["Prototype.2.PROTO.XBOX360-GRP", "Prototype 2 (Beta) XBOX360"])
def test_a_real_prototype_dump_of_it_still_is(title: str):
    """The tag counts when the release says it besides the game's name."""
    assert not judge(_release(title), "Prototype 2", XBOX360).accepted


# --- games on more than one disc --------------------------------------------

@pytest.mark.parametrize(("wanted", "title", "size_mb"), [
    ("Assassin's Creed III", "Assassins Creed III XBOX360-COMPLEX", 16117),
    ("Assassin's Creed III", "Assassins Creed III READNFO USA RF iNTERNAL-XBOX360-RRoD", 18082),
    ("Medal of Honor: Warfighter", "Medal of Honor Warfighter XBOX360-iMARS", 17920),
    ("Battlefield 4", "Battlefield 4 XBOX 360", 17203),
    # Four XGD3 discs, the most a retail game shipped on.
    ("Wolfenstein: The New Order", "Wolfenstein.The.New.Order.XBOX360-COMPLEX", 4 * 8900),
])
def test_a_multi_disc_package_is_not_too_big(wanted: str, title: str, size_mb: int):
    """A release holds every disc of the game, so one disc is no ceiling for it."""
    verdict = judge(_release(title, size_mb), wanted, XBOX360)
    assert verdict.accepted, verdict.why()


def test_an_unnamed_disc_image_bigger_than_a_disc_is_refused():
    """A live search ranked this PC version first once the ceiling was raised."""
    unnamed = _release("Medal of Honor Warfighter [PL] [DVD] [.iso]", 15155,
                       seeders=20, categories=(1000,))
    named = _release("Medal of Honor Warfighter XBOX360-iMARS", 16732)
    verdict = judge(unnamed, "Medal of Honor: Warfighter", XBOX360)
    assert "too big" in verdict.verdict
    assert best_release([unnamed, named], "Medal of Honor: Warfighter", XBOX360) is named


def test_a_global_size_limit_still_applies():
    """An operator's own global limit is not widened by the disc-set ceiling."""
    profile = ReleaseProfile.from_settings({"max_size_mb": 10240}, XBOX360)
    verdict = judge(_release("Battlefield 4 XBOX 360", 17203), "Battlefield 4", XBOX360,
                    profile=profile)
    assert not verdict.accepted


def test_a_collection_of_games_is_still_too_big():
    """The ceiling still refuses what no single game can be."""
    verdict = judge(_release("Battlefield 4 XBOX 360", 60 * 1024), "Battlefield 4", XBOX360)
    assert not verdict.accepted
    assert "too big" in verdict.verdict


# --- names written without their apostrophe ----------------------------------

@pytest.mark.parametrize(("wanted", "title"), [
    ("Assassin's Creed III", "Assassins Creed III XBOX360-COMPLEX"),
    ("Assassin's Creed III", "Assassin's.Creed.III.XBOX360-COMPLEX"),
    ("Assassin's Creed III", "Assassin s Creed III XBOX360-COMPLEX"),
    ("Assassin's Creed III", "Assassin\u2019s Creed III XBOX360-COMPLEX"),
    ("Assassins Creed III", "Assassin's Creed III XBOX360-COMPLEX"),
    ("Assassin\u2019s Creed III", "Assassin s Creed III XBOX360-COMPLEX"),
    ("Tom Clancy's Rainbow Six: Vegas 2", "Tom Clancys Rainbow Six vegas 2 XBOX360 RF by gil_kil"),
    ("Don't Starve", "Dont.Starve.XBOX360-GRP"),
    ("Don't Starve", "Don t Starve XBOX360-GRP"),
])
def test_an_apostrophe_may_be_kept_dropped_or_a_space(wanted: str, title: str):
    """Scene names cannot carry an apostrophe, so each spelling is one name."""
    assert title_matches(title, wanted)


@pytest.mark.parametrize(("wanted", "title"), [
    ("Assassin's Creed III", "Assassins Creed II XBOX360-COMPLEX"),
    ("Assassin's Creed", "Assassins Creed III XBOX360-COMPLEX"),
    ("Assassin's Creed", "Assassins Creed Rogue XBOX360-COMPLEX"),
    ("Alien", "Aliens XBOX360-GRP"),
    ("Alien", "Alien's XBOX360-GRP"),
])
def test_the_apostrophe_rule_does_not_loosen_the_name(wanted: str, title: str):
    """Sequels, longer names and plurals stay other titles."""
    assert not title_matches(title, wanted)


@pytest.mark.parametrize("title", ["Tetris S.gb", "Tetris-S.gb", "Tetris_S.gb", "Tetris (S).gb"])
def test_a_region_letter_is_not_the_end_of_the_name(title: str):
    """An "S" of its own after the name is Spain, unless the name asked for has that "s"."""
    assert title_matches(title, "Tetris")


def test_separated_endings_keep_exact_ranking_without_variant_penalty():
    """Frozen candidate pools prove separated endings and region letters rank cleanly."""
    gb = by_slug("gb")
    usa = Release("Tetris (USA).gb", size=65_536, seeders=10, categories=(1000,),
                  download_url="magnet:?xt=urn:btih:" + "11" * 20, protocol="torrent", indexer="T")
    japan = Release("Tetris (Japan).gb", size=65_536, seeders=10, categories=(1000,),
                    download_url="magnet:?xt=urn:btih:" + "22" * 20, protocol="torrent", indexer="T")
    spain = Release("Tetris S.gb", size=65_536, seeders=10, categories=(1000,),
                    download_url="magnet:?xt=urn:btih:" + "33" * 20, protocol="torrent", indexer="T")
    variant = Release("Tetris Remastered.gb", size=65_536, seeders=50, categories=(1000,),
                      download_url="magnet:?xt=urn:btih:" + "44" * 20, protocol="torrent", indexer="T")
    sequel = Release("Tetris 2 (USA).gb", size=131_072, seeders=50, categories=(1000,),
                     download_url="magnet:?xt=urn:btih:" + "55" * 20, protocol="torrent", indexer="T")
    spain_verdict = judge(spain, "Tetris", gb)
    assert spain_verdict.accepted, spain_verdict.why()
    assert not any("may not be exactly" in line for line in spain_verdict.why())
    gb_pool = [sequel, variant, spain, japan, usa]
    gb_ranked = sorted(gb_pool, key=lambda r: -judge(r, "Tetris", gb).points)
    assert gb_ranked == [usa, japan, spain, variant, sequel]
    assert best_release([sequel, variant, spain], "Tetris", gb) is spain
    assert not judge(sequel, "Tetris", gb).accepted

    parted = _release("Assassin s Creed III XBOX360-COMPLEX", 16117, seeders=20)
    joined = _release("Assassins Creed III XBOX360-COMPLEX", 16117, seeders=3)
    remaster = _release("Assassin s Creed III Remastered XBOX360", 16117, seeders=50)
    wrong = _release("Assassins Creed III Liberation XBOX360-COMPLEX", 7000, seeders=200)
    parted_verdict = judge(parted, "Assassin's Creed III", XBOX360)
    assert parted_verdict.accepted, parted_verdict.why()
    assert not any("may not be exactly" in line for line in parted_verdict.why())
    x360_pool = [wrong, remaster, joined, parted]
    x360_ranked = sorted(x360_pool, key=lambda r: -judge(r, "Assassin's Creed III", XBOX360).points)
    assert x360_ranked == [parted, joined, remaster, wrong]
    assert judge(remaster, "Assassin's Creed III", XBOX360).accepted
    assert not judge(wrong, "Assassin's Creed III", XBOX360).accepted
    assert best_release(x360_pool, "Assassin's Creed III", XBOX360) is parted


# --- another spelling of the console ----------------------------------------

def test_xbx360_names_the_console():
    """An uploader's "XBX360" is Xbox 360."""
    release = _release("Eat Lead The Return of Matt Hazard (XBX360) ISO REGION FREE")
    verdict = judge(release, "Eat Lead: The Return of Matt Hazard", XBOX360)
    assert verdict.accepted, verdict.why()


# --- the whole choice -------------------------------------------------------

def test_the_real_release_wins_over_a_display_string_and_a_small_archive():
    """Catorrent's rows are three lines of display text, not a release name."""
    real = _release("Battlefield 4 XBOX 360", 17203, seeders=1)
    display = _release("Battlefield 4\n2013 \u2022 \u041f\u0438\u0440\u0430\u0442\u043a\u0430\nAction (Shooter)",
                       512, seeders=50)
    archive = _release("battlefield_4_102efis.zip", 110, seeders=50, categories=(8000,))
    assert best_release([display, archive, real], "Battlefield 4", XBOX360) is real
    assert best_release([display, archive], "Battlefield 4", XBOX360) is None
