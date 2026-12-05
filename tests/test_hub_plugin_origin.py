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
    monkeypatch.setattr(hub, "_inspect_registry", lambda registry: ({
        slug: SimpleNamespace(slug=slug, enabled=True, manifest=SimpleNamespace(name=slug))
        for slug in set(installed).union(extra)
    }, {}))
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


def test_missing_plugin_keeps_catalogue_and_search_usable(tmp_path, monkeypatch, caplog):
    import json
    from rom_hub import registry

    with monkeypatch.context() as fixture:
        fake_hub(fixture, [("homebrew", None), ("arcade-punks", None)], installed=())
        catalogue, _ = hub._import()
    monkeypatch.setattr(hub, "HOME", tmp_path)
    monkeypatch.setattr(hub, "_import", lambda: (catalogue, registry))
    monkeypatch.delenv("ROMARR_ANDROID", raising=False)

    reg = registry.Registry(tmp_path)
    (tmp_path / "state.json").write_text(json.dumps({
        "arcade-punks": {"source": "https://example.org/arcade-punks", "ref": "v1.0.0"},
        "homebrew": {"enabled": True},
        "local-archive": {"enabled": False},
        "local-broken": {"enabled": True},
    }), encoding="utf-8")

    def write_plugin(slug):
        path = reg.plugins_dir / slug
        path.mkdir()
        (path / "manifest.toml").write_text(f"""
[plugin]
slug = "{slug}"
name = "Fixture"
version = "1.0.0"
rpp_version = "1"

[capabilities]
search = "fixture:Search"
""", encoding="utf-8")

    write_plugin("homebrew")
    write_plugin("local-archive")
    rows = {row["slug"]: row for row in hub.plugins()["items"]}
    assert rows["homebrew"]["installed"] and rows["homebrew"]["enabled"]
    assert rows["local-archive"]["installed"] and not rows["local-archive"]["enabled"]
    assert rows["arcade-punks"]["broken"] and rows["arcade-punks"]["repair_available"]
    assert rows["local-broken"]["origin"] == "local" and not rows["local-broken"]["repair_available"]
    assert hub.searchable_plugins() == ["homebrew"]
    assert "could not load registered plugin arcade-punks" in caplog.text

    def repair(*args):
        assert args == ("plugin", "install", "https://example.org/arcade-punks", "--ref", "v1.0.0")
        write_plugin("arcade-punks")
        return {"ok": True}

    monkeypatch.setattr(hub, "_run_cli", repair)
    assert hub.repair_plugin("arcade-punks") == {"ok": True}
    repaired = {row["slug"]: row for row in hub.plugins()["items"]}["arcade-punks"]
    assert repaired["installed"] and not repaired.get("broken")


def test_bad_registry_is_reported(tmp_path, monkeypatch, caplog):
    from rom_hub import registry

    (tmp_path / "state.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(hub, "HOME", tmp_path)
    catalogue = SimpleNamespace(load_all=lambda _home: SimpleNamespace(entries=[]))
    monkeypatch.setattr(hub, "_import", lambda: (catalogue, registry))
    monkeypatch.delenv("ROMARR_ANDROID", raising=False)

    assert "could not read the installed plugin registry" in hub.plugins()["notice"]
    assert "could not read the plugin registry" in caplog.text
