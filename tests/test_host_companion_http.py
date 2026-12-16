import base64
import hashlib
import http.client
import json
import shutil
import ssl
import subprocess
import threading
from pathlib import Path
from http.server import ThreadingHTTPServer

import pytest

from romarr import host_companion as companion
from romarr.app import ROMarr, make_handler
from romarr.auth import SESSION_COOKIE
from test_host_companion_consumer import GOOD, pins

PATH = "/api/v1/hub/host-companion"


@pytest.fixture
def web(tmp_path):
    openssl = shutil.which("openssl")
    if not openssl and (git := shutil.which("git")):
        bundled = Path(git).parents[1] / "usr" / "bin" / "openssl.exe"
        if bundled.is_file():
            openssl = str(bundled)
    if not openssl:
        pytest.skip("OpenSSL CLI is required for disposable loopback TLS")
    cert, key = tmp_path / "loopback.crt", tmp_path / "loopback.key"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256",
                    "-keyout", str(key), "-out", str(cert), "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
                   check=True, capture_output=True, cwd=tmp_path, timeout=30)
    public_key = subprocess.check_output([openssl, "pkey", "-in", str(key), "-pubout", "-outform", "DER"],
                                         timeout=15)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    client = ssl.create_default_context(cafile=str(cert))
    client.minimum_version = ssl.TLSVersion.TLSv1_2
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_PASSWORD": "test-local-admin"})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    def call(method, body=None, *, token=None, origin=None, path=PATH, extras=None):
        host = f"127.0.0.1:{server.server_port}"
        headers = {"Content-Type": "application/json", "X-ROMarr-Request": "1", **(extras or {})}
        if token:
            headers["Cookie"] = f"{SESSION_COOKIE}={token}"
        if method == "POST":
            headers["Origin"] = origin or f"https://{host}"
        connection = http.client.HTTPSConnection(host, timeout=4, context=client)
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None, headers)
            response = connection.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if "application/json" in response.getheader("Content-Type", "") else raw
        finally:
            connection.close()
    call.origin = f"https://127.0.0.1:{server.server_port}"
    call.cert_pin = base64.b64encode(hashlib.sha256(public_key).digest()).decode("ascii")
    yield app, call
    server.shutdown()
    server.server_close()
    worker.join()


def test_packaged_companion_is_hidden_without_release_pin(web):
    app, call = web
    admin = app.auth.issue_session(local_play=True)
    assert call("GET")[0] in (401, 403)
    assert call("GET", token=admin)[0] == 404
    assert call("POST", {"action": "enable"}, token=admin)[0] == 404


def test_installs_and_enables_only_at_real_owner_route(web, monkeypatch):
    pytest.importorskip("rom_hub.host_companion")
    monkeypatch.setattr(companion, "_REVIEWED_PACKAGE_DIGESTS", pins(GOOD))
    monkeypatch.setattr(companion, "read_shipped_artifact", lambda: GOOD)
    app, call = web
    admin = app.auth.issue_session(local_play=True)
    member = app.auth.issue_session(subject="member", role="member")
    assert call("GET", token=member)[0] == 403
    assert call("POST", {"action": "install"}, token=app.auth.issue_session())[0] == 403
    assert call("POST", {"action": "install"}, token=member)[0] == 403
    assert call("POST", {"action": "install"}, token=admin, origin="https://example.invalid")[0] == 403
    assert call("GET", token=admin, extras={"X-Forwarded-Host": "example.invalid"})[0] == 403
    assert call("POST", {"action": "install", "url": "https://example.invalid"}, token=admin)[0] == 400
    assert call("POST", {"action": "enable"}, token=admin)[0] == 409
    assert call("GET", token=admin)[1]["status"] == "available"
    assert call("POST", {"action": "install"}, token=admin)[1]["status"] == "installed"
    assert call("POST", {"action": "enable"}, token=admin)[1]["status"] == "enabled"
    assert call("GET", token=admin)[1]["status"] == "enabled"
    assert call("POST", {"action": "disable"}, token=member)[0] == 403
    assert call("POST", {"action": "disable"}, token=admin, origin="https://example.invalid")[0] == 403
    state_file = app.store.path.parent / "romarr-reviewed-host-companion-v1.json"
    enabled = json.loads(state_file.read_bytes())
    assert call("POST", {"action": "disable"}, token=admin)[1]["status"] == "installed"
    assert json.loads(state_file.read_bytes()) == {**enabled, "status": "installed"}
    assert call("GET", token=admin)[1]["status"] == "installed"
    assert call("POST", {"action": "disable"}, token=admin)[1]["status"] == "installed"
    assert call("POST", {"action": "enable"}, token=admin)[1]["status"] == "enabled"
