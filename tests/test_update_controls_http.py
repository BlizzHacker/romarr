"""Exercise update owner controls through the actual authenticated HTTP handler."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from http.server import ThreadingHTTPServer
from itertools import product
from types import SimpleNamespace
import threading
import json
import requests
import pytest
from romarr.app import ROMarr, make_handler
from romarr import app as app_module, lxc_update, release_controls

@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr("romarr.scheduler.Scheduler.start", lambda self: None)
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "test-update-owner"})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield "http://127.0.0.1:%s" % server.server_port
    finally:
        server.shutdown(); server.server_close(); worker.join()

@pytest.mark.parametrize("method,path", [("get", "/prs"), ("get", "/releases"),
    ("post", "/pr"), ("post", "/pr/apply"), ("post", "/pr/restore"), ("get", "/pr-preview/check")])
def test_update_preview_routes_require_owner_auth(endpoint, method, path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unauthenticated request reached preview metadata or mutation")
    for name in ("list_prs", "releases", "browse_releases", "inspect_pr", "apply_pr", "restore_preview", "preview_revision"):
        monkeypatch.setattr(release_controls, name, unexpected)
    response = getattr(requests, method)(endpoint + "/api/v1/update" + path, json={}, timeout=5)
    assert response.status_code == 401


@pytest.mark.parametrize("ref_kind,pull_state,revision,expected", [
    ("head", "open", "a" * 40, "current"),
    ("head", "open", "b" * 40, "available"),
    ("head", "closed", None, "unavailable"),
    ("merge", "open", "a" * 40, "current"),
    ("merge", "open", "b" * 40, "available"),
    ("merge", "open", None, "unavailable"),
    ("merge", "pending", None, "unavailable"),
])
def test_preview_check_reports_the_installed_pull_request(endpoint, monkeypatch, tmp_path, ref_kind, pull_state, revision, expected):
    """Compare preview provenance without invoking the official release check."""
    monkeypatch.setattr(app_module, "get_build_info", lambda _: {
        "type": "development", "source_ref": f"refs/pull/42/{ref_kind}",
        "source_repository": "Example/romarr", "source_revision": "a" * 40,
    })

    deadlines = []

    def preview_revision(repository, number, kind, *, deadline):
        assert (repository, number, kind) == ("Example/romarr", 42, ref_kind)
        deadlines.append(deadline)
        return pull_state, revision

    monkeypatch.setattr(release_controls, "preview_revision", preview_revision)
    def preview_commit_time(repository, revision, *, deadline):
        assert repository == "Example/romarr" and revision in ("a" * 40, "b" * 40)
        assert deadlines == [deadline]
        return "2026-12-04T17:00:00Z" if revision.startswith("b") else "2026-12-04T15:00:00Z"

    monkeypatch.setattr(release_controls, "preview_commit_time", preview_commit_time)
    response = requests.get(endpoint + "/api/v1/update/pr-preview/check",
                            headers={"X-Api-Key": "test-update-owner"}, timeout=5)
    assert response.status_code == 200
    assert response.json()["state"] == expected
    if expected == "available":
        assert response.json()["latest_revision"] == "b" * 40
        assert response.json()["latest_date"] == "2026-12-04"
    else:
        assert "latest_revision" not in response.json()

    headers = {"X-Api-Key": "test-update-owner"}
    status_url = endpoint + "/api/v1/update"
    saved = response.json()
    assert saved["checked_at"]
    assert requests.get(status_url, headers=headers, timeout=5).json()["preview_check"] == saved
    disk = json.loads((tmp_path / "state.json").read_text())
    assert disk["settings"]["_preview_check"]["result"] == saved

    monkeypatch.setattr(release_controls, "preview_revision", lambda *args, **kwargs: ("closed", None))
    closed = requests.get(status_url + "/pr-preview/check", headers=headers, timeout=5).json()
    assert closed["state"] == "unavailable" and "latest_revision" not in closed
    assert closed.get("installed_at") == saved.get("installed_at")
    assert requests.get(status_url, headers=headers, timeout=5).json()["preview_check"] == closed

    other_build = {**app_module.get_build_info(""), "source_revision": "c" * 40}
    monkeypatch.setattr(app_module, "get_build_info", lambda _: other_build)
    assert requests.get(status_url, headers=headers, timeout=5).json()["preview_check"] is None


def test_late_preview_check_does_not_replace_newer_result(endpoint, monkeypatch):
    """Keep the newer PR observation when an older check is waiting on a date."""
    monkeypatch.setattr(app_module, "get_build_info", lambda _: {
        "type": "development", "source_ref": "refs/pull/42/head",
        "source_repository": "Example/romarr", "source_revision": "a" * 40,
        "source_committed_at": "2026-12-04T15:00:00Z",
    })
    older_check_waiting = threading.Event()
    release_older_check = threading.Event()

    def preview_commit_time(*args, **kwargs):
        older_check_waiting.set()
        assert release_older_check.wait(timeout=5)
        return "2026-12-04T17:00:00Z"

    monkeypatch.setattr(release_controls, "preview_revision", lambda *args, **kwargs: ("open", "b" * 40))
    monkeypatch.setattr(release_controls, "preview_commit_time", preview_commit_time)
    headers = {"X-Api-Key": "test-update-owner"}
    status_url = endpoint + "/api/v1/update"

    def check_preview():
        response = requests.get(status_url + "/pr-preview/check", headers=headers, timeout=8)
        response.raise_for_status()
        return response.json()

    with ThreadPoolExecutor(max_workers=1) as executor:
        older = executor.submit(check_preview)
        try:
            assert older_check_waiting.wait(timeout=5)
            monkeypatch.setattr(release_controls, "preview_revision", lambda *args, **kwargs: ("closed", None))
            newer = check_preview()
            assert newer["state"] == "unavailable"
        finally:
            release_older_check.set()
        assert older.result(timeout=8) == newer
    assert requests.get(status_url, headers=headers, timeout=5).json()["preview_check"] == newer


def test_lxc_offer_uses_the_release_from_the_current_check(endpoint, monkeypatch):
    monkeypatch.setattr(lxc_update, "supported", lambda _: True)
    monkeypatch.setattr(lxc_update, "reserved", lambda: False)
    monkeypatch.setattr(ROMarr, "_update_check_from_settings", lambda *args, **kwargs: {
        "state": "available", "last_success_id": "current", "channel_managed": True,
        "channel": "stable", "latest_version": "1.23.0", "apply_check_consumed": False,
    })
    monkeypatch.setattr(release_controls, "releases", lambda _: [
        {"stage": "stable", "tag": "v1.24.0"},
    ])
    metadata = {
        "/releases/tags/v1.23.0": {"tag_name": "v1.23.0", "draft": False, "prerelease": False,
                                  "published_at": "2026-12-06T15:00:00Z"},
        "/commits/refs/tags/v1.23.0": {"sha": "a" * 40},
        "/commits/refs/tags/v1.24.0": {"sha": "b" * 40},
    }
    monkeypatch.setattr(release_controls, "_get", metadata.__getitem__)
    url = endpoint + "/api/v1/update/lxc/check"
    headers = {"X-Api-Key": "test-update-owner"}
    stale = requests.post(url, headers=headers, json={"channel": "stable", "check_id": "stale"}, timeout=5)
    assert stale.status_code == 409
    offer = requests.post(url, headers=headers, json={"channel": "stable", "check_id": "current"}, timeout=5)
    assert offer.status_code == 200
    assert (offer.json()["tag"], offer.json()["revision"], offer.json()["date"]) == (
        "v1.23.0", "a" * 40, "2026-12-06",
    )
    switch = requests.post(url, headers=headers, json={"channel": "stable"}, timeout=5)
    assert switch.status_code == 200 and switch.json()["tag"] == "v1.24.0"


@pytest.mark.parametrize("channel,tag,expected", [
    ("stable", "v1.21.0", "v1.21.0 is available."),
    ("alpha", "v1.21.0", "New build available."),
    ("nightly", "", "New build available."),
    ("beta", None, "No Beta build is available."),
    ("stable", "rate-limited", "Update check failed"),
])
def test_official_update_check_on_preview_reports_the_selected_channel(endpoint, monkeypatch, channel, tag, expected):
    """A manual preview check looks up the saved channel without allowing an update."""
    def github_metadata(path):
        if tag == "rate-limited":
            raise release_controls.GitHubMetadataError()
        if channel == "nightly":
            assert path == "/commits/main"
            return {"sha": "b" * 40}
        assert path == "/releases?per_page=60&page=1"
        return [{"tag_name": tag}] if tag else []

    monkeypatch.setattr(release_controls, "_get", github_metadata)
    monkeypatch.setattr(app_module, "get_build_info", lambda _: {
        "type": "development", "source_ref": "refs/pull/42/head",
        "source_repository": "Example/romarr", "source_revision": "a" * 40,
    })
    headers = {"X-Api-Key": "test-update-owner"}
    saved = requests.put(endpoint + "/api/v1/config", headers=headers,
                         json={"update_channel": channel}, timeout=5)
    assert saved.status_code == 200
    reply = requests.post(endpoint + "/api/v1/command", headers=headers,
                          json={"name": "UpdateCheck", "request_id": "c" * 32}, timeout=5)
    assert reply.status_code == 200
    result = reply.json()
    assert result["ok"] is (tag != "rate-limited")
    assert result["reason"] == "pull_request_preview"
    assert result["message"] == expected and result["update_available"] is False
    view = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
    assert view["build"]["source_revision"] == "a" * 40
    status = view["check_status"]
    assert status["state"] == "unknown" and status["reason"] == "pull_request_preview"
    assert status["channel"] == channel and status["last_attempt_at"]


def test_authenticated_catalogue_and_invalid_apply_are_bounded(endpoint, monkeypatch):
    headers = {"X-Api-Key": "test-update-owner"}
    monkeypatch.setattr(release_controls, "list_prs", lambda page: {
        "items": [{"number": 200 + page, "title": "Preview"}], "next_page": page + 1})
    url = endpoint + "/api/v1/update/prs"
    response = requests.get(url, headers=headers, timeout=5)
    assert response.status_code == 200 and response.json()["items"][0]["number"] == 201
    response = requests.get(url, params={"page": "2"}, headers=headers, timeout=5)
    assert response.status_code == 200 and response.json()["items"][0]["number"] == 202
    assert response.json()["next_page"] == 3
    response = requests.get(url, params={"page": "0"}, headers=headers, timeout=5)
    assert response.status_code == 400
    for path, body in [("/pr", {"number": "201;echo no"}), ("/pr", []),
                       ("/pr/apply", {}), ("/pr/restore", {"confirm": False})]:
        response = requests.post(endpoint + "/api/v1/update" + path, headers=headers, json=body, timeout=5)
        assert response.status_code == 400 and response.json()["error"]
    response = requests.get(endpoint + "/api/v1/update/releases?channel=unknown", headers=headers, timeout=5)
    assert response.status_code == 400


def test_authenticated_release_requests_share_the_catalogue_across_channels(endpoint, monkeypatch):
    monkeypatch.setattr(release_controls, "_catalogue", None)
    monkeypatch.setattr(release_controls, "_catalogue_retry_at", 0.0)
    monkeypatch.setattr(release_controls, "_catalogue_retry_seconds", 60)
    reads = []

    def catalog(channel):
        reads.append(channel)
        return [{"tag": "v1.21.0-beta.1", "stage": "beta"}, {"tag": "v1.20.0", "stage": "stable"}]

    monkeypatch.setattr(release_controls, "releases", catalog)
    headers = {"X-Api-Key": "test-update-owner"}
    for channel, count in [("alpha", 2), ("stable", 1), ("beta", 2), ("stable", 1)]:
        response = requests.get(endpoint + "/api/v1/update/releases", params={"channel": channel},
                                headers=headers, timeout=5)
        assert response.status_code == 200
        assert len(response.json()["items"]) == count
        assert response.json()["stale"] is False
    assert reads == ["alpha"]
    _, rows = release_controls._catalogue
    monkeypatch.setattr(release_controls, "_catalogue", (0.0, rows))
    monkeypatch.setattr(release_controls, "time", SimpleNamespace(monotonic=lambda: 301))
    monkeypatch.setattr(release_controls, "_catalogue_retry_at", 302.0)
    response = requests.get(endpoint + "/api/v1/update/releases", headers=headers, timeout=5)
    assert response.json() == {"items": [rows[1]], "stale": True}


def test_all_channel_choices_persist_through_real_settings_api(endpoint, monkeypatch):
    """Exercise saved channels on a build without a managed channel."""
    monkeypatch.setattr(ROMarr, "_installed_update_channel", lambda self: None)
    headers = {"X-Api-Key": "test-update-owner"}
    for channel in ("stable", "rc", "beta", "alpha", "nightly"):
        response = requests.put(endpoint + "/api/v1/config", headers=headers,
                                json={"update_channel": channel}, timeout=5)
        assert response.status_code == 200
        current = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5)
        assert current.status_code == 200
        assert current.json()["settings"]["update_channel"] == channel


def test_installed_channel_cannot_be_overridden_via_general_settings(endpoint, monkeypatch):
    """Keep other preferences editable while the installed channel is authoritative."""
    monkeypatch.setattr(ROMarr, "_installed_update_channel", lambda self: "stable")
    headers = {"X-Api-Key": "test-update-owner"}
    saved = requests.put(endpoint + "/api/v1/config", headers=headers, timeout=5,
                         json={"update_channel": "nightly", "update_check": False})
    assert saved.status_code == 200
    assert saved.json()["update_channel"] == "stable"
    assert saved.json()["update_channel_managed"]
    assert saved.json()["update_check"] is False
    updated = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
    assert updated["settings"]["update_channel"] == updated["check_status"]["channel"] == "stable"


def test_apply_command_passes_the_displayed_target_to_the_service(endpoint, monkeypatch):
    """The browser's optional expectation reaches the actual ApplyUpdate route."""
    captured = []
    monkeypatch.setattr(ROMarr, "apply_update",
                        lambda self, **kwargs: captured.append(kwargs) or {"ok": True})
    url = endpoint + "/api/v1/command"
    headers = {"X-Api-Key": "test-update-owner"}
    target = {"channel": "beta", "candidate": "1.9.0-beta.1", "check_id": "fixture"}
    assert requests.post(url, headers=headers, timeout=5,
                         json={"name": "ApplyUpdate", "target": target}).json()["ok"]
    assert requests.post(url, headers=headers, timeout=5,
                         json={"name": "ApplyUpdate", "target": None}).status_code == 400
    assert requests.post(url, headers=headers, timeout=5,
                         json={"name": "ApplyUpdate", "target": {**target, "check_id": None}}).status_code == 400
    assert requests.post(url, headers=headers, timeout=5,
                         json={"name": "ApplyUpdate"}).json()["ok"]
    assert captured == [{"displayed_target": target}, {}]


def test_update_check_command_accepts_only_a_well_formed_correlation_id(endpoint, monkeypatch, tmp_path):
    """Keep old command clients working and pass a new identifier to the checker."""
    captured = []
    check_update = ROMarr.check_update

    def capture(service, **kwargs):
        if service.store.path != tmp_path / "state.json":
            return check_update(service, **kwargs)
        captured.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(ROMarr, "check_update", capture)
    url = endpoint + "/api/v1/command"
    headers = {"X-Api-Key": "test-update-owner"}
    request_id = "a" * 32
    for value, status in [(request_id, 200), ("wrong-shape", 400), (None, 400)]:
        response = requests.post(url, headers=headers, timeout=5,
                                 json={"name": "UpdateCheck", "request_id": value})
        assert response.status_code == status
    assert requests.post(url, headers=headers, timeout=5, json={"name": "UpdateCheck"}).json()["ok"]
    assert captured == [{"manual": True, "request_id": request_id}, {"manual": True}]


def test_plugin_update_command_keeps_receipt_in_update_status(endpoint, monkeypatch):
    from romarr import hub, selfupdate

    result = {"ok": True, "updated": [], "unchanged": ["homebrew"]}
    monkeypatch.setattr(hub, "_plugin_update_receipts", {})
    monkeypatch.setattr(hub, "_PLUGIN_RECEIPT_LIMIT", 2)
    monkeypatch.setattr(lxc_update, "supported", lambda _path: False)
    monkeypatch.setattr(selfupdate, "worker_reserved", lambda _env: False)
    monkeypatch.setattr(hub, "_update_plugins", lambda: result)
    url = endpoint + "/api/v1/command"
    headers = {"X-Api-Key": "test-update-owner"}
    request_id = "b" * 32
    response = requests.post(url, headers=headers, timeout=5,
                             json={"name": "PluginUpdate", "request_id": "invalid"})
    assert response.status_code == 400
    response = requests.post(url, headers=headers, timeout=5,
                             json={"name": "PluginUpdate", "request_id": request_id})
    assert response.json() == result
    status = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
    assert status["plugin_update_result"] == {"request_id": request_id, "result": result}
    assert status["plugin_update_receipts"] == {request_id: status["plugin_update_result"]}
    second_id, third_id = "c" * 32, "d" * 32
    requests.post(url, headers=headers, timeout=5,
                  json={"name": "PluginUpdate", "request_id": second_id}).raise_for_status()
    assert hub.update_plugins() == result
    status = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
    assert set(status["plugin_update_receipts"]) == {request_id, second_id}
    requests.post(url, headers=headers, timeout=5,
                  json={"name": "PluginUpdate", "request_id": third_id}).raise_for_status()
    status = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
    assert set(status["plugin_update_receipts"]) == {second_id, third_id}
    assert status["plugin_update_pending"] is False


def test_verified_plugin_update_skips_plugins_without_matching_offers(endpoint, monkeypatch, tmp_path):
    """The Update page command applies only selected, still-verified plugin offers."""
    from romarr import hub, selfupdate

    monkeypatch.setattr(hub, "HOME", tmp_path)
    monkeypatch.setattr(lxc_update, "supported", lambda _path: False)
    monkeypatch.setattr(selfupdate, "worker_reserved", lambda _env: False)
    sources = {name: {"source": f"https://github.com/example/{name}", "ref": None, "commit": "a" * 40}
               for name in ("ready", "failed", "stale")}
    (tmp_path / "state.json").write_text(hub._json.dumps(sources))
    (tmp_path / "update-checks.json").write_text(hub._json.dumps({
        name: {"installed": hub._plugin_identity(info) if name != "stale" else "old-identity",
               "status": "failed" if name == "failed" else "available",
               "last_success": 1, "last_success_status": "available", "offered_revision": "b" * 40}
        for name, info in sources.items()
    }))
    calls = []

    def install(*args, verified_install):
        calls.append((args, verified_install))
        return {"ok": True}

    monkeypatch.setattr(hub, "_run_cli", install)
    url = endpoint + "/api/v1/command"
    headers = {"X-Api-Key": "test-update-owner"}
    for selection in (["ready", "failed"], ["ready", "stale"]):
        target = dict.fromkeys(selection, "b" * 40)
        response = requests.post(url, headers=headers, timeout=5, json={
            "name": "ApplyPluginUpdates", "request_id": "a" * 32, "target": target,
        })
        response.raise_for_status()
        rejected = response.json()
        assert rejected == {
            "ok": False,
            "offer_rejected": True,
            "updated": [],
            "failed": {selection[-1]: "The verified update offer changed. Check again."},
            "message": "The verified update offers changed. Check again.",
        }
    assert not calls

    # The page has revision B while a later check replaces it with C.
    check_path = tmp_path / "update-checks.json"
    checks = hub._json.loads(check_path.read_text())
    checks["ready"]["offered_revision"] = "c" * 40
    check_path.write_text(hub._json.dumps(checks))
    url_status = endpoint + "/api/v1/update"
    current = requests.get(url_status, headers=headers, timeout=5).json()
    assert current["plugins"]["ready"]["update_check"]["offered_revision"] == "c" * 40
    stale = requests.post(url, headers=headers, timeout=5, json={
        "name": "ApplyPluginUpdates", "request_id": "b" * 32, "target": {"ready": "b" * 40},
    })
    assert stale.status_code == 200
    assert not stale.json()["ok"]
    assert not calls
    applied = requests.post(url, headers=headers, timeout=5, json={
        "name": "ApplyPluginUpdates", "request_id": "c" * 32, "target": {"ready": "c" * 40},
    })
    assert applied.status_code == 200 and applied.json()["ok"]
    assert calls == [(("plugin", "install", "https://github.com/example/ready"),
                      ("ready", "c" * 40, "c" * 40))]


@pytest.mark.parametrize(("runtime_available", "confined", "supported"), [
    (False, True, False), (True, False, False), (True, True, True),
])
def test_update_status_reports_plugin_installer_capability(
        endpoint, monkeypatch, runtime_available, confined, supported):
    """Expose whether the runtime can install plugins under its confinement policy."""
    from romarr import hub

    monkeypatch.setattr(hub, "available", lambda: runtime_available)
    monkeypatch.setattr(hub, "_confinement_possible", lambda: True)
    monkeypatch.setattr(hub, "sandbox_state", lambda: (confined, "fixture"))
    monkeypatch.delenv("ROMARR_ALLOW_UNSANDBOXED_PLUGINS", raising=False)
    response = requests.get(endpoint + "/api/v1/update",
                            headers={"X-Api-Key": "test-update-owner"}, timeout=5)
    response.raise_for_status()
    assert response.json()["plugin_update_supported"] is supported


def test_update_status_lists_only_supported_remote_plugins(endpoint, monkeypatch):
    """Keep remote failures and known moves visible without listing local installs."""
    from romarr import hub

    def plugin(source, status):
        return {"source": source, "ref": None, "commit": "a" * 40,
                "update_check": {"status": status}}

    installed = {
        "remote": plugin("https://git.romarr.app/romarr/example", "failed"),
        "igir": plugin("https://github.com:443/BlizzHacker/rom-hub-igir", "unavailable"),
        "local": plugin("/config/rom-hub/bundled-sources/local", "unavailable"),
        "unknown": plugin("https://example.invalid/owner/plugin", "unavailable"),
        "catalogue": plugin("legacy-catalogue-slug", "unavailable"),
        "stale": plugin("changed-catalogue-slug", "failed"),
    }
    saved_checks = {
        "catalogue": {"installed": hub._plugin_identity(installed["catalogue"]), "remote_source": True},
        "stale": {"installed": "old-identity", "remote_source": True},
    }
    monkeypatch.setattr(hub, "installed_plugin_details", lambda: installed)
    monkeypatch.setattr(hub, "_plugin_check_results", lambda: saved_checks)

    for _ in range(2):
        response = requests.get(endpoint + "/api/v1/update",
                                headers={"X-Api-Key": "test-update-owner"}, timeout=5)
        response.raise_for_status()
        assert response.json()["plugins"] == {
            key: installed[key] for key in ("remote", "igir", "catalogue")
        }
    assert "local" in installed

    # A catalogue-only install with no verified source yet can still run Check Now.
    monkeypatch.setattr(hub, "installed_plugin_details", lambda: {"catalogue": installed["catalogue"]})
    monkeypatch.setattr(hub, "_plugin_check_results", lambda: {})
    response = requests.get(endpoint + "/api/v1/update",
                            headers={"X-Api-Key": "test-update-owner"}, timeout=5)
    assert response.status_code == 200
    assert response.json()["plugins"] == {}
    assert response.json()["plugin_catalogue_check_available"] is True


@pytest.mark.parametrize("request_id", ["e" * 32, None], ids=["manual", "scheduled"])
def test_update_status_detects_plugin_batch_completed_during_inventory(endpoint, monkeypatch, request_id):
    """A poll that overlaps a whole batch must retain its receipt and require a fresh inventory read."""
    from romarr import hub

    result = {"ok": True, "updated": ["homebrew"], "failed": {}}
    source = {"source": "https://git.romarr.app/romarr/rom-hub-homebrew", "ref": None}
    old_inventory = {"homebrew": {**source, "commit": "a" * 40}}
    new_inventory = {"homebrew": {**source, "commit": "b" * 40}}
    inventories = iter([old_inventory, new_inventory])

    def read_inventory():
        inventory = next(inventories)
        if inventory is old_inventory:
            assert hub.update_plugins(request_id=request_id) == result
            assert not hub.plugin_update_pending()
        return inventory

    monkeypatch.setattr(hub, "_plugin_update_receipts", {})
    monkeypatch.setattr(hub, "_update_plugins", lambda: result)
    monkeypatch.setattr(hub, "installed_plugin_details", read_inventory)
    url = endpoint + "/api/v1/update"
    headers = {"X-Api-Key": "test-update-owner"}
    receipt = {"request_id": request_id, "result": result} if request_id else None

    response = requests.get(url, headers=headers, timeout=5)
    response.raise_for_status()
    status = response.json()
    assert status["plugin_update_pending"] is True
    assert status["plugin_update_result"] == receipt
    assert status["plugins"] == old_inventory

    response = requests.get(url, headers=headers, timeout=5)
    response.raise_for_status()
    status = response.json()
    assert status["plugin_update_pending"] is False
    assert status["plugin_update_result"] == receipt
    assert status["plugin_update_receipts"] == ({request_id: receipt} if request_id else {})
    assert status["plugins"] == new_inventory


@pytest.mark.parametrize(("daily_checks", "auto_apply", "auto_plugins"), list(product([True, False], repeat=3)))
def test_update_summary_reads_preferences_saved_by_general(
        endpoint, daily_checks, auto_apply, auto_plugins, monkeypatch):
    """The existing settings route feeds the Update summary without a second store."""
    monkeypatch.setattr(ROMarr, "_installed_update_channel", lambda self: None)
    headers = {"X-Api-Key": "test-update-owner"}
    settings = {
        "update_check": daily_checks,
        "auto_update": auto_apply,
        "auto_update_plugins": auto_plugins,
        "update_channel": "rc",
    }
    saved = requests.put(endpoint + "/api/v1/config", headers=headers,
                         json=settings, timeout=5)
    assert saved.status_code == 200
    update = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5)
    assert update.status_code == 200
    summary = update.json()["settings"]
    assert {key: summary[key] for key in settings} == settings
    assert summary["auto_update_effective"] is False


@pytest.mark.parametrize("key", ["update_check", "auto_update", "auto_update_plugins"])
def test_update_flags_require_json_booleans_in_config_and_restore(endpoint, key, unmanaged_update_channel):
    headers = {"X-Api-Key": "test-update-owner"}
    settings = {"update_check": False, "auto_update": False, "auto_update_plugins": False}
    assert requests.put(endpoint + "/api/v1/config", headers=headers, json=settings, timeout=5).ok
    invalid = {**settings, key: "false", "update_channel": "nightly"}
    saved = requests.put(endpoint + "/api/v1/config", headers=headers, json=invalid, timeout=5)
    restored = requests.post(endpoint + "/api/v1/restore", headers=headers, timeout=5,
                             json={"kind": "romarr-backup", "settings": invalid})
    assert saved.status_code == restored.status_code == 400
    assert saved.json()["error"] == restored.json()["error"] == f"{key} must be true or false"
    summary = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()["settings"]
    assert {name: summary[name] for name in settings} == settings
    assert summary["update_channel"] == "stable"



def test_failed_restore_keeps_the_running_and_saved_settings(endpoint, tmp_path, monkeypatch):
    import os

    headers = {"X-Api-Key": "test-update-owner"}
    state = tmp_path / "state.json"
    assert requests.put(endpoint + "/api/v1/config", headers=headers,
                        json={"update_check": False}, timeout=5).ok
    old_state = state.read_bytes()
    replace = os.replace

    def reject_state_write(source, destination):
        if destination == state:
            raise OSError("fixture write failure")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", reject_state_write)
    response = requests.post(endpoint + "/api/v1/restore", headers=headers, timeout=5,
                             json={"kind": "romarr-backup", "settings": {"update_check": True}})
    assert response.status_code == 503
    assert state.read_bytes() == old_state
    summary = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
    assert summary["settings"]["update_check"] is False


def test_restoring_old_backup_cannot_mark_a_release_available(endpoint, monkeypatch):
    monkeypatch.setattr(ROMarr, "_installed_update_channel", lambda self: None)
    monkeypatch.setattr(app_module, "VERSION", "1.8.1")
    headers = {"X-Api-Key": "test-update-owner"}
    settings = {"update_channel": "stable", "update_check": False, "auto_update": True,
                "auto_update_plugins": True, "_update_state": "available",
                "_update_checked_channel": "stable", "_update_checked_version": "1.8.1",
                "_update_last_success_id": "old-check", "_latest_version": "1.8.2"}
    response = requests.post(endpoint + "/api/v1/restore", headers=headers, timeout=5,
                             json={"kind": "romarr-backup", "settings": settings})
    assert response.ok
    summary = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
    assert summary["settings"]["auto_update"] and summary["settings"]["auto_update_plugins"]
    assert not summary["settings"]["auto_update_effective"]
    assert summary["check_status"]["state"] == "never_checked"
    assert not summary["check_status"]["last_success_id"]
    assert not summary["update_available"]


def test_pending_preview_is_visible_before_worker_reservation(endpoint, monkeypatch):
    """A pending preview is visible even before the detached worker starts."""
    entered = threading.Event()
    finish = threading.Event()
    completion = []

    def apply(_service, _body):
        entered.set()
        assert finish.wait(5)
        return {"ok": False, "error": "Preview validation did not pass"}

    monkeypatch.setattr(release_controls, "apply_pr", apply)
    headers = {"X-Api-Key": "test-update-owner"}

    initial = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()

    def post():
        completion.append(requests.post(endpoint + "/api/v1/update/pr/apply",
                                        headers={**headers, "X-Romarr-Preview-Request": "a" * 32,
                                                 "X-Romarr-Preview-Guard": initial["preview_request_guard"]},
                                        json={}, timeout=5))

    request = threading.Thread(target=post)
    request.start()
    try:
        assert entered.wait(5)
        status = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
        assert status["preview_request_pending"] is True
        assert status["worker_reserved"] is False
        busy = requests.post(endpoint + "/api/v1/update/pr/restore",
                             headers=headers, json={}, timeout=5).json()
        assert busy["ok"] is False and busy["busy"] is True
    finally:
        finish.set()
        request.join(6)

    assert completion[0].json()["ok"] is False
    status = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5).json()
    assert status["preview_request_pending"] is False
    assert status["last_preview_request_id"] == "a" * 32



def test_guarded_preview_requests_admit_only_one_action_per_status(endpoint, monkeypatch):
    """A retry uses the original admission guard and never launches a duplicate."""
    calls = []
    monkeypatch.setattr(release_controls, "apply_pr",
                        lambda _, body: calls.append(body) or {"ok": True})
    update = endpoint + "/api/v1/update"
    auth = {"X-Api-Key": "test-update-owner"}
    status = requests.get(update, headers=auth, timeout=5).json()
    original_guard = status["preview_request_guard"]

    def submit(request_id, guard):
        headers = {**auth, "X-ROMarr-Preview-Request": request_id,
                   "X-ROMarr-Preview-Guard": guard}
        return requests.post(update + "/pr/apply", headers=headers, json={"number": 7},
                             timeout=5).json()

    assert submit("a" * 32, original_guard)["ok"] is True
    assert "already processed" in submit("a" * 32, original_guard)["error"]
    assert "status changed" in submit("b" * 32, original_guard)["error"]
    current = requests.get(update, headers=auth, timeout=5).json()
    assert current["last_preview_request_id"] == "a" * 32
    assert current["preview_request_guard"] != original_guard
    assert submit("b" * 32, current["preview_request_guard"])["ok"] is True
    assert "status changed" in submit("a" * 32, original_guard)["error"]
    assert calls == [{"number": 7}, {"number": 7}]



def test_preview_request_id_requires_a_guard(endpoint, monkeypatch):
    """The guarded admission API rejects incomplete request metadata."""
    monkeypatch.setattr(release_controls, "apply_pr",
                        lambda *_: pytest.fail("Incomplete request must not reach preview logic"))
    response = requests.post(
        endpoint + "/api/v1/update/pr/apply",
        headers={"X-Api-Key": "test-update-owner", "X-ROMarr-Preview-Request": "a" * 32},
        json={}, timeout=5,
    )
    assert response.status_code == 400
    assert "requires a valid preview request guard" in response.json()["error"]


def test_simultaneous_preview_submissions_share_one_admission(endpoint, monkeypatch):
    """Two browser tabs submitting the same status can validate only once."""
    entered = threading.Event()
    release = threading.Event()
    start = threading.Barrier(2)
    calls = []

    def apply(_service, body):
        calls.append(body)
        entered.set()
        assert release.wait(20)
        return {"ok": True}

    monkeypatch.setattr(release_controls, "apply_pr", apply)
    auth = {"X-Api-Key": "test-update-owner"}
    update = endpoint + "/api/v1/update"
    guard = requests.get(update, headers=auth, timeout=5).json()["preview_request_guard"]

    def submit(request_id):
        start.wait(timeout=5)
        headers = {**auth, "X-Romarr-Preview-Guard": guard,
                   "X-Romarr-Preview-Request": request_id}
        return requests.post(update + "/pr/apply", headers=headers, json={"number": 7},
                             timeout=25).json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        submissions = [pool.submit(submit, request_id) for request_id in ("a" * 32, "b" * 32)]
        try:
            assert entered.wait(5)
            completed, _ = wait(submissions, timeout=4, return_when=FIRST_COMPLETED)
            assert len(completed) == 1
            rejected = completed.pop().result()
            assert rejected["ok"] is False
            assert "status changed" in rejected["error"]
        finally:
            release.set()
        assert sum(result.result()["ok"] for result in submissions) == 1
    assert calls == [{"number": 7}]


def test_update_check_transports_busy_as_successful_http(endpoint, monkeypatch):
    """Keep the current HTTP contract for Save and check's retry flow."""
    monkeypatch.setattr(ROMarr, "check_update",
                        lambda self, **kwargs: {"ok": False, "busy": True})
    result = requests.post(endpoint + "/api/v1/command",
                           headers={"X-Api-Key": "test-update-owner"},
                           json={"name": "UpdateCheck", "request_id": "a" * 32},
                           timeout=5)
    assert result.status_code == 200 and result.json()["busy"] is True

def test_lxc_check_requires_auth_and_apply_consumes_confirmed_exact_receipt(endpoint, monkeypatch):
    """A lower Stable build can replace Nightly after exactly one confirmation."""
    from romarr import app as app_module, lxc_update

    target = lxc_update.Target("stable", "v1.21.0", "a" * 40)
    started = []
    monkeypatch.setattr(lxc_update, "supported", lambda _: True)
    monkeypatch.setattr(lxc_update, "reserved", lambda: False)
    monkeypatch.setattr(app_module, "VERSION", "1.22.0")
    monkeypatch.setattr(ROMarr, "_installed_update_channel", lambda self: "nightly")
    monkeypatch.setattr(release_controls, "releases", lambda _: [
        {"stage": "stable", "tag": "v1.21.0"},
    ])

    def commit(path):
        assert path == "/commits/refs/tags/v1.21.0"
        return {"sha": target.revision}

    monkeypatch.setattr(release_controls, "_get", commit)
    monkeypatch.setattr(lxc_update, "launch", lambda target, *, attempt_id: started.append((target, attempt_id)))
    restored = "ROMarr has been restored to the previous build."
    monkeypatch.setattr(lxc_update, "last_result", lambda: (restored, started[-1][1]) if started else ("", ""))
    base = endpoint + "/api/v1/update/lxc/"
    headers = {"X-Api-Key": "test-update-owner"}
    assert requests.post(base + "check", json={"channel": "stable"}, timeout=5).status_code == 401
    actual = requests.post(base + "check", headers=headers, json={"channel": "stable"}, timeout=5)
    assert actual.status_code == 200
    result = actual.json()
    assert result["tag"] == "v1.21.0" and result["revision"] == target.revision and not started
    assert result["expires_in"] == 300
    installed = requests.get(base.removesuffix("/lxc/"), headers=headers, timeout=5).json()
    assert installed["running_version"] == "1.22.0"
    assert installed["check_status"]["channel"] == "nightly"
    confirmation = {**result, "confirm": True}
    transfers = []
    monkeypatch.setattr(ROMarr, "_p2p_state", lambda _: (transfers, set()))
    for state in ("queued", "downloading", "importing"):
        transfers[:] = [{"state": state}]
        busy = requests.post(base + "apply", headers=headers, json=confirmation, timeout=5)
        assert busy.status_code == 409 and "downloads and imports" in busy.json()["error"]
        assert not started
    transfers[:] = [{"state": "done"}]
    for wrong in ({"confirm": False}, {"revision": "b" * 40}, {"tag": "v1.22.0"},
                  {"receipt": "0" * 32}, {"channel": "beta"}):
        rejected = requests.post(base + "apply", headers=headers,
                                 json={**confirmation, **wrong}, timeout=5)
        assert rejected.status_code == 409
        assert not started
    assert requests.post(base + "apply", headers=headers, json=confirmation, timeout=5).status_code == 200
    assert started == [(target, result["receipt"])]
    update = requests.get(base.removesuffix("/lxc/"), headers=headers, timeout=5).json()
    assert update["lxc_update_result"] == restored and update["lxc_update_attempt"] == result["receipt"]
    assert requests.post(base + "apply", headers=headers, json=confirmation, timeout=5).status_code == 409
    assert started == [(target, result["receipt"])]


@pytest.mark.parametrize("reservation", [True, None, False])
def test_friend_transfer_admission_during_lxc_update(monkeypatch, tmp_path, reservation):
    """Reserve the LXC service before another friend transfer enters the queue."""
    from types import SimpleNamespace

    from romarr import lxc_update

    transfers = []
    peer = SimpleNamespace(peer_id="peer", kind="romarr", name="peer")
    service = SimpleNamespace(store=SimpleNamespace(path=tmp_path / "romarr.json"),
                              downloads_allowed=lambda: True,
                              _lock=threading.Lock(),
                              _p2p_state=lambda: (transfers, set()),
                              _friend=lambda _: (peer, ""),
                              _ensure_p2p_worker=lambda: None)
    monkeypatch.setattr(lxc_update, "supported", lambda _: True)
    monkeypatch.setattr(lxc_update, "reserved", lambda: reservation)

    result = ROMarr.friend_fetch(service, "peer", "Example", "snes")

    assert result["ok"] == (reservation is False)
    assert len(transfers) == int(reservation is False)


@pytest.mark.parametrize("reservations, queued", [
    ([True], 0),
    ([None], 0),
    ([False, True], 1),
    ([False, False], 2),
])
def test_bulk_friend_sync_reports_lxc_update(monkeypatch, tmp_path, reservations, queued):
    from types import SimpleNamespace

    from romarr import lxc_update

    peer = SimpleNamespace(peer_id="peer", kind="romarr", name="peer")
    transfers = []
    shelf = {
        "ok": True, "access": "fetch", "friend": peer.name,
        "items": [{"title": name, "platform": "snes"} for name in ("One", "Two")],
    }
    service = SimpleNamespace(
        store=SimpleNamespace(path=tmp_path / "romarr.json"),
        _lock=threading.Lock(),
        _p2p_state=lambda: (transfers, set()),
        _friend=lambda _: (peer, ""),
        _ensure_p2p_worker=lambda: None,
        _friend_shelves={},
        _library_cache=([], None, None),
        downloads_allowed=lambda: True,
        friend_shelf=lambda *args, **kwargs: shelf,
    )
    service.friend_fetch = ROMarr.friend_fetch.__get__(service)
    reservations = iter(reservations)
    monkeypatch.setattr(lxc_update, "supported", lambda _: True)
    monkeypatch.setattr(lxc_update, "reserved", lambda: next(reservations))

    preview = ROMarr.friend_sync_platform(service, "peer", "snes")
    result = ROMarr.friend_sync_platform(service, "peer", "snes", dry_run=False)

    assert preview["ok"] and preview["missing_count"] == 2
    assert result["ok"] == (queued == 2)
    assert result["queued"] == len(transfers) == queued
    assert result["missing_count"] == 2
    if queued < 2:
        assert result["reason"] == "lxc_update_pending"
        assert "Refresh update status" in result["error"]
        assert ("Queued 1" in result["error"]) == (queued == 1)


@pytest.mark.parametrize("admitted", [False, True])
def test_friend_worker_checks_lxc_import_slot(monkeypatch, tmp_path, admitted):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from romarr import lxc_update

    path = tmp_path / "romarr.json"
    job = {"id": "job", "state": "queued", "friend": "friend"}
    calls = []
    in_slot = False

    @contextmanager
    def slot(store_path):
        nonlocal in_slot
        assert store_path == path
        in_slot = True
        try:
            yield admitted
        finally:
            in_slot = False

    def transfer(item):
        assert in_slot and item is job
        calls.append(item["id"])
        item["state"] = "done"

    service = SimpleNamespace(
        store=SimpleNamespace(path=path),
        _lock=threading.Lock(),
        _p2p_state=lambda: ([job], set()),
        _p2p_worker=object(),
        _run_one_p2p_transfer=transfer,
    )
    monkeypatch.setattr(lxc_update, "manual_import_slot", slot)

    ROMarr._p2p_worker_loop(service)

    assert service._p2p_worker is None
    assert calls == (["job"] if admitted else [])
    assert job["state"] == ("done" if admitted else "failed")
    if not admitted:
        assert "switching builds" in job["error"]


@pytest.mark.parametrize("github_status,message", [
    (404, "Couldn’t find PR #999999 in official ROMarr."),
    (503, "Update check failed"),
])
def test_pr_inspection_reports_github_error_over_http(endpoint, monkeypatch, github_status, message):
    """Keep missing and temporarily unavailable PR metadata distinct."""
    upstream = requests.Response()
    upstream.status_code = github_status
    upstream.url = release_controls.API + "/pulls/999999"
    upstream._content = b""
    upstream._content_consumed = True

    def github_get(url, **kwargs):
        assert url == upstream.url
        return upstream
    monkeypatch.setattr(release_controls.requests, "get", github_get)
    response = requests.post(endpoint + "/api/v1/update/pr", headers={"X-Api-Key": "test-update-owner"},
                             json={"number": 999999}, timeout=5)
    assert response.status_code == 400
    assert response.json() == {"error": message}
