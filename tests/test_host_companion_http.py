import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from romarr import host_companion as companion
from romarr.app import ROMarr, make_handler
from romarr.auth import SESSION_COOKIE
from test_host_companion_consumer import GOOD, pins

PATH = "/api/v1/hub/host-companion"


@pytest.fixture
def web(tmp_path):
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_PASSWORD": "test-local-admin"})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    def call(method, body=None, *, token=None, origin=None, path=PATH, extras=None):
        host = f"127.0.0.1:{server.server_port}"
        headers = {"Content-Type": "application/json", "X-ROMarr-Request": "1", **(extras or {})}
        if token:
            headers["Cookie"] = f"{SESSION_COOKIE}={token}"
        if method == "POST":
            headers["Origin"] = origin or f"http://{host}"
        connection = http.client.HTTPConnection(host, timeout=4)
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None, headers)
            response = connection.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if "application/json" in response.getheader("Content-Type", "") else raw
        finally:
            connection.close()
    call.origin = f"http://127.0.0.1:{server.server_port}"
    yield app, call
    server.shutdown()
    server.server_close()
    worker.join()


def test_packaged_companion_is_hidden_without_release_pin(web):
    app, call = web
    admin = app.auth.issue_session()
    assert call("GET")[0] in (401, 403)
    assert call("GET", token=admin)[0] == 404
    assert call("POST", {"action": "enable"}, token=admin)[0] == 404


def test_installs_and_enables_only_at_real_owner_route(web, monkeypatch):
    pytest.importorskip("rom_hub.host_companion")
    monkeypatch.setattr(companion, "_REVIEWED_PACKAGE_DIGESTS", pins(GOOD))
    monkeypatch.setattr(companion, "read_shipped_artifact", lambda: GOOD)
    app, call = web
    admin = app.auth.issue_session()
    member = app.auth.issue_session(subject="member", role="member")
    assert call("GET", token=member)[0] == 403
    assert call("POST", {"action": "install"}, token=member)[0] == 403
    assert call("POST", {"action": "install"}, token=admin, origin="https://example.invalid")[0] == 403
    assert call("GET", token=admin, extras={"X-Forwarded-Host": "example.invalid"})[0] == 403
    assert call("POST", {"action": "install", "url": "https://example.invalid"}, token=admin)[0] == 400
    assert call("POST", {"action": "enable"}, token=admin)[0] == 409
    assert call("GET", token=admin)[1]["status"] == "available"
    assert call("POST", {"action": "install"}, token=admin)[1]["status"] == "installed"
    assert call("POST", {"action": "enable"}, token=admin)[1]["status"] == "enabled"
    assert call("GET", token=admin)[1]["status"] == "enabled"
