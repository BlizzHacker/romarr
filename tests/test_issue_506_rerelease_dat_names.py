"""Exact No-Intro re-release names are not refused as another platform (#506)."""

from romarr.platforms import by_slug
from romarr.selection import Release, judge

JAJAMARU = ("Ninja JaJaMaru - Operation Milky Way (USA, Europe) "
            "(Ninja JaJaMaru Retro Collection) (Switch)")
UFOURIA = "Ufouria - The Saga (USA, Europe) (Wii U Virtual Console)"


def rel(title):
    """A small cartridge-sized release in the console category."""
    return Release(title=title, size=256 * 1024, seeders=5, categories=(1030,),
                   download_url="https://example.invalid/x.zip", protocol="direct")


def test_dat_entry_is_accepted_despite_a_provenance_platform():
    names = {JAJAMARU.casefold(), UFOURIA.casefold()}
    entry = lambda title: title.casefold() in names  # noqa: E731
    nes = by_slug("nes")
    for title, wanted in ((JAJAMARU, "Ninja JaJaMaru - Operation Milky Way"),
                          (JAJAMARU + ".nes", "Ninja JaJaMaru - Operation Milky Way"),
                          (UFOURIA, "Ufouria - The Saga")):
        verdict = judge(rel(title), wanted, nes, dat_entry=entry)
        assert verdict.points > 0, (title, verdict.verdict)


def test_marker_the_wanted_title_carries_is_not_a_refusal():
    verdict = judge(rel(JAJAMARU), JAJAMARU, by_slug("nes"))
    assert verdict.points > 0, verdict.verdict


def test_a_real_switch_release_is_still_refused():
    nes = by_slug("nes")
    entry = lambda title: False  # noqa: E731
    verdict = judge(rel("Ninja JaJaMaru - Operation Milky Way (Switch) NSP"),
                    "Ninja JaJaMaru - Operation Milky Way", nes, dat_entry=entry)
    assert verdict.verdict.startswith("names another platform")
    assert judge(rel(UFOURIA), "Ufouria - The Saga", nes).verdict.startswith(
        "names another platform")


def test_a_failing_lookup_never_decides_the_grab():
    def broken(title):
        """Raise like a DAT index that went away mid-search."""
        raise RuntimeError("gone")
    verdict = judge(rel(UFOURIA), "Ufouria - The Saga", by_slug("nes"), dat_entry=broken)
    assert verdict.verdict.startswith("names another platform")
