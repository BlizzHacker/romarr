"""The same game on other platforms (competitor gap N2, Gamarr #286).

A game owned on one platform shows where else it is owned or wanted, offers
to add it on another platform, and library tiles say how many other
platforms hold the same title.
"""
from __future__ import annotations

import shutil
import subprocess
import threading

import pytest

from romarr.app import ROMarr
from romarr.libraries import Game
from romarr.ui import JS


@pytest.fixture
def service(tmp_path):
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    svc._library_cache = ([
        Game("1", "Chrono Trigger", "Super Nintendo", platform_slug="snes"),
        Game("2", "Chrono Trigger", "Nintendo DS", platform_slug="nds"),
        Game("3", "Chrono Trigger", "PlayStation", platform_slug="psx", origin="cloud"),
        Game("4", "EarthBound", "Super Nintendo", platform_slug="snes"),
    ], 0, "")
    return svc


def test_other_platforms_lists_owned_and_wanted_but_not_cloud_or_here(service):
    service.store.want("Chrono Trigger", "switch", monitored=False)
    service.store.want("Chrono Trigger", "gba", monitored=True)
    rows = service.other_platforms("Chrono Trigger", "snes")
    assert [(r["platform"], r["state"]) for r in rows] == [
        ("gba", "monitored"), ("nds", "library"), ("switch", "unmonitored")]
    assert all(r["platform_name"] for r in rows)
    # Title matching uses the library's own key, so punctuation does not split it.
    assert [r["platform"] for r in service.other_platforms("chrono trigger!", "nds")] == [
        "gba", "snes", "switch"]
    assert service.other_platforms("EarthBound", "snes") == []
    assert service.other_platforms("", "snes") == []


def test_game_detail_carries_other_platforms(service):
    detail = service.game_detail("snes", title="Chrono Trigger")
    assert [r["platform"] for r in detail["other_platforms"]] == ["nds"]


def test_library_rows_say_which_other_platforms_own_the_title(service):
    out = service.library_view(platform="", limit=50)
    also = {(g["name"], g.get("platform_slug")): g.get("also_on", []) for g in out["items"]}
    assert also[("Chrono Trigger", "snes")] == ["nds"]
    assert also[("Chrono Trigger", "nds")] == ["snes"]
    assert also[("EarthBound", "snes")] == []


def test_titles_are_folded_once_per_library_not_once_per_page(service, monkeypatch):
    """On a 100,000-game library this was most of every page request."""
    service.library_view(platform="", limit=50)
    folded = []
    fold = ROMarr._title_key
    monkeypatch.setattr(ROMarr, "_title_key",
                        staticmethod(lambda value: folded.append(value) or fold(value)))
    out = service.library_view(platform="", limit=1)
    assert len(folded) <= 1, "only the row on the page"
    assert out["items"][0]["also_on"] == ["nds"]


def test_a_new_library_replaces_what_is_owned(service):
    """A refresh that adds and drops games is seen by the next page."""
    assert service._game_state("EarthBound", "snes") == "library"
    service._publish_library([
        Game("1", "Chrono Trigger", "Super Nintendo", platform_slug="snes"),
        Game("5", "Chrono Trigger", "Game Boy Advance", platform_slug="gba"),
    ], "", partial=False)
    also = {g["platform_slug"]: g.get("also_on", [])
            for g in service.library_view(limit=50)["items"]}
    assert also == {"snes": ["gba"], "gba": ["snes"]}
    assert service._game_state("EarthBound", "snes") == ""


def test_a_request_for_the_replaced_library_leaves_the_new_index_alone(service):
    """It read the old library, then waited while the new one was indexed."""
    old = service._library_cache

    class Refreshed:
        """The lock, taken only after a refresh and a request for the new library."""
        def __enter__(self):
            service._library_cache = ([Game("9", "EarthBound", "Super Nintendo", platform_slug="snes")], 0, "")
            service._OWNED_INDEX_LOCK = threading.Lock()
            service._owned_index()

        def __exit__(self, *exc):
            return False

    service._OWNED_INDEX_LOCK = Refreshed()
    named, _, _ = service._owned_index()
    assert ("chronotrigger", "snes") in named, "still answers for the library it was asked about"
    assert old[0] is not service._library_cache[0]
    assert service._owned_index_cache[0] is service._library_cache[0]


def test_identified_titles_count_only_where_they_are_asked_for(service):
    """A folder game's provider title answers lookups, not the shelf's own names."""
    service._library_cache = ([
        Game("1", "ct-usa", "Super Nintendo", platform_slug="snes",
             identified_title="Chrono Trigger"),
        Game("2", "Chrono Trigger", "Nintendo DS", platform_slug="nds", origin="cloud"),
    ], 0, "")
    assert service._owned_keys() == {("ctusa", "snes")}
    assert service._owned_keys(include_identified=True) == {
        ("ctusa", "snes"), ("chronotrigger", "snes")}
    assert service._owned_platforms_by_title() == {"ctusa": {"snes"}}


def test_game_page_card_offers_only_platforms_the_game_is_not_on():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = JS.index("function gameOtherPlatformsCard(")
    end = JS.index("function wireOtherPlatforms(")
    harness = """
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const gameHref=(p,i,t)=>'#game/'+p+'/~'+t;
const PLATFORMS=[{slug:'snes',name:'Super Nintendo'},{slug:'nds',name:'Nintendo DS'},{slug:'switch',name:'Switch'}];
"""
    checks = """
const html=gameOtherPlatformsCard({title:'Chrono <Trigger>',platform:'snes',
  other_platforms:[{platform:'nds',platform_name:'Nintendo DS',state:'library'}]});
if(!html.includes('In library')) throw new Error('state label missing');
if(html.includes('<Trigger>')) throw new Error('title not escaped');
const options=[...html.matchAll(/<option value="([^"]+)"/g)].map(m=>m[1]);
if(JSON.stringify(options)!=='["switch"]') throw new Error('options '+options);
if(gameOtherPlatformsCard({title:''})!=='') throw new Error('empty title should render nothing');
"""
    result = subprocess.run([node, "-"], input=harness + JS[start:end] + checks, encoding="utf-8",
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
