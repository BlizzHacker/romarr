"""Regression tests for Issue #889: per-platform allowed indexers & plugins."""
from __future__ import annotations

from types import SimpleNamespace
import pytest

from romarr.app import ROMarr
from romarr.platforms import resolve
from romarr.selection import Release


class _StubIndexer:
    def __init__(self, name: str, config_id: str, itype: str, titles: list[str]):
        self.name = name
        self._romarr_config_id = config_id
        self._romarr_type = itype
        self._titles = titles
        self.calls: list[str] = []

    def search(self, term: str):
        self.calls.append(term)
        return [
            Release(
                title=t,
                indexer=self.name,
                download_url=f"magnet:?xt=urn:btih:{self.name}-{idx}",
                size=1024,
                categories=(),
                protocol="torrent",
                seeders=10,
            )
            for idx, t in enumerate(self._titles)
        ]


def _service(tmp_path, monkeypatch):
    from romarr.scheduler import Scheduler
    from romarr import app as app_module

    monkeypatch.setattr(Scheduler, "start", lambda self: None)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "k"})
    # Stub Prowlarr so we can tell whether it was queried.
    prowlarr_calls: list[str] = []

    def fake_prowlarr_search(term):
        prowlarr_calls.append(term)
        return [
            Release(
                title="Random Prowlarr Junk (PC)",
                indexer="RandomIndexer",
                download_url="magnet:?xt=urn:btih:prowlarr1",
                size=1024,
                categories=(),
                protocol="torrent",
                seeders=5,
            )
        ]

    monkeypatch.setattr(service.prowlarr, "search", fake_prowlarr_search)
    service._test_prowlarr_calls = prowlarr_calls

    hydra = _StubIndexer("Hydra FitGirl", "idx_hydra_1", "hydra", ["Cyberpunk 2077 FitGirl Repack"])
    nzb = _StubIndexer("NZBGeek", "idx_nzb_1", "newznab", ["Cyberpunk 2077 Random NZB"])
    service.indexers = [hydra, nzb]
    service._test_hydra = hydra
    service._test_nzb = nzb

    hub_calls: list[tuple[str, object]] = []

    def fake_hub_releases(query, platform=None, *, only=None, include_browser=False):
        hub_calls.append((query, only))
        return [
            Release(
                title="Cyberpunk 2077 [DODI Repack]",
                indexer="hub:repacks",
                download_url="magnet:?xt=urn:btih:hubrepacks1",
                size=1024,
                categories=(),
                protocol="torrent",
                seeders=20,
            )
        ]

    monkeypatch.setattr(service, "_hub_releases", fake_hub_releases)
    service._test_hub_calls = hub_calls
    return service


def test_platform_sources_restricts_win_to_hydra_and_repacks_plugin(tmp_path, monkeypatch):
    service = _service(tmp_path, monkeypatch)
    service.store.update_settings({
        "platform_sources": {"win": ["indexer-type:hydra", "hub:repacks"]}
    })

    releases = service._search_releases("Cyberpunk 2077", resolve("win"))
    indexers = {r.indexer for r in releases}
    assert indexers == {"Hydra FitGirl", "hub:repacks"}
    assert service._test_prowlarr_calls == []
    assert service._test_nzb.calls == []
    assert service._test_hydra.calls
    assert service._test_hub_calls
    assert all(only == ("repacks",) for _, only in service._test_hub_calls)


def test_platform_sources_can_exclude_hub_completely(tmp_path, monkeypatch):
    service = _service(tmp_path, monkeypatch)
    service.store.update_settings({
        "platform_sources": {"win": ["indexer:idx_hydra_1"]}
    })

    releases = service._search_releases("Cyberpunk 2077", resolve("win"))
    assert {r.indexer for r in releases} == {"Hydra FitGirl"}
    assert service._test_prowlarr_calls == []
    assert service._test_nzb.calls == []
    assert service._test_hub_calls == []


def test_unrestricted_platform_still_searches_all_sources(tmp_path, monkeypatch):
    service = _service(tmp_path, monkeypatch)
    service.store.update_settings({
        "platform_sources": {"win": ["hub:repacks"]}
    })

    releases = service._search_releases("Super Metroid", resolve("snes"))
    assert service._test_prowlarr_calls
    assert service._test_hydra.calls
    assert service._test_nzb.calls
    assert any(only is None for _, only in service._test_hub_calls)
    assert len(releases) >= 3


def test_store_validates_and_normalizes_platform_sources(tmp_path, monkeypatch):
    service = _service(tmp_path, monkeypatch)
    updated = service.store.update_settings({
        "platform_sources": {
            "WIN": ["  Hub:Repacks ", "indexer-type:HYDRA", "hub:repacks"],
            "snes": [],
        }
    })
    assert updated["platform_sources"] == {"win": ["hub:repacks", "indexer-type:hydra"]}
    with pytest.raises(ValueError, match="platform_sources"):
        service.store.update_settings({"platform_sources": "not-a-dict"})
