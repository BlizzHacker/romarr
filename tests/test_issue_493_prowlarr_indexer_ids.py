"""Regression tests for issue #493: Prowlarr indexerIds selection."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from romarr.app import ROMarr as Service
from romarr.indexers import (
    INDEXER_TYPES,
    Prowlarr,
    ProwlarrConfig,
    parse_prowlarr_indexer_ids,
)
from romarr.store import Store


def test_493_parse_prowlarr_indexer_ids_accepts_csv_list_and_dedupes():
    assert parse_prowlarr_indexer_ids(None) == ()
    assert parse_prowlarr_indexer_ids("") == ()
    assert parse_prowlarr_indexer_ids("  ") == ()
    assert parse_prowlarr_indexer_ids("3, 7, 12, 7") == (3, 7, 12)
    assert parse_prowlarr_indexer_ids([5, "9", 5]) == (5, 9)
    with pytest.raises(ValueError):
        parse_prowlarr_indexer_ids("3, abc")
    with pytest.raises(ValueError):
        parse_prowlarr_indexer_ids("0, -1")


def test_493_prowlarr_search_passes_indexer_ids_on_both_queries():
    seen_urls: list[str] = []

    class FakeResponse:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class FakeSession:
        def get(self, url, headers=None, timeout=None):
            seen_urls.append(url)
            if "/api/v1/indexer" in url:
                return FakeResponse([{"id": 3, "privacy": "private"}, {"id": 7, "privacy": "public"}])
            return FakeResponse([])

    client = Prowlarr(
        ProwlarrConfig(
            base_url="http://prowlarr.local:9696",
            api_key="secret",
            indexer_ids=(3, 7),
        ),
        session=FakeSession(),
    )
    client.search("Super Mario World")

    search_urls = [u for u in seen_urls if "/api/v1/search" in u]
    assert len(search_urls) == 2  # Game categories + Other categories
    for u in search_urls:
        qs = parse_qs(urlsplit(u).query)
        assert qs.get("indexerIds") == ["3", "7"]


def test_493_prowlarr_search_omits_indexer_ids_when_empty():
    seen_urls: list[str] = []

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return []

    class FakeSession:
        def get(self, url, headers=None, timeout=None):
            seen_urls.append(url)
            return FakeResponse()

    client = Prowlarr(
        ProwlarrConfig(base_url="http://prowlarr.local:9696", api_key="secret"),
        session=FakeSession(),
    )
    client.search("Chrono Trigger")

    search_urls = [u for u in seen_urls if "/api/v1/search" in u]
    assert len(search_urls) == 2
    for u in search_urls:
        qs = parse_qs(urlsplit(u).query)
        assert "indexerIds" not in qs


def test_493_prowlarr_schema_exposes_indexer_ids_field():
    fields = {f["name"]: f for f in INDEXER_TYPES["prowlarr"]["fields"]}
    assert "indexer_ids" in fields


def test_493_service_wires_stored_prowlarr_indexer_ids_and_tests_them(tmp_path, monkeypatch):
    svc = Service(env={"ROMARR_DATA": str(tmp_path / "romarr.json")})
    svc.store.put_item("indexers", {
        "type": "prowlarr",
        "name": "Prowlarr",
        "enable": True,
        "url": "http://prowlarr.local:9696",
        "api_key": "secret",
        "indexer_ids": "3, 7",
    })
    svc.reload_clients()
    assert svc.prowlarr._config.indexer_ids == (3, 7)

    # Test endpoint reports available IDs and warns on unknown selected IDs
    monkeypatch.setattr(
        Prowlarr,
        "indexers",
        lambda self: [
            {"id": 3, "name": "GGn", "privacy": "private"},
            {"id": 7, "name": "1337x", "privacy": "public"},
        ],
    )
    ok_res = svc.test_indexer({
        "type": "prowlarr",
        "url": "http://prowlarr.local:9696",
        "api_key": "secret",
        "indexer_ids": "3, 7",
    })
    assert ok_res["ok"] is True
    assert "3:GGn" in ok_res["message"]
    assert "searching 2 selected" in ok_res["message"]

    bad_res = svc.test_indexer({
        "type": "prowlarr",
        "url": "http://prowlarr.local:9696",
        "api_key": "secret",
        "indexer_ids": "not-an-id",
    })
    assert bad_res["ok"] is False
