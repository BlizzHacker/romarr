"""A search for one game must not select another game of its series, nor a non-game file.

The wrong picks below were read from a real server's queue and history. The
titles are frozen here; no test reaches an indexer.
"""

from __future__ import annotations

import time

import pytest

from romarr.platforms import by_slug
from romarr.selection import Release, best_release, judge, title_matches

GB = 1 << 30
XBOX360 = by_slug("xbox360")
WIN = by_slug("win")


def _release(title: str, *, size: int = 7 * GB, seeders: int = 20,
             categories: tuple[int, ...] = (1000,), protocol: str = "torrent") -> Release:
    """One indexer or ROM Hub result."""
    return Release(title=title, size=size, seeders=seeders, categories=categories,
                   download_url="magnet:?xt=urn:btih:" + "ab" * 20, protocol=protocol,
                   indexer="hub:vimm-net" if protocol == "hub" else "BitSearch")


# --- the wrong picks that were made -----------------------------------------

@pytest.mark.parametrize(("wanted", "release"), [
    ("BioShock", _release("BioShock.Infinite.XBOX360-COMPLEX")),
    ("BioShock", _release("BioShock Infinite (XBOX360) JTAG-RGH")),
    ("BioShock", _release("BioShock Infinite: The Complete Edition - Bonus Content Disc",
                          seeders=0, protocol="hub")),
    ("Gears of War", _release("GEARS OF WAR JUDGMENT + DLCs (XBOX360) JTAG-RGH")),
    ("Prototype", _release("Prototype release.7z", size=11_051_991, categories=(8000,))),
    ("Prototype", _release("Prototype release.7z", size=11_051_991)),
])
def test_the_reported_wrong_picks_are_refused(wanted: str, release: Release):
    """Each release a real search chose for the wrong game is now refused."""
    verdict = judge(release, wanted, XBOX360)
    assert not verdict.accepted, verdict.why()
    assert best_release([release], wanted, XBOX360) is None


def test_the_right_game_is_picked_from_a_pool_of_its_series():
    """Frozen BioShock pool: exact ranking, with every other game refused."""
    exact = _release("BioShock.XBOX360-COMPLEX", seeders=9)
    rgh = _release("BioShock (XBOX360) JTAG-RGH", seeders=4)
    remaster = _release("BioShock Remastered XBOX360", seeders=20)
    wrong = [
        _release("BioShock.Infinite.XBOX360-COMPLEX", seeders=200),
        _release("BioShock Infinite (XBOX360) JTAG-RGH", seeders=200),
        _release("BioShock.2.XBOX360-COMPLEX", seeders=200),
        _release("BioShock Infinite: The Complete Edition - Bonus Content Disc", protocol="hub"),
    ]
    pool = [*wrong, remaster, rgh, exact]
    ranked = sorted(pool, key=lambda r: -judge(r, "BioShock", XBOX360).points)
    assert ranked[:3] == [exact, rgh, remaster]
    assert judge(remaster, "BioShock", XBOX360).accepted
    assert not any(judge(r, "BioShock", XBOX360).accepted for r in wrong)
    assert best_release(pool, "BioShock", XBOX360) is exact
    assert best_release(pool, "BioShock Infinite", XBOX360) in wrong[:2]


def test_the_refusal_names_the_extra_words():
    """Interactive Search has to say why, so a person can override it."""
    verdict = judge(_release("BioShock.Infinite.XBOX360-COMPLEX"), "BioShock", XBOX360)
    assert "title does not match 'BioShock'" in verdict.verdict
    assert "'infinite'" in verdict.verdict
    assert "Additional titles" in verdict.verdict


# --- a bare archive is not evidence of a platform ---------------------------

@pytest.mark.parametrize("slug", ["xbox360", "xbox", "ps3", "wiiu", "amiga"])
@pytest.mark.parametrize("categories", [(8000,), (1000,)])
def test_a_bare_archive_does_not_prove_the_platform(slug: str, categories: tuple[int, ...]):
    """`.zip` and `.7z` wrap anything, so they never earn the ROM-extension bonus."""
    platform = by_slug(slug)
    for ext in (".zip", ".7z"):
        verdict = judge(_release(f"Prototype{ext}", size=11_051_991, categories=categories),
                        "Prototype", platform)
        assert not any("ROM extension" in line for line in verdict.why())
        if platform.is_disc or categories == (8000,):
            assert not verdict.accepted, verdict.why()


def test_an_archive_that_names_the_platform_is_still_accepted():
    for title in ("Prototype (XBOX360).7z", "Prototype [Xbox 360].zip"):
        assert judge(_release(title), "Prototype", XBOX360).accepted, title
    assert judge(_release("Prototype.7z", categories=(1050,)), "Prototype", XBOX360).accepted


def test_an_arcade_set_keeps_its_archive_evidence():
    """On an arcade board the archive is the ROM."""
    verdict = judge(_release("pacman.zip", size=20_000), "pacman", by_slug("arcade"))
    assert any("ROM extension" in line for line in verdict.why())


# --- "Prototype" is a name before it is a junk tag --------------------------

def test_a_junk_word_in_the_wanted_title_is_not_junk():
    """The real Prototype scored below zero, which left the CAD archive to win."""
    real = _release("Prototype.XBOX360-CCCLX", seeders=3)
    cad = _release("Prototype release.7z", size=11_051_991, seeders=50, categories=(8000,))
    assert best_release([cad, real], "Prototype", XBOX360) is real


@pytest.mark.parametrize(("title", "wanted"), [
    ("Prototype (Proto) (XBOX360)", "Prototype"),
    ("Fable II (Prototype) (XBOX360)", "Fable II"),
    ("Fable II (Beta) (XBOX360)", "Fable II"),
])
def test_a_junk_tag_beyond_the_title_still_counts(title: str, wanted: str):
    assert any("hack, beta or repack" in line for line in
               judge(_release(title), wanted, XBOX360).why())


# --- names that are the same game -------------------------------------------

@pytest.mark.parametrize(("title", "wanted"), [
    ("BioShock.XBOX360-COMPLEX", "BioShock"),
    ("BioShock.PAL.MULTi5.XBOX360-SWAG", "BioShock"),
    ("BioShock.NTSC.XBOX360-PROTOCOL", "BioShock"),
    ("BioShock (XBOX360) JTAG-RGH", "BioShock"),
    ("BioShock [Region Free] [ENG] XBOX 360", "BioShock"),
    ("BioShock Region Free Xbox 360", "BioShock"),
    ("BioShock.RF.XBOX360-Allstars", "BioShock"),
    ("BioShock.iNTERNAL.PAL.XBOX360-COMPLEX", "BioShock"),
    ("BioShock.READNFO.XBOX360-COMPLEX", "BioShock"),
    ("BioShock.GERMAN.XBOX360-CHARGED", "BioShock"),
    ("BioShock Infinite: The Complete Edition (XBOX360)", "BioShock Infinite"),
    ("BioShock.Infinite.The.Complete.Edition.XBOX360-COMPLEX", "BioShock Infinite"),
    ("Fallout.3.Game.of.the.Year.Edition.XBOX360-SWAG", "Fallout 3"),
    ("Fallout 3 GOTY Edition (XBOX360)", "Fallout 3"),
    ("Fallout 3 - Game of the Year Edition (USA) (XBOX360)", "Fallout 3"),
    ("Gears of War Platinum Hits (XBOX360)", "Gears of War"),
    ("Gears of War 2 Limited Collector's Edition XBOX360", "Gears of War 2"),
    ("GEARS OF WAR + DLCs (XBOX360) JTAG-RGH", "Gears of War"),
    ("GEARS OF WAR 3 + ALL DLC + Title Update 6 (XBOX360) JTAG-RGH", "Gears of War 3"),
    ("Mass.Effect.2.DVD1.XBOX360-CCCLX", "Mass Effect 2"),
    ("Mass Effect 2 Disc 1 XBOX360", "Mass Effect 2"),
    ("Mass Effect 2 (USA) (Disc 2) (XBOX360).iso", "Mass Effect 2"),
    ("Halo.3-ALLSTARS [XBOX360]", "Halo 3"),
    ("Forza Horizon 2 - Xbox 360 (2014)", "Forza Horizon 2"),
    ("Dance.Central.KINECT.XBOX360-COMPLEX", "Dance Central"),
    ("Halo 3 Full Game for Xbox 360", "Halo 3"),
])
def test_legitimate_variants_are_accepted(title: str, wanted: str):
    """Editions, regions, languages, groups, discs and DLC suffixes name the same game."""
    verdict = judge(_release(title), wanted, XBOX360)
    # A translated or region-tagged dump may still rank low; it must not be
    # refused for its name.
    assert "title does not match" not in verdict.verdict, verdict.why()
    if "GERMAN" not in title and "MULTi" not in title:
        assert verdict.accepted, verdict.why()


# --- names that are another game --------------------------------------------

@pytest.mark.parametrize(("title", "wanted"), [
    ("Halo.3.ODST.XBOX360-COMPLEX", "Halo 3"),
    ("Halo.Reach.XBOX360-COMPLEX", "Halo"),
    ("Halo Wars (XBOX360)", "Halo"),
    # Fable Anniversary is a remake and this is a game of its own.
    ("Tomb Raider Anniversary (XBOX360)", "Tomb Raider"),
    ("Red.Dead.Redemption.Undead.Nightmare.XBOX360-COMPLEX", "Red Dead Redemption"),
    ("Forza.Horizon.XBOX360-COMPLEX", "Forza"),
    ("Dead.Rising.2.Off.the.Record.XBOX360-COMPLEX", "Dead Rising 2"),
    ("Batman Arkham City (XBOX360)", "Batman"),
    ("Assassins.Creed.Brotherhood.XBOX360-COMPLEX", "Assassin Creed"),
    ("Assassins.Creed.Rogue.PAL.XBOX360-COMPLEX", "Assassins Creed"),
    ("BioShock.The.Collection.XBOX360", "BioShock"),
    ("BioShock Infinite: The Complete Edition - Bonus Content Disc", "BioShock Infinite"),
    ("Mortal.Kombat.Ultimate.Tournament.XBOX360", "Mortal Kombat"),
    ("Super Mario World", "Super Mario"),
    ("Medal of Honor It Takes Two XBOX360", "Medal of Honor"),
])
def test_other_games_of_a_series_are_refused(title: str, wanted: str):
    assert not title_matches(title, wanted)
    assert not judge(_release(title), wanted, XBOX360).accepted


@pytest.mark.parametrize(("title", "wanted"), [
    ("Hollow.Knight.Silksong-TENOKE", "Hollow Knight"),
    ("Phantasy.Star.Universe.Ambition.Of.Illuminus-HATRED", "Phantasy Star Universe"),
])
def test_pc_scene_names_follow_the_same_rule(title: str, wanted: str):
    assert not judge(_release(title, categories=(4050,)), wanted, WIN).accepted


@pytest.mark.parametrize("title", [
    "Hollow.Knight-TENOKE", "Hollow.Knight.v1.5.78.11833-GOG", "Hollow Knight FitGirl Repack",
    "Hollow Knight Build 11833", "Hollow Knight-Unleashed.rar", "Hollow.Knight-Unleashed",
])
def test_pc_scene_names_of_the_game_itself_match(title: str):
    if title == "Hollow Knight-Unleashed.rar":
        # Spaces and a lower-case suffix: not a scene name, so not a group.
        assert not title_matches(title, "Hollow Knight")
    else:
        assert title_matches(title, "Hollow Knight")


def test_browsing_every_platform_ranks_longer_names_lower():
    """A person's search without a platform may be for a whole series."""
    longer = _release("Super Mario Odyssey (XBOX360)")
    exact = _release("Super Mario (XBOX360)")
    browsed = judge(longer, "super mario", XBOX360, browsing=True)
    assert browsed.accepted
    assert browsed.points < judge(exact, "super mario", XBOX360, browsing=True).points
    assert not judge(longer, "super mario", XBOX360).accepted
    other = _release("Paper Mario (XBOX360)")
    assert not judge(other, "super mario", XBOX360, browsing=True).accepted


def test_a_very_long_title_is_read_quickly():
    """Only the first words after the name are read, so the cost stays linear."""
    started = time.monotonic()
    for filler in ("the ", "game of the year ", "-AB"):
        judge(_release("Halo " + filler * 4000), "Halo", XBOX360)
    assert time.monotonic() - started < 10


def test_an_additional_title_admits_a_subtitle():
    """The way back for a subtitle that does name the same game."""
    release = _release("Fable.The.Lost.Chapters.XBOX360-GRP")
    assert not judge(release, "Fable", XBOX360).accepted
    assert judge(release, "Fable", XBOX360, aliases=["Fable The Lost Chapters"]).accepted


# --- what cannot be told apart ranks below the exact title ------------------

@pytest.mark.parametrize("word", ["Remastered", "HD", "Ultimate", "Deluxe", "Gold"])
def test_an_ambiguous_variant_ranks_below_the_exact_title(word: str):
    """It is usable when nothing else is, but seeders never lift it over the exact name."""
    exact = _release("Fable (XBOX360)", seeders=1)
    variant = _release(f"Fable {word} (XBOX360)", seeders=500)
    assert judge(variant, "Fable", XBOX360).accepted
    assert best_release([variant, exact], "Fable", XBOX360) is exact
    assert best_release([variant], "Fable", XBOX360) is variant


def test_named_dlc_is_accepted_only_for_a_dlc_request():
    """A DLC is named after itself, so its extra words cannot refuse it."""
    named = _release("Fallout.3.Broken.Steel.DLC.XBOX360-GRP", size=GB)
    plain = _release("Fallout 3 DLC (XBOX360)", size=GB, seeders=1)
    assert not judge(named, "Fallout 3", XBOX360).accepted
    assert judge(named, "Fallout 3", XBOX360, parts=["dlc"]).accepted
    assert best_release([named, plain], "Fallout 3", XBOX360, parts=["dlc"]) is plain


@pytest.mark.parametrize("title, wanted, slug", [
    ("Bloodborne CUSA00900.pkg", "Bloodborne", "ps4"),
    ("Bloodborne CUSA-00900.pkg", "Bloodborne", "ps4"),
    ("Returnal PPSA01284.pkg", "Returnal", "ps5"),
    ("Demons Souls BLUS30443.iso", "Demons Souls", "ps3"),
    ("Gravity Rush PCSA00011.vpk", "Gravity Rush", "psvita"),
    ("Patapon UCUS98711.iso", "Patapon", "psp"),
    ("Okami SLUS_211.15.iso", "Okami", "ps2"),
    ("The.Last.of.Us.Remastered.pkg", "The Last of Us Remastered", "ps4"),
])
def test_a_serial_or_an_extension_is_not_part_of_the_name(title: str, wanted: str, slug: str):
    """A package's serial and its file type follow the name; they do not extend it."""
    found = judge(_release(title, size=GB), wanted, by_slug(slug))
    assert found.accepted, found.verdict


@pytest.mark.parametrize("title", [
    "Bloodborne The Old Hunters CUSA00900.pkg",
    "Bloodborne CUSA Stories.pkg",
    "Bloodborne CUSA-00900Kart.pkg",
    "Bloodborne CUSA00900Kart.pkg",
    "Bloodborne.Kart.pkg",
])
def test_a_serial_or_an_extension_does_not_excuse_other_words(title: str):
    """Words before a serial, or one that only looks like it, still name another game."""
    assert not judge(_release(title), "Bloodborne", by_slug("ps4")).accepted
