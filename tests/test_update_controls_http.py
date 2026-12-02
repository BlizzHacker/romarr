"""Exercise update owner controls through the actual authenticated HTTP handler."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from http.server import ThreadingHTTPServer
import threading
import requests
import pytest
from romarr.app import ROMarr, make_handler
from romarr import release_controls

@pytest.fixture
def endpoint(tmp_path):
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "test-update-owner"})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield "http://127.0.0.1:%s" % server.server_port
    finally:
        server.shutdown(); server.server_close(); worker.join()

@pytest.mark.parametrize("method,path", [("get", "/prs"), ("get", "/releases"),
    ("post", "/pr"), ("post", "/pr/apply"), ("post", "/pr/restore")])
def test_update_preview_routes_require_owner_auth(endpoint, method, path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unauthenticated request reached preview metadata or mutation")
    for name in ("list_prs", "releases", "inspect_pr", "apply_pr", "restore_preview"):
        monkeypatch.setattr(release_controls, name, unexpected)
    response = getattr(requests, method)(endpoint + "/api/v1/update" + path, json={}, timeout=5)
    assert response.status_code == 401


def test_authenticated_catalogue_and_invalid_apply_are_bounded(endpoint, monkeypatch):
    headers = {"X-Api-Key": "test-update-owner"}
    monkeypatch.setattr(release_controls, "list_prs", lambda: [{"number": 201, "title": "Preview"}])
    response = requests.get(endpoint + "/api/v1/update/prs", headers=headers, timeout=5)
    assert response.status_code == 200 and response.json()["items"][0]["number"] == 201
    for path, body in [("/pr", {"number": "201;echo no"}), ("/pr", []),
                       ("/pr/apply", {}), ("/pr/restore", {"confirm": False})]:
        response = requests.post(endpoint + "/api/v1/update" + path, headers=headers, json=body, timeout=5)
        assert response.status_code == 400 and response.json()["error"]
    response = requests.get(endpoint + "/api/v1/update/releases?channel=unknown", headers=headers, timeout=5)
    assert response.status_code == 400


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


def test_update_check_command_accepts_only_a_well_formed_correlation_id(endpoint, monkeypatch):
    """Keep old command clients working and pass a new identifier to the checker."""
    captured = []
    monkeypatch.setattr(ROMarr, "check_update",
                        lambda self, **kwargs: captured.append(kwargs) or {"ok": True})
    url = endpoint + "/api/v1/command"
    headers = {"X-Api-Key": "test-update-owner"}
    request_id = "a" * 32
    for value, status in [(request_id, 200), ("wrong-shape", 400), (None, 400)]:
        response = requests.post(url, headers=headers, timeout=5,
                                 json={"name": "UpdateCheck", "request_id": value})
        assert response.status_code == status
    assert requests.post(url, headers=headers, timeout=5, json={"name": "UpdateCheck"}).json()["ok"]
    assert captured == [{"manual": True, "request_id": request_id}, {"manual": True}]


@pytest.mark.parametrize("enabled", [True, False])
def test_update_summary_reads_preferences_saved_by_general(endpoint, enabled, monkeypatch):
    """The existing settings route feeds the Update summary without a second store."""
    monkeypatch.setattr(ROMarr, "_installed_update_channel", lambda self: None)
    headers = {"X-Api-Key": "test-update-owner"}
    settings = {
        "update_check": enabled,
        "auto_update": enabled,
        "auto_update_plugins": enabled,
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
    monkeypatch.setattr(lxc_update, "launch", started.append)
    base = endpoint + "/api/v1/update/lxc/"
    headers = {"X-Api-Key": "test-update-owner"}
    assert requests.post(base + "check", json={"channel": "stable"}, timeout=5).status_code == 401
    actual = requests.post(base + "check", headers=headers, json={"channel": "stable"}, timeout=5)
    assert actual.status_code == 200
    result = actual.json()
    assert result["tag"] == "v1.21.0" and result["revision"] == target.revision and not started
    installed = requests.get(base.removesuffix("/lxc/"), headers=headers, timeout=5).json()
    assert installed["running_version"] == "1.22.0"
    assert installed["check_status"]["channel"] == "nightly"
    confirmation = {**result, "confirm": True}
    transfers = []
    monkeypatch.setattr(ROMarr, "_p2p_state", lambda _: (transfers, set()))
    for state in ("queued", "downloading", "importing"):
        transfers[:] = [{"state": state}]
        busy = requests.post(base + "apply", headers=headers, json=confirmation, timeout=5)
        assert busy.status_code == 409 and "active downloads" in busy.json()["error"]
        assert not started
    transfers[:] = [{"state": "done"}]
    for wrong in ({"confirm": False}, {"revision": "b" * 40}, {"tag": "v1.22.0"},
                  {"receipt": "0" * 32}, {"channel": "beta"}):
        rejected = requests.post(base + "apply", headers=headers,
                                 json={**confirmation, **wrong}, timeout=5)
        assert rejected.status_code == 409
        assert not started
    assert requests.post(base + "apply", headers=headers, json=confirmation, timeout=5).status_code == 200
    assert started == [target]
    assert requests.post(base + "apply", headers=headers, json=confirmation, timeout=5).status_code == 409
    assert started == [target]


@pytest.mark.parametrize("reservation", [True, None, False])
def test_friend_transfer_admission_during_lxc_update(monkeypatch, tmp_path, reservation):
    """Reserve the LXC service before another friend transfer enters the queue."""
    from types import SimpleNamespace

    from romarr import lxc_update

    transfers = []
    peer = SimpleNamespace(peer_id="peer", kind="romarr", name="peer")
    service = SimpleNamespace(store=SimpleNamespace(path=tmp_path / "romarr.json"),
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
