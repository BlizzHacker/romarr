"""NEC PC-88 / PC-98 are platforms (#327), and a game named "... Collection" is
not refused as a compilation of itself (#328)."""

from romarr import platforms
from romarr.frontends import ESDE_FOLDERS, LAUNCHBOX_PLATFORMS
from romarr.libraries import RETROBAT_FOLDERS
from romarr.playability import NO_EJS_CORE
from romarr.retro_metadata import SCREENSCRAPER_SYSTEMS
from romarr.selection import Release, judge


# -- #327 --------------------------------------------------------------------

def test_pc88_and_pc98_resolve_from_every_usual_name():
    for slug, names in {
        "pc-8800-series": ("pc88", "PC-88", "NEC PC-8801", "pc-8800-series"),
        "pc-9800-series": ("pc98", "PC-98", "NEC PC-9801", "pc-9800-series"),
    }.items():
        for name in names:
            assert platforms.resolve(name).slug == slug, name


def test_pc98_disk_images_are_its_own():
    pc98 = platforms.resolve("pc98")
    assert {".hdi", ".fdi", ".d98", ".hdm"} <= set(pc98.extensions)
    assert pc98.media == platforms.COMPUTER


def test_pc88_and_pc98_reach_the_frontends_and_scrapers():
    assert SCREENSCRAPER_SYSTEMS["pc-8800-series"] == 221
    assert SCREENSCRAPER_SYSTEMS["pc-9800-series"] == 208
    assert ESDE_FOLDERS["pc-9800-series"] == RETROBAT_FOLDERS["pc-9800-series"] == "pc98"
    assert LAUNCHBOX_PLATFORMS["pc-8800-series"] == "NEC PC-8801"
    assert "pc-9800-series" in NO_EJS_CORE


# -- #328 --------------------------------------------------------------------

#: A Newznab category each platform accepts: PC games, and console ROMs.
CATEGORY = {"win": (4050,), "genesis-slash-megadrive": (1030,)}


def _judge(title, wanted, platform, size=8 * 1024**3):
    release = Release(title=title, size=size, seeders=20,
                      categories=CATEGORY[platform],
                      download_url="magnet:?xt=urn:btih:abc", protocol="torrent")
    return judge(release, wanted, platforms.resolve(platform))


def test_a_game_named_collection_is_not_a_compilation_of_itself():
    for title, wanted in (
        ("Halo.The.Master.Chief.Collection-GROUP", "Halo: The Master Chief Collection"),
        ("Mega.Man.Legacy.Collection-GROUP", "Mega Man Legacy Collection"),
        ("Castlevania.Anniversary.Collection-GROUP", "Castlevania Anniversary Collection"),
    ):
        judged = _judge(title, wanted, "win")
        assert judged.points > 0 and not judged.verdict, (title, judged)


def test_only_the_wanted_titles_own_marker_is_excused():
    """A Collection game is still refused from a No-Intro romset; the plain
    compilation case stays pinned in test_selection."""
    verdict = _judge("Mega Man Legacy Collection No-Intro Romset",
                     "Mega Man Legacy Collection", "win").verdict
    assert verdict.startswith("a compilation, not a single game")
