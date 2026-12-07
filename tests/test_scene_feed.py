"""xREL.to scene releases in Discover (competitor gap map #8).

The fetch is faked; the fixture follows the field names of xREL's published
OpenAPI description (`list`, `dirname`, `group_name`, `time`, `ext_info`,
`flags`).
"""

from __future__ import annotations


import pytest
import requests

from romarr import scene_feed
from romarr.scene_feed import SceneFeed, parse, platform_for

PAYLOAD = {"total_count": 4, "pagination": {"current_page": 1, "per_page": 100},
           "list": [
    {"id": "1", "dirname": "Metroid.Prime.4.Beyond.NSW-VENOM", "group_name": "VENOM",
     "time": 1765100000, "link_href": "https://www.xrel.to/game-nfo/1/x.html",
     "ext_info": {"type": "console", "title": "Metroid Prime 4: Beyond"},
     "flags": {"english": True, "fix_rls": False, "nuke_rls": False}},
    {"id": "2", "dirname": "Some.PC.Game-RUNE", "group_name": "RUNE", "time": "1765090000",
     "link_href": "http://insecure.example/x",
     "ext_info": {"type": "game", "title": "Some PC Game"}, "flags": {}},
    {"id": "3", "dirname": "A.Movie.2026.1080p.BluRay.x264-GRP", "group_name": "GRP",
     "time": 1765080000, "ext_info": {"type": "movie", "title": "A Movie"}, "flags": {}},
    {"id": "4", "dirname": "Bad.Dump.PS5-NUKED", "group_name": "NUKED", "time": 1765070000,
     "ext_info": {"type": "console", "title": "Bad Dump"}, "flags": {"nuke_rls": True}},
]}


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_parse_keeps_only_unnuked_game_and_console_releases():
    rows = parse(PAYLOAD)
    assert [r["release"] for r in rows] == ["Metroid.Prime.4.Beyond.NSW-VENOM", "Some.PC.Game-RUNE"]
    switch, pc = rows
    assert (switch["platform"], switch["title"], switch["group"]) == ("switch", "Metroid Prime 4: Beyond", "VENOM")
    assert switch["released"].startswith("2025-12-") and switch["english"] is True
    assert pc["platform"] == "win"                  # xREL "game" is a PC game
    assert pc["link"] == ""                          # only https links are passed on


@pytest.mark.parametrize("release,kind,slug", [
    ("Game.Name.PS4-DUPLEX", "console", "ps4"),
    ("Game_Name_3DS-BigBlueBox", "console", "3ds"),
    ("PS4.Remaster.Collection.NSW-VENOM", "console", "ps4"),   # first tag wins
    ("Wii.Sports.Resort.PAL.WII-ZRY", "console", "wii"),
    ("Game.Name-FLT", "console", ""),                 # no tag, no guess
    ("NSWorld.Tour-GRP", "console", ""),              # never a bare substring
])
def test_platform_tags_are_whole_tokens(release, kind, slug):
    assert platform_for(release, kind) == slug


def test_parse_survives_garbage():
    assert parse(None) == [] and parse({"list": "x"}) == [] and parse({"list": [1, None]}) == []


def test_feed_is_cached_and_refetched_when_stale():
    clock = [1000.0]
    session = FakeSession([FakeResponse(payload=PAYLOAD), FakeResponse(payload={"list": []})])
    feed = SceneFeed(session=session, clock=lambda: clock[0])
    first = feed.latest()
    assert len(first["items"]) == 2 and first["error"] is None and first["source"] == "xREL.to"
    feed.latest()
    assert len(session.calls) == 1
    url, kwargs = session.calls[0]
    assert url == scene_feed.LATEST_URL and kwargs["allow_redirects"] is False
    clock[0] += scene_feed.TTL_SECONDS
    assert feed.latest()["items"] == []
    assert len(session.calls) == 2


def test_a_failed_fetch_keeps_the_last_good_list():
    clock = [0.0]
    session = FakeSession([FakeResponse(payload=PAYLOAD),
                           requests.ConnectionError("down")])
    feed = SceneFeed(session=session, clock=lambda: clock[0])
    feed.latest()
    clock[0] += scene_feed.TTL_SECONDS
    out = feed.latest()
    assert len(out["items"]) == 2
    assert "last list" in out["error"]


def test_a_non_200_is_an_error_not_an_empty_shelf():
    feed = SceneFeed(session=FakeSession([FakeResponse(status=503)]))
    out = feed.latest()
    assert out["items"] == [] and out["error"]


def test_service_marks_releases_the_library_already_wants(tmp_path):
    from romarr.app import ROMarr
    from romarr.store import WantedItem
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_KIND": "folder",
                      "LIBRARY_PATH": str(tmp_path)})
    service.scene_feed = SceneFeed(session=FakeSession([FakeResponse(payload=PAYLOAD)]))
    service.store.wanted.append(WantedItem("Metroid Prime 4: Beyond", "switch"))
    out = service.discover_scene(limit=10)
    states = {r["release"]: r["state"] for r in out["items"]}
    assert states["Metroid.Prime.4.Beyond.NSW-VENOM"] == "monitored"
