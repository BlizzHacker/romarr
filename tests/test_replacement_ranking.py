"""Frozen ranking: the exact order a replacement tries real release names in.

Each case is a repair from live testing, with the names its search returned.
The picker is asked again after each pick is refused, so the test pins the
whole order, not only the first choice.
"""

import pytest

from tests.test_repairs_single_action import _release, md5, picker  # noqa: F401 - fixture

CASES = {
    "GoodTools European release for a No-Intro name": (
        "gba", "Final Fantasy Tactics Advance",
        ["Final Fantasy Tactics Advance (Europe) (En,Fr,De,Es,It).gba"],
        ["Final Fantasy Tactics Advance (U) [!].zip",
         "Final Fantasy Tactics Advance (J).zip",
         "Final Fantasy Tactics Advance (E) (M5).zip",
         "Final Fantasy Tactics Advance (USA, Australia).zip"],
        ["Final Fantasy Tactics Advance (E) (M5).zip",
         "Final Fantasy Tactics Advance (U) [!].zip",
         "Final Fantasy Tactics Advance (USA, Australia).zip",
         "Final Fantasy Tactics Advance (J).zip"],
    ),
    "plain release before sound restorations": (
        "gba", "Final Fantasy VI Advance",
        ["Final Fantasy VI Advance (Europe) (En,Fr,De,Es,It).gba"],
        ["Final Fantasy VI Advance (E) (M6) [sound_restoration_v2_1_eu_sanza_orchestra].zip",
         "Final Fantasy VI Advance (E) (M6) [sound_restoration_v2_1_eu_with_orchestra].zip",
         "Final Fantasy VI Advance (E) (M6).zip",
         "Final Fantasy VI Advance (U).zip"],
        ["Final Fantasy VI Advance (E) (M6).zip",
         "Final Fantasy VI Advance (U).zip",
         "Final Fantasy VI Advance (E) (M6) [sound_restoration_v2_1_eu_sanza_orchestra].zip",
         "Final Fantasy VI Advance (E) (M6) [sound_restoration_v2_1_eu_with_orchestra].zip"],
    ),
    "the named prototype, not its sibling": (
        "gb", "Lunar Chase",
        ["Lunar Chase (USA) (Proto 2).gb"],
        ["Lunar Chase (USA) (Proto 1).zip", "Lunar Chase (USA) (Proto 2).zip"],
        ["Lunar Chase (USA) (Proto 2).zip"],
    ),
    "a platform tag does not hide the named release": (
        "gba", "Banjo-Kazooie - Grunty's Revenge",
        ["Banjo-Kazooie - Grunty's Revenge (Europe) (En,Fr,De).gba"],
        ["Banjo-Kazooie - Grunty's Revenge (USA, Europe) (GBA).zip",
         "Banjo-Kazooie - Grunty's Revenge (Europe) (En,Fr,De) (GBA).zip",
         "Banjo-Kazooie - Grunty's Revenge (E) (M3).zip"],
        ["Banjo-Kazooie - Grunty's Revenge (Europe) (En,Fr,De) (GBA).zip",
         "Banjo-Kazooie - Grunty's Revenge (E) (M3).zip",
         "Banjo-Kazooie - Grunty's Revenge (USA, Europe) (GBA).zip"],
    ),
    "the original, never the revision being replaced": (
        "snes", "Alien 3",
        ["Alien 3 (USA).sfc"],
        ["Alien 3 (USA) (Rev 1).zip", "Alien 3 (Europe).zip", "Alien 3 (Japan).zip",
         "Alien 3 (USA).zip", "Alien 3 (Europe) [h1].zip"],
        ["Alien 3 (USA).zip", "Alien 3 (Europe).zip", "Alien 3 (Japan).zip", "Alien 3 (Europe) [h1].zip"],
    ),
    "a compilation is not the named release": (
        "snes", "Alien 3",
        ["Alien 3 (USA).sfc"],
        ["Alien 3 (USA) + Predator (USA).zip", "Alien 3 (USA).zip"],
        ["Alien 3 (USA).zip"],
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_replacement_ranking(picker, case):
    svc, old, grabbed, monkeypatch = picker
    platform, game, names, pool, expected = CASES[case]
    svc.store.request_replacement(game, platform, str(old), [md5(b"wanted")], names=names)
    left = [_release(title) for title in pool]
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: list(left))
    while svc.request(game, platform)["ok"]:
        left = [r for r in left if r.title != grabbed[-1]]
    assert grabbed == expected, case


DISC_CASES = {
    "replacing a CHD, the CHD releases first": (
        "Dino Crisis (USA) (Rev 1).chd", ["Dino Crisis (USA)"],
        ["Dino Crisis (USA).7z", "Dino Crisis (USA) (Rev 2).7z", "Dino Crisis (USA) [CHD]",
         "Dino Crisis (USA) (Rev 2) (CHD).zip"],
        ["Dino Crisis (USA) [CHD]", "Dino Crisis (USA).7z",
         "Dino Crisis (USA) (Rev 2) (CHD).zip", "Dino Crisis (USA) (Rev 2).7z"],
    ),
    "replacing a cue/bin, the usual order": (
        "Dino Crisis (USA) (Rev 1).cue", ["Dino Crisis (USA)"],
        ["Dino Crisis (USA).7z", "Dino Crisis (USA) (Rev 2).7z", "Dino Crisis (USA) [CHD]",
         "Dino Crisis (USA) (Rev 2) (CHD).zip"],
        ["Dino Crisis (USA).7z", "Dino Crisis (USA) [CHD]",
         "Dino Crisis (USA) (Rev 2).7z", "Dino Crisis (USA) (Rev 2) (CHD).zip"],
    ),
}


@pytest.mark.parametrize("case", list(DISC_CASES))
def test_a_disc_replacement_keeps_the_library_format_first(picker, case):
    """Decision 12: a CHD is replaced by a CHD release when one is offered."""
    svc, old, grabbed, monkeypatch = picker
    current, names, pool, expected = DISC_CASES[case]
    disc = old.parent.parent / "psx" / current
    disc.parent.mkdir(exist_ok=True)
    disc.write_bytes(b"MComprHD" + bytes(64))
    svc.store.request_replacement("Dino Crisis", "psx", str(disc), [md5(b"wanted")], names=names)
    left = [_release(title) for title in pool]
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: list(left))
    while svc.request("Dino Crisis", "psx")["ok"]:
        left = [r for r in left if r.title != grabbed[-1]]
    assert grabbed == expected, case


def test_a_gamecube_rvz_is_replaced_by_an_rvz_release_first(picker):
    """As a CHD is by a CHD release: an RVZ library keeps RVZ when a release says it is one."""
    svc, old, grabbed, monkeypatch = picker
    disc = old.parent.parent / "ngc" / "Pikmin (USA) (Demo).rvz"
    disc.parent.mkdir(exist_ok=True)
    disc.write_bytes(b"RVZ\x01" + bytes(64))
    svc.store.request_replacement("Pikmin", "ngc", str(disc), [md5(b"wanted")], names=["Pikmin (USA)"])
    left = [_release(title) for title in ("Pikmin (USA).zip", "Pikmin (USA).7z", "Pikmin (USA) [RVZ]")]
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: list(left))
    while svc.request("Pikmin", "ngc")["ok"]:
        left = [r for r in left if r.title != grabbed[-1]]
    assert grabbed[0] == "Pikmin (USA) [RVZ]" and len(grabbed) == 3, grabbed
