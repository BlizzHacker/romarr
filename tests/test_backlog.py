"""Tests for BacklogStore, Backlog Roulette, and zero-key PC intelligence."""

from __future__ import annotations

import random

import pytest

from romarr.backlog import VALID_STATUSES, BacklogStore, pc_intel_links


def test_backlog_upsert_list_and_counts(tmp_path):
    store = BacklogStore(tmp_path / "backlog.db")
    e1 = store.upsert(title="Chrono Trigger", platform="snes", status="playing", rating=10, notes="Masterpiece")
    e2 = store.upsert(title="Hollow Knight", platform="pc", status="completed", rating=9)
    e3 = store.upsert(title="Super Metroid", platform="snes", status="wanted")

    assert e1.status == "playing"
    assert e1.rating == 10
    assert e2.status == "completed"
    assert e3.platform == "snes"

    all_data = store.list_entries()
    assert len(all_data["items"]) == 3
    assert all_data["counts"]["playing"] == 1
    assert all_data["counts"]["completed"] == 1
    assert all_data["counts"]["wanted"] == 1
    assert set(all_data["statuses"]) == set(VALID_STATUSES)

    snes_only = store.list_entries(platform="snes", status="playing")
    assert [x["title"] for x in snes_only["items"]] == ["Chrono Trigger"]


def test_backlog_validation_rejects_bad_status_and_empty_key(tmp_path):
    store = BacklogStore(tmp_path / "backlog.db")
    with pytest.raises(ValueError):
        store.upsert(title="Mario", status="not-a-status")
    with pytest.raises(ValueError):
        store.upsert(title="", game_key="")


def test_backlog_roulette_excludes_completed_and_shelved_by_default(tmp_path):
    store = BacklogStore(tmp_path / "backlog.db")
    store.upsert(game_key="1", title="Finished Game", platform="snes", status="completed")
    store.upsert(game_key="2", title="Shelved Game", platform="snes", status="shelved")

    library = [
        {"id": "1", "name": "Finished Game", "platform": "snes", "genres": ("RPG",)},
        {"id": "2", "name": "Shelved Game", "platform": "snes", "genres": ("Action",)},
        {"id": "3", "name": "EarthBound", "platform": "snes", "genres": ("RPG",)},
    ]
    res = store.spin_roulette(library, platform="snes", genre="rpg", rng=random.Random(42))
    assert res["ok"] is True
    assert res["candidates_count"] == 1
    assert res["pick"]["title"] == "EarthBound"
    assert res["pick"]["status"] == "unplayed"
    assert res["pick"]["pc_intel"]["pcgamingwiki_url"].startswith("https://www.pcgamingwiki.com/")


def test_pc_intel_links_with_and_without_steam_appid():
    with_id = pc_intel_links("Hades", platform="pc", steam_appid="1145360")
    assert with_id["is_pc"] is True
    assert with_id["protondb_url"] == "https://www.protondb.com/app/1145360"
    assert "Hades" in with_id["pcgamingwiki_url"]

    no_id = pc_intel_links("Super Mario World", platform="snes")
    assert no_id["is_pc"] is False
    assert "protondb.com/search?q=Super+Mario+World" in no_id["protondb_url"]


def test_backlog_partial_update_preserves_fields_and_rejects_bad_rating(tmp_path):
    store = BacklogStore(tmp_path / "backlog.db")
    created = store.upsert(game_key="g1", title="EarthBound", platform="snes", status="playing", rating=9, notes="Classic")
    updated = store.upsert(game_key=created.game_key, status="completed")
    assert updated.title == "EarthBound"
    assert updated.platform == "snes"
    assert updated.rating == 9
    assert updated.notes == "Classic"
    assert updated.status == "completed"
    with pytest.raises(ValueError):
        store.upsert(game_key="g1", status="playing", rating=11)
    with pytest.raises(ValueError):
        store.upsert(game_key="g1", status="playing", rating=8.5)


def test_fetch_pc_compatibility_resolves_protondb_and_steam_deck_and_caches():
    from romarr.backlog import clear_pc_compat_cache, fetch_pc_compatibility

    clear_pc_compat_cache()
    calls = []

    class FakeResp:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code

        def json(self):
            return self._payload

    class FakeSession:
        def get(self, url, **kwargs):
            calls.append((url, kwargs.get("params")))
            if "storesearch" in url:
                return FakeResp({
                    "items": [
                        {"id": 1145350, "name": "Hades II"},
                        {"id": 1145360, "name": "Hades"},
                    ]
                })
            if "protondb.com/api/v1/reports/summaries/1145360.json" in url:
                return FakeResp({"tier": "platinum", "confidence": "strong", "total": 766})
            if "ajaxgetdeckappcompatibilityreport" in url:
                return FakeResp({"success": 1, "results": {"appid": 1145360, "resolved_category": 3}})
            return FakeResp({}, status_code=404)

    first = fetch_pc_compatibility("Hades", platform="pc", session=FakeSession())
    assert first["is_pc"] is True
    assert first["resolved_appid"] == "1145360"
    assert first["protondb_url"] == "https://www.protondb.com/app/1145360"
    assert first["protondb_tier"] == "platinum"
    assert first["protondb_reports"] == 766
    assert first["steam_deck_status"] == "verified"
    assert first["steam_deck_category"] == 3
    assert first["linux_playable"] is True
    assert first["cached"] is False
    assert len(calls) == 3

    # Second call hits cache without any network traffic
    second = fetch_pc_compatibility("Hades", platform="pc", session=FakeSession())
    assert second["cached"] is True
    assert second["steam_deck_status"] == "verified"
    assert len(calls) == 3

    # Non-PC platform skips network completely
    snes = fetch_pc_compatibility("Chrono Trigger", platform="snes", session=FakeSession())
    assert snes["is_pc"] is False
    assert snes["steam_deck_status"] == "unknown"
    assert len(calls) == 3


def test_fetch_pc_compatibility_fails_soft_on_upstream_errors():
    from romarr.backlog import clear_pc_compat_cache, fetch_pc_compatibility

    clear_pc_compat_cache()

    class BrokenSession:
        def get(self, url, **kwargs):
            raise OSError("offline")

    res = fetch_pc_compatibility("Hades", platform="pc", steam_appid="1145360", session=BrokenSession())
    assert res["is_pc"] is True
    assert res["resolved_appid"] == "1145360"
    assert res["protondb_tier"] == ""
    assert res["steam_deck_status"] == "unknown"
    assert res["linux_playable"] is False


def test_backlog_insights_burndown_streak_and_recommendations(tmp_path):
    import datetime as dt
    from romarr.play_journal import PlayJournal

    store = BacklogStore(tmp_path / "backlog.db")
    journal = PlayJournal(tmp_path / "backlog.db", tmp_path / "shots")
    store.upsert(game_key="1", title="Chrono Trigger", platform="snes", status="completed", rating=10)
    store.upsert(game_key="2", title="Final Fantasy VI", platform="snes", status="owned")
    store.upsert(game_key="3", title="Doom", platform="pc", status="shelved", rating=6)

    today = dt.date(2026, 12, 25)
    journal.add_entry(title="Chrono Trigger", platform="snes", played_on="2026-12-25", minutes=90, note="Ending")
    journal.add_entry(title="Chrono Trigger", platform="snes", played_on="2026-12-24", minutes=60, note="Magus")

    library = [
        {"id": "1", "name": "Chrono Trigger", "platform": "snes", "genres": ("RPG",)},
        {"id": "2", "name": "Final Fantasy VI", "platform": "snes", "genres": ("RPG",), "cover": "ff6.jpg"},
        {"id": "3", "name": "Doom", "platform": "pc", "genres": ("Shooter",)},
        {"id": "4", "name": "Super Mario World", "platform": "snes", "genres": ("Platformer",)},
    ]
    ins = store.insights(library, journal_entries=journal.all_entries(), today=today)
    assert ins["ok"] is True
    assert ins["tracked_total"] == 3
    assert ins["completed_total"] == 1
    assert ins["completion_pct"] == 33.3
    assert ins["average_rating"] == 8.0
    assert ins["sessions_7d"] == 2
    assert ins["minutes_7d"] == 150
    assert ins["streak_days"] == 2
    assert len(ins["monthly_burndown"]) == 6
    assert ins["monthly_burndown"][-1]["month"] == "2026-12"
    assert ins["monthly_burndown"][-1]["minutes"] == 150
    # Final Fantasy VI matches both favorite RPG genre and SNES platform -> ranked #1
    assert ins["recommended_next"][0]["title"] == "Final Fantasy VI"
    assert "RPG" in ins["recommended_next"][0]["reason"]
    # Completed/shelved titles are excluded
    rec_titles = [x["title"] for x in ins["recommended_next"]]
    assert "Chrono Trigger" not in rec_titles
    assert "Doom" not in rec_titles


def test_backlog_insights_http_endpoint(tmp_path):
    import http.client
    import json
    from http.server import ThreadingHTTPServer
    from threading import Thread
    from romarr.app import ROMarr, make_handler

    app = ROMarr({
        "ROMARR_DATA": str(tmp_path / "app.json"),
        "LIBRARY_PATH": str(tmp_path / "roms"),
        "ROMARR_API_KEY": "test-insights-key",
    })
    app.backlog_store().upsert(title="EarthBound", platform="snes", status="completed", rating=9)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    t = Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        conn.request("GET", "/api/v1/backlog/insights")
        unauth = conn.getresponse()
        unauth.read()
        assert unauth.status == 401

        conn.request("GET", "/api/v1/backlog/insights", headers={"X-Api-Key": "test-insights-key"})
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        assert resp.status == 200
        assert body["ok"] is True
        assert body["completed_total"] == 1
        assert body["average_rating"] == 9.0
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2)
