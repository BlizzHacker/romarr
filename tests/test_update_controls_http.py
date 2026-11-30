"""Exercise update owner controls through the actual authenticated HTTP handler."""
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


def test_all_channel_choices_persist_through_real_settings_api(endpoint):
    headers = {"X-Api-Key": "test-update-owner"}
    for channel in ("stable", "rc", "beta", "alpha", "nightly"):
        response = requests.put(endpoint + "/api/v1/config", headers=headers,
                                json={"update_channel": channel}, timeout=5)
        assert response.status_code == 200
        current = requests.get(endpoint + "/api/v1/update", headers=headers, timeout=5)
        assert current.status_code == 200
        assert current.json()["settings"]["update_channel"] == channel


def test_apply_command_passes_the_displayed_target_to_the_service(endpoint, monkeypatch):
    """The browser's optional expectation reaches the actual ApplyUpdate route."""
    captured = []
    monkeypatch.setattr(ROMarr, "apply_update",
                        lambda self, **kwargs: captured.append(kwargs) or {"ok": True})
    url = endpoint + "/api/v1/command"
    headers = {"X-Api-Key": "test-update-owner"}
    target = {"channel": "beta", "candidate": "1.9.0-beta.1"}
    assert requests.post(url, headers=headers, timeout=5,
                         json={"name": "ApplyUpdate", "target": target}).json()["ok"]
    assert requests.post(url, headers=headers, timeout=5,
                         json={"name": "ApplyUpdate", "target": None}).status_code == 400
    assert requests.post(url, headers=headers, timeout=5,
                         json={"name": "ApplyUpdate"}).json()["ok"]
    assert captured == [{"displayed_target": target}, {}]


@pytest.mark.parametrize("enabled", [True, False])
def test_update_summary_reads_preferences_saved_by_general(endpoint, enabled):
    """The existing settings route feeds the Update summary without a second store."""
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

    def post():
        completion.append(requests.post(endpoint + "/api/v1/update/pr/apply",
                                        headers={**headers, "X-Romarr-Preview-Request": "a" * 32},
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
