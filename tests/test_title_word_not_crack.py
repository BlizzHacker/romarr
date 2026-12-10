"""A word in the game's own name is not a PC scene tag (Discord, Dec 2026).

Minerva's PS3 dumps of "Ratchet & Clank Future: A Crack in Time" were all
refused as "a PC release (crack)" because the title says "Crack".
"""

from romarr.platforms import resolve
from romarr.selection import Release, judge

PATH = "./Redump/Sony - PlayStation 3/Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es).zip"
WANTED = "Ratchet & Clank Future: A Crack in Time"


def _minerva(title, path=PATH):
    return Release(title, 20 << 30, 40, (1000,), "magnet:?xt=urn:btih:abc", "torrent",
                   indexer="hub:minerva-archive", torrent_file_path=path,
                   file_selection_required=True)


def test_ps3_dump_with_crack_in_its_name_is_not_a_pc_release():
    release = _minerva("Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es)")
    verdict = judge(release, WANTED, resolve("ps3"))
    assert verdict.points > 0, verdict.verdict
    assert "PC release" not in (verdict.verdict or "")


def test_a_crack_tag_beyond_the_name_is_still_refused():
    release = Release("Ratchet & Clank Future A Crack in Time CRACK FIXED", 20 << 30, 40, (1000,),
                      "magnet:?xt=urn:btih:abc", "torrent")
    verdict = judge(release, WANTED, resolve("ps3"))
    assert verdict.points < 0
    assert "a PC release (crack)" in verdict.verdict


def test_other_game_names_that_share_a_scene_word():
    for wanted, slug in (("Rune Factory", "nds"), ("Darksiders", "xbox360")):
        platform = resolve(slug)
        if platform is None:
            continue
        verdict = judge(Release(f"{wanted} (USA)", 2 << 30, 20, (1000,), "magnet:?xt=urn:btih:abc",
                                "torrent"), wanted, platform)
        assert "PC release" not in (verdict.verdict or ""), (wanted, verdict.verdict)


def test_unrelated_request_still_refuses_a_scene_crack():
    release = Release("Dynasty Warriors Origins-RUNE", 30 << 30, 42, (1000,),
                      "magnet:?xt=urn:btih:abc", "torrent")
    verdict = judge(release, "Dynasty Warriors", resolve("ps1"))
    assert verdict.points < 0


def test_exact_ranking_of_a_frozen_set_of_release_titles():
    """The name's own "Crack" ranks like any word; scene tags past it still refuse."""
    from romarr.selection import best_release

    def ps3(title, size_gb, seeders, letter):
        return Release(title, size_gb << 30, seeders, (1080,),
                       "magnet:?xt=urn:btih:" + letter * 40, "torrent")

    candidates = [
        ps3("Ratchet & Clank Future - A Crack in Time (Europe) (En,Fr,De,Es,It)", 20, 10, "d"),
        ps3("Ratchet & Clank Future A Crack in Time CRACK FIXED", 20, 40, "c"),
        ps3("Ratchet & Clank Future A Crack in Time USA PS3-iMARS", 18, 30, "b"),
        ps3("Ratchet & Clank Future - A Crack in Time (USA) Crack-RUNE", 20, 40, "f"),
        ps3("Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es)", 20, 40, "a"),
        ps3("Ratchet & Clank Future A Crack in Time-SKIDROW", 18, 30, "g"),
        ps3("Ratchet & Clank Future Collection - Tools of Destruction + A Crack in Time PS3",
            40, 40, "e"),
    ]
    platform = resolve("ps3")
    scored = [(judge(r, WANTED, platform).points, r.title) for r in candidates]
    usable = [title for points, title in sorted(scored, key=lambda p: -p[0]) if points > 0]
    assert usable == [
        "Ratchet & Clank Future A Crack in Time USA PS3-iMARS",
        "Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es)",
        "Ratchet & Clank Future - A Crack in Time (Europe) (En,Fr,De,Es,It)",
    ]
    refused = {title: judge(r, WANTED, platform).verdict
               for r, (points, title) in zip(candidates, scored) if points <= 0}
    assert refused == {
        "Ratchet & Clank Future A Crack in Time CRACK FIXED": "a PC release (crack)",
        "Ratchet & Clank Future - A Crack in Time (USA) Crack-RUNE": "a PC release (crack)",
        "Ratchet & Clank Future A Crack in Time-SKIDROW": "a PC release (skidrow)",
        "Ratchet & Clank Future Collection - Tools of Destruction + A Crack in Time PS3":
            "title does not match 'Ratchet & Clank Future: A Crack in Time'",
    }
    assert best_release(candidates, WANTED, platform).title == usable[0]
