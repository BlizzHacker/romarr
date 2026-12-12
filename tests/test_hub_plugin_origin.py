"""The Plugins page says where each plugin comes from, with or without a runtime."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from romarr import hub


def test_manual_install_and_update_share_the_plugin_guard(monkeypatch):
    """A manual install and a plugin update cannot both reach the registry."""
    calls = []

    def install(*args):
        calls.append(args)
        assert hub.update_plugins()["busy"] is True
        return {"ok": True}

    monkeypatch.setattr(hub, "_run_cli", install)
    with hub.plugin_update_guard() as acquired:
        assert acquired
        assert hub.install("fixture")["busy"] is True
        assert not calls

    assert hub.install("fixture")["ok"] is True
    assert calls == [("plugin", "install", "fixture")]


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


def test_without_the_host_the_official_catalogue_is_read_only(monkeypatch):
    """An install with no ROM Hub (Homebrew, a bare source install) can still browse."""
    def missing():
        raise ImportError("No module named 'rom_hub'")
    monkeypatch.setattr(hub, "_import", missing)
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


@pytest.mark.parametrize(("reason", "status"), [("lookup_failed", "failed"),
                                             ("deadline_exceeded", "unavailable")])
def test_plugin_check_deduplicates_and_keeps_last_verified_status(monkeypatch, tmp_path, reason, status):
    """A failed or expired lookup keeps the last verified status and clears the offer."""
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
            raise release_controls.GitHubMetadataError(reason)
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
        **first_pass["one"]["update_check"], "status": status,
    }
    assert second_pass["two"]["update_check"]["last_success_status"] == "available"
    assert "offered_revision" not in hub._plugin_check_results()["two"]
    (tmp_path / "state.json").write_text(hub._json.dumps({"one": {**first, "ref": "next"}}))
    assert "update_check" not in hub.installed_plugin_details()["one"]


def test_plugin_check_shares_deadline_without_serializing_sources(monkeypatch, tmp_path, caplog):
    from threading import Event
    from romarr.github_metadata import GitHubMetadataError

    monkeypatch.setattr(hub, "HOME", tmp_path)
    names = ("homebrew", "igir")
    sources = {
        slug: {"source": f"https://github.com:443/BlizzHacker/rom-hub-{slug}", "commit": "a" * 40, "ref": None}
        for slug in names
    }
    (tmp_path / "state.json").write_text(hub._json.dumps(sources), encoding="utf-8")
    other_source = Event()
    deadlines = []

    def verify(host, repository, ref, *, deadline):
        assert host == "git.romarr.app"
        deadlines.append(deadline)
        if repository.endswith("homebrew"):
            assert other_source.wait(3), "Independent source lookups ran in sequence"
        else:
            other_source.set()
        return "b" * 40

    def history(target, *_args, deadline):
        assert deadline == deadlines[0]
        if target[1].endswith("igir"):
            raise GitHubMetadataError("deadline_exceeded")
        return False

    monkeypatch.setattr(hub, "_verify_forge_plugin_revision", verify)
    monkeypatch.setattr(hub, "_verify_plugin_move", history)
    assert hub.check_plugin_updates()["ok"]
    assert len(deadlines) == 2 and deadlines[0] == deadlines[1]
    checks = hub._plugin_check_results()
    assert {slug: checks[slug]["status"] for slug in names} == {"homebrew": "failed", "igir": "unavailable"}
    assert "plugin check failed for 'homebrew': the replacement history or saved ref could not be verified" in caplog.text
    assert "plugin check failed for 'igir': the shared verification deadline expired" in caplog.text


def test_plugin_check_serializes_github_lookups_alongside_forge(monkeypatch, tmp_path):
    """GitHub plugin checks share one request slot while forge checks run independently."""
    from threading import Event, Lock
    from romarr import release_controls
    from romarr.github_metadata import GitHubMetadataBusy

    monkeypatch.setattr(hub, "HOME", tmp_path)
    installed = "a" * 40
    (tmp_path / "state.json").write_text(hub._json.dumps({
        slug: {"source": source, "ref": "main", "commit": installed}
        for slug, source in {
            "github-one": "https://github.com/example/one",
            "github-two": "https://github.com/example/two",
            "forge": "https://git.romarr.app/romarr/example",
        }.items()
    }), encoding="utf-8")
    github_slot = Lock()
    github_started, forge_started, contention = Event(), Event(), Event()
    deadlines = []

    def github(path, *, repository, token, deadline):
        if not github_slot.acquire(blocking=False):
            contention.set()
            raise GitHubMetadataBusy("Another GitHub metadata check is running")
        try:
            deadlines.append(deadline)
            github_started.set()
            assert forge_started.wait(3), "Forge lookup did not run alongside GitHub"
            if repository == "example/one":
                contention.wait(0.2)
            return {"sha": installed}
        finally:
            github_slot.release()

    def forge(host, repository, ref, *, deadline):
        assert github_started.wait(3), "GitHub lookup did not run alongside the forge"
        deadlines.append(deadline)
        forge_started.set()
        return installed

    monkeypatch.setattr(release_controls, "_get", github)
    monkeypatch.setattr(hub, "_verify_forge_plugin_revision", forge)
    assert hub.check_plugin_updates()["ok"]
    checks = hub._plugin_check_results()
    assert {slug: check["status"] for slug, check in checks.items()} == {
        "github-one": "current", "github-two": "current", "forge": "current",
    }
    assert len(deadlines) == 3 and len(set(deadlines)) == 1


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


@pytest.mark.parametrize("catalogue_result", ["exception", "partial", "stale", "complete"])
def test_plugin_catalogue_failure_preserves_only_matching_remote_eligibility(monkeypatch, tmp_path, catalogue_result):
    """A failed lookup is distinct from confirmation that a source is unsupported."""
    from types import SimpleNamespace

    monkeypatch.setattr(hub, "HOME", tmp_path)
    info = {"source": "legacy-slug", "ref": None, "commit": "a" * 40}
    (tmp_path / "state.json").write_text(hub._json.dumps({"known": info, "changed": info}))
    (tmp_path / "update-checks.json").write_text(hub._json.dumps({
        "known": {"installed": hub._plugin_identity(info), "status": "failed"},
        "changed": {"installed": "old-identity", "remote_source": True},
    }))

    def load_all(_home):
        if catalogue_result == "exception":
            raise OSError("catalogue offline")
        return SimpleNamespace(entries=[], complete=catalogue_result != "partial",
                               stale=[object()] if catalogue_result == "stale" else [])

    monkeypatch.setattr(hub, "_import", lambda: (SimpleNamespace(load_all=load_all), None))
    monkeypatch.setattr(hub, "_installed_slugs", lambda _registry: {})
    assert hub.check_plugin_updates()["ok"]
    inventory, catalogue_check_available = hub._remote_plugin_inventory()
    assert catalogue_check_available
    assert set(inventory) == (set() if catalogue_result == "complete" else {"known"})
    if inventory:
        assert inventory["known"]["update_check"]["status"] == "unavailable"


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
    assert hub._plugin_check_results()["two"]["offered_revision"] == revision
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


@pytest.mark.parametrize("slug,ref", [("hasheous", "v0.2.0"), ("homebrew", "v0.3.0"), ("igir", "v0.1.0")])
@pytest.mark.parametrize("outcome", ["install", "install_failed", "wrong_revision", "offline"])
def test_migrated_plugin_preserves_saved_pin(monkeypatch, tmp_path, slug, ref, outcome):
    """Check the new origin without writes, then migrate only through a successful Hub install."""
    monkeypatch.setattr(hub, "HOME", tmp_path)
    state_file = tmp_path / "state.json"
    original = f"https://github.com/BlizzHacker/rom-hub-{slug}.git/"
    replacement = f"https://git.romarr.app/romarr/rom-hub-{slug}"
    state = {slug: {"source": original, "ref": ref, "commit": "a" * 40, "enabled": False}}
    before = hub._json.dumps(state)
    state_file.write_text(before)
    requests = []
    installs = []

    def forge(host, repository, selected_ref, *, deadline):
        """Record the replacement lookup and model an unavailable or changed ref."""
        requests.append((host, repository, selected_ref))
        if outcome == "offline":
            raise ValueError("forge unavailable")
        return ("b" if outcome == "wrong_revision" else "a") * 40

    def install(*args, verified_install, original_ref):
        """Model the registry write performed by the Hub CLI after install succeeds."""
        assert verified_install == (slug, "a" * 40, "a" * 40)
        assert original_ref == ref
        installs.append(args)
        if outcome == "install_failed":
            return {"ok": False, "err": "install failed", "out": ""}
        state[slug].update(source=replacement, ref="a" * 40, romarr_original_ref=ref)
        state_file.write_text(hub._json.dumps(state))
        return {"ok": True}

    from romarr import github_metadata

    def no_branch(url, *, params, deadline):
        """A bare saved ref is checked by ancestry only; model a diverged history."""
        assert "/compare/" in url, url
        return {"total_commits": 1, "commits": [{"sha": "c" * 40}]}

    monkeypatch.setattr(github_metadata, "read_public_https_json", no_branch)
    monkeypatch.setattr(hub, "_verify_forge_plugin_revision", forge)
    monkeypatch.setattr(hub, "_verify_plugin_revision",
                        lambda *a, **kw: pytest.fail("Retired GitHub source was queried"))
    monkeypatch.setattr(hub, "_installed_slugs", lambda registry: {})
    monkeypatch.setattr(hub, "_import", lambda: (None, None))
    monkeypatch.setattr(hub, "_run_cli", install)

    assert hub.check_plugin_updates()["ok"]
    safe = outcome in ("install", "install_failed")
    expected_status = "source_moved" if safe else "failed"
    assert hub.installed_plugin_details()[slug]["update_check"]["status"] == expected_status
    assert state_file.read_text() == before and not installs
    result = hub.update_plugins()
    assert requests == [("git.romarr.app", f"romarr/rom-hub-{slug}", ref)] * 2
    assert installs == ([("plugin", "install", replacement, "--ref", "a" * 40)] if safe else [])
    assert result["ok"] is (outcome == "install")
    if outcome == "install":
        assert result["unchanged"] == [slug]
        assert result["migrated"] == {
            slug: {"source": replacement, "ref": "a" * 40, "commit": "a" * 40, "original_ref": ref},
        }
        assert hub._json.loads(state_file.read_text())[slug] == {
            "source": replacement, "ref": "a" * 40, "commit": "a" * 40,
            "enabled": False, "romarr_original_ref": ref,
        }
        assert hub.update_plugins()["unchanged"] == [slug]
        assert installs[-1] == ("plugin", "install", replacement, "--ref", "a" * 40)
    else:
        assert slug in result["failed"]
        assert state_file.read_text() == before


@pytest.mark.parametrize("ref,history", [
    (None, "forward"),
    ("refs/heads/release/next", "forward"), ("refs/heads/main", "diverged"),
    ("refs/heads/2026", "forward"), (None, "diverged"), (None, "disconnected"),
    ("refs/tags/v1.0", "forward"), ("a" * 40, "forward"),
])
def test_migrated_plugin_distinguishes_updates_from_pins(monkeypatch, tmp_path, ref, history):
    from romarr import github_metadata

    monkeypatch.setattr(hub, "HOME", tmp_path)
    original = "https://github.com/BlizzHacker/rom-hub-homebrew"
    replacement = "https://git.romarr.app/romarr/rom-hub-homebrew"
    api = "https://git.romarr.app/api/v1/repos/romarr/rom-hub-homebrew"
    installed, revision = "a" * 40, "b" * 40
    state = {"homebrew": {"source": original, "ref": ref, "commit": installed, "enabled": False}}
    state_file = tmp_path / "state.json"
    state_file.write_text(hub._json.dumps(state))
    requests, installs = [], []

    def verify(host, repository, selected_ref, *, deadline):
        assert (host, repository, selected_ref) == ("git.romarr.app", "romarr/rom-hub-homebrew", ref)
        return revision

    def read_metadata(url, *, params, deadline):
        requests.append(url)
        if url in (f"{api}/branches/main", f"{api}/branches/2026"):
            return {"name": url.rsplit("/", 1)[1], "commit": {"id": revision}}
        if url == f"{api}/branches/release%2Fnext":
            return {"name": "release/next", "commit": {"id": revision}}
        if url == f"{api}/compare/{revision}...{installed}":
            count = int(history == "diverged")
            return {"total_commits": count, "commits": [{"sha": installed}] if count else []}
        if url == f"{api}/compare/{installed}...{revision}":
            count = int(history == "forward")
            return {"total_commits": count, "commits": [{"sha": revision}] if count else []}
        pytest.fail(f"Unexpected metadata lookup: {url}")

    def install(*args, verified_install):
        assert verified_install == ("homebrew", revision, installed)
        installs.append(args)
        state["homebrew"].update(source=replacement, commit=revision)
        state_file.write_text(hub._json.dumps(state))
        return {"ok": True}

    monkeypatch.setattr(hub, "_verify_forge_plugin_revision", verify)
    monkeypatch.setattr(github_metadata, "read_public_https_json", read_metadata)
    monkeypatch.setattr(hub, "_installed_slugs", lambda registry: {})
    monkeypatch.setattr(hub, "_import", lambda: (None, None))
    monkeypatch.setattr(hub, "_run_cli", install)

    branch = ref and ref.startswith("refs/heads/")
    movable = (ref is None or branch) and history == "forward"
    assert hub.check_plugin_updates()["ok"]
    assert hub.installed_plugin_details()["homebrew"]["update_check"]["status"] == (
        "available" if movable else "failed"
    )
    assert hub._json.loads(state_file.read_text())["homebrew"]["source"] == original
    assert not installs
    result = hub.update_plugins()
    assert result["ok"] is movable
    if movable:
        expected_args = ("plugin", "install", replacement) + (("--ref", ref) if ref else ())
        assert installs == [expected_args] and result["updated"] == ["homebrew"]
        assert result["migrated"] == {"homebrew": {"source": replacement, "ref": ref, "commit": revision}}
        assert hub._json.loads(state_file.read_text())["homebrew"] == {
            "source": replacement, "ref": ref, "commit": revision, "enabled": False,
        }
    else:
        assert not installs and "homebrew" in result["failed"]
    expected_requests = []
    if branch:
        from urllib.parse import quote

        name = quote(ref.removeprefix("refs/heads/"), safe="")
        expected_requests.append(f"{api}/branches/{name}")
    if branch or ref is None:
        expected_requests.append(f"{api}/compare/{revision}...{installed}")
        if history != "diverged":
            expected_requests.append(f"{api}/compare/{installed}...{revision}")
    assert requests == expected_requests * 2


def test_migrated_plugins_get_independent_verification_deadlines(monkeypatch, tmp_path):
    monkeypatch.setattr(hub, "HOME", tmp_path)
    state_file = tmp_path / "state.json"
    state = {
        slug: {"source": f"https://github.com/BlizzHacker/rom-hub-{slug}",
               "commit": "a" * 40, "ref": "refs/heads/main"}
        for slug in ("homebrew", "igir")
    }
    state_file.write_text(hub._json.dumps(state))
    now, checked = 100, []

    def verify(host, repository, ref, *, deadline):
        if deadline <= now:
            raise ValueError("expired verification budget")
        checked.append((repository, deadline))
        return "a" * 40

    def install(command, action, source, flag, ref, *, verified_install):
        nonlocal now
        now += 60
        slug = source.rsplit("rom-hub-", 1)[1]
        assert verified_install == (slug, "a" * 40, "a" * 40)
        state[slug]["source"] = source
        state_file.write_text(hub._json.dumps(state))
        return {"ok": True}

    from types import SimpleNamespace

    monkeypatch.setattr(hub, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(hub, "_verify_forge_plugin_revision", verify)
    monkeypatch.setattr(hub, "_run_cli", install)
    result = hub.update_plugins()
    assert result["ok"] and result["unchanged"] == ["homebrew", "igir"]
    assert checked == [("romarr/rom-hub-homebrew", 145), ("romarr/rom-hub-igir", 205)]


def test_verified_plugin_install_rejects_changed_staging_before_swap(monkeypatch, tmp_path):
    """A changed ref, changed slug, or Git error cannot replace an installation."""
    import os
    import subprocess

    repository = tmp_path / "fixture"
    repository.mkdir()
    home = tmp_path / "hub"
    monkeypatch.setattr(hub, "HOME", home)
    monkeypatch.setattr(hub, "_plugin_env", lambda: {**os.environ, "ROM_HUB_HOME": str(home)})

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=ROM Hub fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=repository, stderr=subprocess.PIPE, text=True,
        ).strip()

    def commit(version):
        (repository / "manifest.toml").write_text(
            f'[plugin]\nslug = "fixture"\nname = "Fixture"\nversion = "{version}"\n'
            'rpp_version = "1"\n[capabilities]\nsearch = "plugin:Search"\n'
        )
        (repository / "plugin.py").write_text("# Test fixture\n")
        git("add", ".")
        git("commit", "-m", f"Fixture {version}")
        return git("rev-parse", "HEAD")

    git("init", "-b", "main")
    old = commit("1.0.0")
    args = ("plugin", "install", str(repository), "--ref", "main")
    initial = hub._run_cli(*args, verified_install=("fixture", old, old))
    assert initial["ok"], initial["err"]
    before = (home / "state.json").read_bytes()
    manifest = home / "plugins" / "fixture" / "manifest.toml"
    old_manifest = manifest.read_bytes()
    new = commit("2.0.0")

    rejected = (
        (("fixture", old, old), "The replacement ref changed before installation."),
        (("other-plugin", new, old), "The replacement contains a different plugin."),
        (("fixture", new, "f" * 40), "Could not verify the replacement history."),
    )
    for verification, message in rejected:
        result = hub._run_cli(*args, verified_install=verification)
        assert not result["ok"]
        assert message in result["err"]
        assert (home / "state.json").read_bytes() == before
        assert manifest.read_bytes() == old_manifest

    accepted = hub._run_cli(*args, verified_install=("fixture", new, old))
    assert accepted["ok"], accepted["err"]
    assert hub.plugin_sources()["fixture"] == {"source": str(repository), "ref": "main", "commit": new}

    pinned = hub._run_cli("plugin", "install", str(repository), "--ref", new,
                          verified_install=("fixture", new, new), original_ref="stable")
    assert pinned["ok"], pinned["err"]
    commit("3.0.0")
    assert hub.update_plugins()["unchanged"] == ["fixture"]
    assert hub.plugin_sources()["fixture"] == {
        "source": str(repository), "ref": new, "commit": new, "original_ref": "stable",
    }


def test_catalogue_source_moves_migrate_together(monkeypatch, tmp_path):
    """Check and reinstall all supported moves through the normal batch paths."""
    from pathlib import Path

    fixture = Path(__file__).with_name("fixtures") / "plugin_source_migrations.json"
    cases = hub._json.loads(fixture.read_text(encoding="utf-8"))["moves"]
    assert len(cases) == len({slug for slug, _, _ in cases}) == 60
    assert len({new for _, _, new in cases}) == 60
    monkeypatch.setattr(hub, "HOME", tmp_path)
    state_path = tmp_path / "state.json"
    commit = "a" * 40
    original = {
        slug: {"source": old, "ref": "refs/tags/v1.0.0", "commit": commit, "enabled": bool(i % 2)}
        for i, (slug, old, _) in enumerate(cases)
    }
    state_path.write_text(hub._json.dumps(original))
    pending = {new: slug for slug, _, new in cases}

    def verify(host, repository, ref, *, deadline):
        assert f"https://{host}/{repository}" in pending
        assert ref == "refs/tags/v1.0.0"
        return commit

    def install(*args, verified_install):
        assert args[:2] == ("plugin", "install") and args[3:] == ("--ref", "refs/tags/v1.0.0")
        source = args[2]
        slug = pending[source]
        assert verified_install == (slug, commit, commit)
        state = hub._json.loads(state_path.read_text())
        state[slug]["source"] = source
        state_path.write_text(hub._json.dumps(state))
        return {"ok": True}

    monkeypatch.setattr(hub, "_verify_forge_plugin_revision", verify)
    monkeypatch.setattr(hub, "_verify_plugin_revision",
                        lambda *a, **kw: pytest.fail("Retired source was queried"))
    monkeypatch.setattr(hub, "_run_cli", install)

    assert hub.check_plugin_updates()["ok"]
    checks = hub._json.loads((tmp_path / "update-checks.json").read_text())
    assert set(checks) == set(original)
    assert {slug for slug, item in checks.items() if item["status"] == "source_moved"} == set(original)
    assert hub._json.loads(state_path.read_text()) == original
    result = hub.update_plugins()
    assert result["ok"] and not result["failed"] and not result["unverified"]
    assert set(result["migrated"]) == set(original)
    migrated = hub._json.loads(state_path.read_text())
    expected = {**original, **{slug: {**original[slug], "source": new} for slug, _, new in cases}}
    assert migrated == expected


@pytest.mark.parametrize("slug,source", [
    ("unrelated", "https://github.com/BlizzHacker/rom-hub-igir"),
    ("igir", "https://github.com/example/rom-hub-igir"),
    ("igir", "https://github.com/BlizzHacker/another-repository"),
    ("igir", "https://github.com/BlizzHacker/rom-hub-igir?key=example"),
    ("igir", "https://github.com:8443/BlizzHacker/rom-hub-igir"),
    ("igir", "https://name@github.com:443/BlizzHacker/rom-hub-igir"),
    ("igir", "https://git.romarr.app/romarr/rom-hub-igir"),
])
def test_other_plugin_sources_are_not_redirected(slug, source):
    """The slug and full recorded origin must both match the migration."""
    assert hub._replacement_plugin_source(slug, source) is None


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



@pytest.mark.parametrize("ref", ["main", "v1.0"])
@pytest.mark.parametrize("history", ["forward", "diverged"])
def test_bare_ref_migrates_pinned_to_the_installed_commit(monkeypatch, tmp_path, ref, history):
    """A bare legacy ref never advances past the installed commit, and the result says so."""
    from romarr import github_metadata

    monkeypatch.setattr(hub, "HOME", tmp_path)
    original = "https://github.com/BlizzHacker/rom-hub-homebrew"
    replacement = "https://git.romarr.app/romarr/rom-hub-homebrew"
    api = "https://git.romarr.app/api/v1/repos/romarr/rom-hub-homebrew"
    installed, revision = "a" * 40, "b" * 40
    state = {"homebrew": {"source": original, "ref": ref, "commit": installed, "enabled": False}}
    state_file = tmp_path / "state.json"
    state_file.write_text(hub._json.dumps(state))
    installs = []

    def read_metadata(url, *, params, deadline):
        assert "/branches/" not in url, "a bare ref must not be read as a branch"
        if url == f"{api}/compare/{revision}...{installed}":
            count = int(history == "diverged")
            return {"total_commits": count, "commits": [{"sha": installed}] if count else []}
        if url == f"{api}/compare/{installed}...{revision}":
            return {"total_commits": 1, "commits": [{"sha": revision}]}
        pytest.fail(f"Unexpected metadata lookup: {url}")

    def install(*args, verified_install, original_ref):
        assert verified_install == ("homebrew", installed, installed)
        assert original_ref == ref
        installs.append(args)
        state["homebrew"].update(source=replacement, ref=installed, romarr_original_ref=ref)
        state_file.write_text(hub._json.dumps(state))
        return {"ok": True}

    monkeypatch.setattr(hub, "_verify_forge_plugin_revision", lambda *a, **kw: revision)
    monkeypatch.setattr(github_metadata, "read_public_https_json", read_metadata)
    monkeypatch.setattr(hub, "_installed_slugs", lambda registry: {})
    monkeypatch.setattr(hub, "_import", lambda: (None, None))
    monkeypatch.setattr(hub, "_run_cli", install)

    assert hub.check_plugin_updates()["ok"]
    status = hub.installed_plugin_details()["homebrew"]["update_check"]["status"]
    result = hub.update_plugins()
    if history == "forward":
        assert status == "source_moved"
        assert installs == [("plugin", "install", replacement, "--ref", installed)]
        assert result["ok"] and result["unchanged"] == ["homebrew"]
        assert "pinned to aaaaaaaaaaaa" in result["pinned"]["homebrew"]
        assert f"'{ref}'" in result["pinned"]["homebrew"]
        assert "fixed commit instead of a branch name: homebrew" in result["message"]
    else:
        assert status == "failed"
        assert not installs and "homebrew" in result["failed"] and "pinned" not in result



def test_a_failed_bare_ref_migration_is_not_reported_as_pinned(monkeypatch, tmp_path):
    """A pin is claimed only after the install and the inventory check succeed."""
    from romarr import github_metadata

    monkeypatch.setattr(hub, "HOME", tmp_path)
    original = "https://github.com/BlizzHacker/rom-hub-homebrew"
    api = "https://git.romarr.app/api/v1/repos/romarr/rom-hub-homebrew"
    installed, revision = "a" * 40, "b" * 40
    state = {"homebrew": {"source": original, "ref": "main", "commit": installed, "enabled": False}}
    (tmp_path / "state.json").write_text(hub._json.dumps(state))

    def read_metadata(url, *, params, deadline):
        if url == f"{api}/compare/{revision}...{installed}":
            return {"total_commits": 0, "commits": []}
        return {"total_commits": 1, "commits": [{"sha": revision}]}

    monkeypatch.setattr(hub, "_verify_forge_plugin_revision", lambda *a, **kw: revision)
    monkeypatch.setattr(github_metadata, "read_public_https_json", read_metadata)
    monkeypatch.setattr(hub, "_installed_slugs", lambda registry: {})
    monkeypatch.setattr(hub, "_import", lambda: (None, None))
    monkeypatch.setattr(hub, "_run_cli", lambda *a, **kw: {"ok": False, "err": "install failed", "out": ""})

    result = hub.update_plugins()
    assert "homebrew" in result["failed"]
    assert "pinned" not in result and "fixed commit" not in result["message"]
