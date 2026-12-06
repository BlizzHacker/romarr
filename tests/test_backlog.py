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
