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


def test_update_inventory_uses_installed_manifest_versions(monkeypatch, tmp_path):
    """Separate the installed version from its pinned ref and preserve legacy rows."""
    monkeypatch.setattr(hub, "HOME", tmp_path)
    (tmp_path / "state.json").write_text(
        '{"local":{"source":"fixture","ref":"main"},"typed":{"source":"fixture"},'
        '"flat":{"source":"fixture"},"legacy":{"source":"other"}}')
    registry = SimpleNamespace(Registry=lambda home: SimpleNamespace(installed=lambda: [
        SimpleNamespace(slug="local", manifest={"plugin": {"version": "1.2.3"}}),
        SimpleNamespace(slug="typed", manifest=SimpleNamespace(version="0.2.1")),
        SimpleNamespace(slug="flat", manifest={"version": "1.4.0"}),
        SimpleNamespace(slug="untracked", manifest={"version": "2.0.0"}),
    ]))
    monkeypatch.setattr(hub, "_import", lambda: (None, registry))
    assert hub.installed_plugin_details() == {
        "local": {"source": "fixture", "ref": "main", "commit": "", "version": "1.2.3"},
        "typed": {"source": "fixture", "ref": None, "commit": "", "version": "0.2.1"},
        "flat": {"source": "fixture", "ref": None, "commit": "", "version": "1.4.0"},
        "legacy": {"source": "other", "ref": None, "commit": ""},
    }


def test_plugin_check_deduplicates_and_keeps_last_verified_status(monkeypatch, tmp_path):
    from romarr import release_controls

    monkeypatch.setattr(hub, "HOME", tmp_path)
    installed = 'a' * 40
    first = {"source": "https://github.com/Example/plugin.git", "ref": "main", "commit": installed}
    second = {"source": "https://github.com/example/Plugin", "ref": "main", "commit": "b" * 40}
    (tmp_path / "state.json").write_text(hub._json.dumps({"one": first, "two": second}))
    calls = []

    monkeypatch.setattr(hub, "_GITHUB_TOKEN", "")
    monkeypatch.setenv("ROM_HUB_GITHUB_TOKEN", "test-hub-token")

    def github(path, *, repository, token, deadline):
        assert token == "test-hub-token"
        assert deadline > hub.time.monotonic()
        calls.append((path, repository))
        if len(calls) > 1:
            raise release_controls.GitHubMetadataError()
        return {"sha": installed}

    monkeypatch.setattr(release_controls, "_get", github)
    monkeypatch.setattr(hub, "_run_cli", lambda *args: pytest.fail("An update check must not install"))
    assert hub.check_plugin_updates()["ok"]
    first_pass = hub.installed_plugin_details()
    assert calls == [("/commits/main", "example/plugin")]
    assert first_pass["one"]["update_check"]["status"] == "current"
    assert first_pass["two"]["update_check"]["status"] == "available"
    assert hub.check_plugin_updates()["ok"]
    second_pass = hub.installed_plugin_details()
    assert len(calls) == 2
    assert second_pass["one"]["update_check"] == {
        **first_pass["one"]["update_check"], "status": "failed",
    }
    assert second_pass["two"]["update_check"]["last_success_status"] == "available"
    (tmp_path / "state.json").write_text(hub._json.dumps({"one": {**first, "ref": "next"}}))
    assert "update_check" not in hub.installed_plugin_details()["one"]


def test_plugin_metadata_does_not_probe_unrecognized_hosts(monkeypatch, tmp_path):
    from romarr import release_controls

    monkeypatch.setattr(hub, "HOME", tmp_path)
    (tmp_path / "state.json").write_text(hub._json.dumps({
        "private": {"source": "https://github.com.example.invalid/owner/repo", "commit": "a" * 40},
    }))
    monkeypatch.setattr(release_controls, "_get", lambda *args, **kwargs: pytest.fail("Unexpected fetch"))
    monkeypatch.setattr(hub, "_verify_forge_plugin_revision",
                        lambda *args, **kwargs: pytest.fail("Unexpected forge fetch"))
    assert hub.check_plugin_updates()["ok"]
    assert hub.installed_plugin_details()["private"]["update_check"]["status"] == "unavailable"


def test_plugin_check_compares_forge_revision_without_installing(monkeypatch, tmp_path):
    """Check direct and catalogue forge sources once and preserve verified results on failure."""
    from types import SimpleNamespace
    import requests
    from romarr import release_controls

    monkeypatch.setattr(hub, "HOME", tmp_path)
    source = "https://git.romarr.app/romarr/rom-hub-if-archive"
    ref = "v0.2.1"
    revision = "a" * 40
    (tmp_path / "state.json").write_text(hub._json.dumps({
        "one": {"source": source, "ref": ref, "commit": revision},
        "two": {"source": "catalog-slug", "commit": "b" * 40},
    }))
    entry = SimpleNamespace(slug="catalog-slug", install=source + ".git", ref=ref)
    sources = SimpleNamespace(load_all=lambda home: SimpleNamespace(entries=[entry]))
    monkeypatch.setattr(hub, "_import", lambda: (sources, None))
    monkeypatch.setattr(hub, "_installed_slugs", lambda registry: {})
    monkeypatch.setattr(hub, "_run_cli", lambda *args: pytest.fail("Unexpected install"))
    monkeypatch.setattr(release_controls, "_get", lambda *args, **kwargs: pytest.fail("Unexpected GitHub fetch"))
    calls = []

    def get(session, url, *, params, timeout, headers, stream, allow_redirects):
        """Capture the request and simulate a forge redirect on the second check."""
        from io import BytesIO

        assert not session.trust_env
        assert not allow_redirects and stream
        assert headers == {"Accept-Encoding": "identity"}
        assert 0 < timeout <= 45
        calls.append((url, params))
        response = requests.Response()
        response.status_code = 200 if len(calls) == 1 else 302
        class RawBody(BytesIO):
            """Expose the response's partial-read interface."""

            def read1(self, size, *, decode_content=False):
                """Return up to size response bytes."""
                return super().read1(size)

        response.raw = RawBody(hub._json.dumps([{"sha": revision}]).encode())
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    assert hub.check_plugin_updates()["ok"]
    checks = hub.installed_plugin_details()
    assert checks["one"]["update_check"]["status"] == "current"
    assert checks["two"]["update_check"]["status"] == "available"
    assert calls == [("https://git.romarr.app/api/v1/repos/romarr/rom-hub-if-archive/commits",
                      {"limit": 1, "sha": ref})]

    assert hub.check_plugin_updates()["ok"]
    assert len(calls) == 2
    failed = hub.installed_plugin_details()["one"]["update_check"]
    assert failed == {**checks["one"]["update_check"], "status": "failed"}


@pytest.mark.parametrize("published", [None, "not-a-date", "2026-11-22T16:42:34Z"])
def test_installed_plugin_dates_only_use_the_manifest(monkeypatch, tmp_path, published):
    """Rendering installed metadata does not run a process on the plugin checkout."""
    import subprocess

    revision = "a" * 40
    (tmp_path / "plugins" / "example" / ".git").mkdir(parents=True)
    (tmp_path / "state.json").write_text(hub._json.dumps({
        "example": {"source": "fixture", "commit": revision},
    }))
    manifest = {"plugin": {"version": "1.2.3", "published_at": published}}
    registry = SimpleNamespace(Registry=lambda home: SimpleNamespace(installed=lambda: [
        SimpleNamespace(slug="example", manifest=manifest),
    ]))
    monkeypatch.setattr(hub, "HOME", tmp_path)
    monkeypatch.setattr(hub, "_import", lambda: (None, registry))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs:
                        pytest.fail("Installed metadata must not run a subprocess"))

    expected = {"source": "fixture", "ref": None, "commit": revision, "version": "1.2.3"}
    if published == "2026-11-22T16:42:34Z":
        expected["published_at"] = published
    assert hub.installed_plugin_details() == {"example": expected}


@pytest.mark.parametrize("raw,ok", [(None, True), ("{}", True), ("[]", False), ("{", False)])
def test_update_check_distinguishes_missing_inventory_from_read_failure(monkeypatch, tmp_path, raw, ok):
    monkeypatch.setattr(hub, "HOME", tmp_path)
    if raw is not None:
        (tmp_path / "state.json").write_text(raw, encoding="utf-8")
    result = hub.check_plugin_updates()
    assert result["ok"] is ok
    assert result["message"] == ("No installed plugins." if ok else "Couldn’t read the installed plugin registry.")


def test_update_inventory_keeps_sources_if_manifest_inspection_fails(monkeypatch):
    sources = {"plugin": {"source": "fixture", "ref": "main", "commit": "a" * 40}}
    monkeypatch.setattr(hub, "plugin_sources", lambda: sources)
    monkeypatch.setattr(hub, "_import", lambda: (None, object()))

    def denied(_registry):
        raise OSError("cannot read manifests")

    monkeypatch.setattr(hub, "_installed_slugs", denied)
    assert hub.installed_plugin_details() == sources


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
