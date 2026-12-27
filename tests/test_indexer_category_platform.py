"""A release that names no console is judged by the console its indexer names.

`Bionicle Heroes (us)` was filed under Console/NDS and grabbed for a Game Boy
Advance request, because a category only ever counted for a platform and never
against another. The titles and categories here are real indexer results.

The category cannot be a rule of its own: one of the same indexers files GBA
and Switch releases under Console/NDS as well, and those titles say so. Others
file GameCube releases under Wii or WiiWare, so those two are not used.
"""

from __future__ import annotations

import pytest

from romarr.game_packages import filed_under
from romarr.platforms import by_slug
from romarr.selection import Release, best_release, judge

REASON = "the indexer files it under another platform"


def rel(title, categories, size_mb, protocol="usenet", seeders=0):
    return Release(title=title, size=size_mb * 1_000_000, seeders=seeders, categories=categories,
                   download_url=f"http://indexer/{title}", protocol=protocol, indexer="Indexer")


@pytest.mark.parametrize("wanted, title, categories, size_mb", [
    ("Bionicle Heroes", "Bionicle Heroes (us)", (1000, 1010), 34),
    ("Bionicle Heroes", "Bionicle.Heroes.multi6.(EU)", (1000, 1010), 40),
    ("Bionicle Heroes", "Bionicle.Heroes.(JP)", (1010,), 40),
    ("Harry Potter and the Goblet of Fire",
     "0164 - Harry Potter and the Goblet of Fire (Europe) (En,Fr,De,Es,It)", (1010,), 83),
    ("Harry Potter and the Goblet of Fire",
     "Harry.Potter.and.the.Goblet.of.Fire.multi5.(US)", (1000, 1010), 79),
    ("Happy Feet", "Happy.Feet.(US)", (1000, 1010), 40),
    ("SpongeBob's Atlantis SquarePantis",
     "SpongeBob's.Atlantis.SquarePantis.multi2.(EU)", (1010,), 40),
])
def test_a_ds_release_that_names_no_console_is_not_a_gba_game(wanted, title, categories, size_mb):
    for_gba = judge(rel(title, categories, size_mb), wanted, by_slug("gba"))
    assert not for_gba.accepted
    assert f"{REASON} (nds)" in for_gba.verdict
    assert REASON not in judge(rel(title, categories, size_mb), wanted, by_slug("nds")).verdict


@pytest.mark.parametrize("wanted, title, categories, slug", [
    ("Trogdor", "Trogdor.v3.1.GBA-MiRAGE", (1010,), "gba"),
    ("Happy Feet Two", "Happy Feet Two USA 3DS-VENOM", (1000, 1010), "3ds"),
    ("Bionicle Heroes", "Bionicle Heroes (USA).gba", (1000, 1010), "gba"),
])
def test_a_title_that_names_the_console_outweighs_the_category(wanted, title, categories, slug):
    assert REASON not in judge(rel(title, categories, 8), wanted, by_slug(slug)).verdict


def test_a_title_id_outweighs_the_category():
    title = "The Last of Us Remastered [CUSA00552] + Update 1.11 + 3 DLC"
    assert judge(rel(title, (1080,), 40_000), "The Last of Us Remastered", by_slug("ps4")).accepted
    assert not judge(rel("The Last of Us Remastered", (1080,), 40_000),
                     "The Last of Us Remastered", by_slug("ps4")).accepted


def test_an_exact_dat_entry_outweighs_the_category():
    """No-Intro names the console a dump was re-released on, not the one it is for."""
    title = "Ufouria - The Saga (USA, Europe) (Wii U Virtual Console)"
    nes, release = by_slug("nes"), rel(title, (1000, 1130), 1)
    known = judge(release, "Ufouria: The Saga", nes, dat_entry=lambda name: name == title)
    assert known.accepted, known.verdict
    assert not judge(release, "Ufouria: The Saga", nes, dat_entry=lambda _name: False).accepted


@pytest.mark.parametrize("categories", [
    (1000,), (1090,), (1000, 1090),       # Console and Other name no platform
    (1030,), (1060,), (1000, 1030),       # Wii and WiiWare hold GameCube releases too
    (1010, 1110),                         # one "Nintendo handheld" category mapped to two
    (1010, 100010),                       # an indexer's own number says nothing more
    (),
])
def test_only_one_named_platform_counts(categories):
    expected = "nds" if categories == (1010, 100010) else ""
    assert filed_under(categories) == expected
    verdict = judge(rel("Bionicle Heroes (us)", categories, 8), "Bionicle Heroes", by_slug("gba")).verdict
    assert (REASON in verdict) is bool(expected)


@pytest.mark.parametrize("category, slug", [
    (1010, "nds"), (1020, "psp"), (1040, "xbox"), (1050, "xbox360"),
    (1070, "xbox360"), (1080, "ps3"), (1110, "3ds"), (1120, "psvita"),
    (1130, "wiiu"), (1180, "ps4")])
def test_every_category_names_a_platform_romarr_knows(category, slug):
    assert filed_under((1000, category)) == slug
    assert by_slug(slug) is not None


def test_a_pc_request_keeps_its_own_category_rules():
    assert REASON not in judge(rel("Bionicle Heroes", (1050,), 900), "Bionicle Heroes",
                               by_slug("win")).verdict


def test_the_gba_dump_is_taken_from_a_page_of_ds_ones():
    """The whole page one search returned, with the GBA dump last."""
    page = [
        rel("Bionicle Heroes EUR NDS-LiTE", (1000, 1010), 37),
        rel("Bionicle Heroes USA NDS-LGC", (1000, 1010), 28),
        rel("Bionicle.Heroes.(JP)", (1000, 1010), 40),
        rel("Bionicle.Heroes.multi6.(EU)", (1000, 1010), 40),
        rel("Bionicle Heroes (jpn)", (1000, 1010), 35),
        rel("Bionicle Heroes (eu)", (1000, 1010), 35),
        rel("Bionicle Heroes (us)", (1000, 1010), 34),
        rel("Lego.Bionicle.Heroes.PAL.MULTI3.XBOX360-DRabbits", (1000, 1050), 7384),
    ]
    assert best_release(page, "Bionicle Heroes", by_slug("gba")) is None
    dump = rel("Bionicle.Heroes.USA.GBA-GROUP", (1000, 1090), 6)
    assert best_release([*page, dump], "Bionicle Heroes", by_slug("gba")) is dump
