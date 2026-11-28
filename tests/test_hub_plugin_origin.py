"""The Plugins page says where each plugin comes from, with or without a runtime."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from romarr import hub


def entry(slug):
    return {"slug": slug, "name": slug.title(), "capabilities": ["search"]}


def fake_hub(monkeypatch, entries, installed, extra=()):
    official = SimpleNamespace(name="bundled", bundled=True)
    merged = SimpleNamespace(entries=[
        SimpleNamespace(entry=SimpleNamespace(**entry(slug)),
                        source=official if source is None
                        else SimpleNamespace(name=source, bundled=False))
        for slug, source in entries])
    catalog_sources = SimpleNamespace(load_all=lambda home: merged)
    monkeypatch.setattr(hub, "_import", lambda: (catalog_sources, object()))
    monkeypatch.setattr(hub, "_installed_slugs",
                        lambda registry: {s: {"enabled": True} for s in installed})
    monkeypatch.setattr(hub, "_uncatalogued", lambda registry, inst, seen: [
        {"slug": s, "name": s, "installed": True, "enabled": True,
         "origin": "local", "catalogue": ""} for s in extra])
    monkeypatch.delenv("ROMARR_ANDROID", raising=False)


def test_each_plugin_names_its_catalogue_and_the_totals_add_up(monkeypatch):
    fake_hub(monkeypatch, [("archive-org", None), ("vimm-net", "moveweight-vimm"),
                           ("torrents", "torrents")],
             installed={"archive-org", "vimm-net", "torrents"}, extra=["arcade-punks"])
    got = hub.plugins()
    origin = {i["slug"]: (i["origin"], i["catalogue"]) for i in got["items"]}
    assert origin["archive-org"] == ("official", "bundled")
    assert origin["vimm-net"] == ("catalogue", "moveweight-vimm")
    assert origin["arcade-punks"] == ("local", "")
    assert got["sources"] == {"official": 1, "third_party": 2,
                              "third_party_catalogues": ["moveweight-vimm", "torrents"],
                              "local": 1}
    assert got["runtime"] is True and got["total"] == 4


def test_android_browses_the_official_catalogue_read_only(monkeypatch):
    monkeypatch.setenv("ROMARR_ANDROID", "1")
    monkeypatch.setattr(hub, "_OFFICIAL_CACHE", {})
    real = hub.official_catalogue
    monkeypatch.setattr(hub, "official_catalogue", lambda: real(
        fetch=lambda url: {"plugins": [entry("archive-org"), entry("gamefaqs")]}))
    got = hub.plugins()
    assert [i["slug"] for i in got["items"]] == ["archive-org", "gamefaqs"]
    assert all(i["runnable"] is False and not i["installed"] for i in got["items"])
    assert got["runtime"] is False and "cannot run ROM Hub plugins" in got["notice"]
    assert got["sources"]["official"] == 2


def test_an_unreachable_catalogue_is_an_error_not_an_empty_list(monkeypatch):
    monkeypatch.setattr(hub, "_OFFICIAL_CACHE", {})

    def offline(url):
        raise ConnectionError("offline")

    got = hub.official_catalogue(fetch=offline)
    assert got["items"] == [] and "ConnectionError" in got["error"]


def test_the_catalogue_is_cached_between_page_views(monkeypatch):
    monkeypatch.setattr(hub, "_OFFICIAL_CACHE", {})
    calls = []

    def fetch(url):
        calls.append(url)
        return {"plugins": [entry("gamefaqs")]}

    hub.official_catalogue(fetch=fetch)
    hub.official_catalogue(fetch=fetch)
    assert calls == [hub.OFFICIAL_CATALOGUE_URL]
