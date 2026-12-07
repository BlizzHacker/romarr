"""Regression tests for BlizzHacker/romarr#464 (joined XBOX360 / XBOXONE foreign platform markers)."""

from romarr.platforms import resolve
from romarr.indexers import Release
from romarr.selection import judge


def _judge(title: str, platform: str, game: str = "Phantasy Star Universe", size: int = 4_000_000_000):
    rel = Release(title=title, size=size, seeders=25, indexer="test", download_url="https://example.invalid/1", categories=(1000,), protocol="torrent")
    return judge(rel, game, resolve(platform))


def test_win_refuses_joined_xbox360_scene_release():
    res = _judge("Phantasy.Star.Universe.PAL.XBOX360-DNL", platform="win")
    assert not res.accepted
    assert "xbox360" in res.verdict.lower()


def test_win_refuses_xbox360_int_release():
    res = _judge("Phantasy Star Universe NTSC iNT XBOX360-Gamestop", platform="win")
    assert not res.accepted
    assert "xbox360" in res.verdict.lower()


def test_win_still_accepts_pc_scene_release():
    res = _judge("Phantasy.Star.Universe.Ambition.Of.Illuminus-HATRED", platform="win")
    assert res.accepted


def test_xbox360_still_accepts_joined_xbox360_release():
    res = _judge("Phantasy.Star.Universe.PAL.XBOX360-DNL", platform="xbox360")
    assert res.accepted


def test_original_xbox_refuses_joined_xbox360_release():
    res = _judge("Phantasy.Star.Universe.PAL.XBOX360-DNL", platform="xbox")
    assert not res.accepted
    assert "xbox360" in res.verdict.lower()


def test_win_refuses_joined_xboxone_and_psvita_releases():
    res_xo = _judge("Phantasy.Star.Universe.XBOXONE-SCENE", platform="win")
    assert not res_xo.accepted
    assert "xboxone" in res_xo.verdict.lower()

    res_v = _judge("Phantasy.Star.Universe.PSVITA-SCENE", platform="win")
    assert not res_v.accepted
    assert "psvita" in res_v.verdict.lower()
