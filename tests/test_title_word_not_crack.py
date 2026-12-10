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
