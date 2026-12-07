"""Time to beat from IGDB (competitor gap #3, the part ROMarr lacked)."""
from __future__ import annotations

import pytest

import romarr.time_to_beat as ttb
from romarr.app import ROMarr

CFG = {"type": "igdb", "client_id": "a", "token": "b"}


def test_lookup_reads_igdb_and_escapes_the_title(monkeypatch):
    calls = []

    def fake_query(cfg, endpoint, body, *, strict=False):
        calls.append((endpoint, body, strict))
        if endpoint == "games":
            return [{"id": 1025, "name": "Zelda: Ocarina of Time"}]
        return [{"hastily": 90000, "normally": 120000, "completely": 0, "count": 41}]

    monkeypatch.setattr(ttb, "igdb_query", fake_query)
    out = ttb.lookup(CFG, 'Zelda "Ocarina" of Time')
    assert out == {"game": "Zelda: Ocarina of Time", "hastily": 90000,
                   "normally": 120000, "completely": 0, "count": 41}
    assert '"Zelda  Ocarina  of Time"' in calls[0][1]
    assert calls[1] == ("game_time_to_beats",
                        "fields hastily,normally,completely,count; where game_id = 1025;", True)


def test_lookup_returns_nothing_when_igdb_knows_nothing(monkeypatch):
    monkeypatch.setattr(ttb, "igdb_query", lambda cfg, ep, body, strict=False:
                        [{"id": 7, "name": "X"}] if ep == "games" else [{"hastily": 0}])
    assert ttb.lookup(CFG, "X") == {}
    monkeypatch.setattr(ttb, "igdb_query", lambda *a, **k: [])
    assert ttb.lookup(CFG, "X") == {}
    assert ttb.lookup(CFG, '""') == {}


def test_cache_keeps_hits_a_week_and_misses_an_hour():
    now = [0.0]
    answers = {"Found": {"game": "Found", "hastily": 60, "normally": 0, "completely": 0, "count": 1}}
    fetched = []

    def fetch(cfg, title):
        fetched.append(title)
        return answers.get(title, {})

    cache = ttb.TimeToBeat(clock=lambda: now[0], fetch=fetch)
    assert cache.get(None, "Found") == {"configured": False, "source": "IGDB"}
    assert cache.get(CFG, "Found")["found"] is True
    assert cache.get(CFG, "  found ")["hastily"] == 60
    assert cache.get(CFG, "Missing")["found"] is False
    now[0] = ttb.TTL_MISSING + 1
    cache.get(CFG, "Missing")
    cache.get(CFG, "Found")
    assert fetched == ["Found", "Missing", "Missing"]


def test_a_failing_igdb_reads_as_unavailable_and_is_not_cached():
    calls = []

    def boom(cfg, title):
        calls.append(title)
        raise RuntimeError("down")

    cache = ttb.TimeToBeat(fetch=boom)
    assert cache.get(CFG, "X") == {"configured": True, "source": "IGDB", "found": False,
                                   "error": "IGDB did not answer"}
    cache.get(CFG, "X")
    assert calls == ["X", "X"]


def test_service_uses_the_configured_igdb(tmp_path, monkeypatch):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    assert service.time_to_beat("Metroid")["configured"] is False
    service.store.put_item("metadata_providers", dict(CFG))
    monkeypatch.setattr(ttb, "lookup", lambda cfg, title: pytest.fail("cache bypassed"))
    service.time_to_beat_cache = ttb.TimeToBeat(
        fetch=lambda cfg, title: {"game": title, "hastily": 3600, "normally": 0, "completely": 0, "count": 2})
    out = service.time_to_beat("Metroid")
    assert out["found"] and out["hastily"] == 3600
