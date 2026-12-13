import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from romarr.account_roles import load_roles
from romarr.app import ROMarr, make_handler
from romarr.auth import SESSION_COOKIE


@pytest.fixture
def server(tmp_path):
    svc = ROMarr({
        "ROMARR_DATA": str(tmp_path / "state.json"),
        "ROMARR_API_KEY": "owner-key",
        "ROMARR_AUTH": "forward",
        "ROMARR_SSO_PROVIDER": "authelia",
        "ROMARR_TRUSTED_PROXIES": "127.0.0.1/32",
        "ROMARR_FORWARD_ROLES": json.dumps({"alice": "request-only", "bob": "member",
                                           "owner": "admin"}),
    })
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def call(method, path, *, user=None, body=None, headers=None):
        request_headers = dict(headers or {})
        if user:
            request_headers["Remote-User"] = user
        if body is not None:
            request_headers.setdefault("Content-Type", "application/json")
            request_headers.setdefault("X-ROMarr-Request", "1")
            body = json.dumps(body)
        with_connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
        try:
            with_connection.request(method, path, body, request_headers)
            response = with_connection.getresponse()
            raw = response.read()
            return response.status, (json.loads(raw) if "application/json" in
                                     response.getheader("Content-Type", "") else raw)
        finally:
            with_connection.close()
    yield svc, call
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def test_activation_does_not_fail_open():
    assert load_roles(None, "disabled") is None
    assert load_roles("{}", "forward") == {}
    for raw, mode in [("{}", "disabled"), ("", "forward"), ("[]", "forward"),
                      ('{"x":"root"}', "forward"), ('{"x":"admin","x":"member"}', "forward")]:
        with pytest.raises(ValueError):
            load_roles(raw, mode)


def test_denies_admin_actions_and_former_public_exemptions(server):
    svc, call = server
    token = svc.auth.issue_session()
    for method, path in [
        ("GET", "/api/v1/config"), ("PUT", "/api/v1/config"), ("POST", "/api/request"),
        ("POST", "/api/v1/integration/requests"), ("POST", "/api/v1/downloadclient"),
        ("DELETE", "/api/v1/downloadclient/1"), ("POST", "/api/v1/mcp"),
        ("GET", "/api/v1/connect/steam/return"), ("GET", "/assets/font"),
        ("GET", "/api/v1/netplay/public/x"), ("POST", "/api/v1/peer/accept"),
        ("GET", "/api/v1/account-requests/"), ("GET", "/api/v1/account%2drequests"),
    ]:
        assert call(method, path, user="alice",
                    headers={"Cookie": f"{SESSION_COOKIE}={token}"})[0] == 403, (method, path)
    assert call("GET", "/api/health", user="alice") == (200, {"ok": True})
    assert call("GET", "/api/v1/config", user="no-such-user")[0] == 403
    assert call("GET", "/api/v1/config", headers={"Cookie": f"{SESSION_COOKIE}={svc.auth.issue_session('owner')}"})[0] == 401
    assert call("GET", "/api/v1/config", user="owner")[0] == 200
    assert call("GET", "/api/v1/config", headers={"Cookie": f"{SESSION_COOKIE}={token}"})[0] == 200
    assert call("GET", "/api/v1/config", headers={"X-Api-Key": "owner-key"})[0] == 200


def test_inbox_is_owned_and_never_dispatches(server, monkeypatch):
    svc, call = server

    def unexpected(*args, **kwargs):
        raise AssertionError("Inbox must never dispatch a download")

    monkeypatch.setattr(svc, "request", unexpected)
    inbox = "/api/v1/account-requests"
    body = {"title": "Test title", "platform": "snes"}
    assert call("GET", "/api/v1/account-platforms", user="alice")[0] == 403
    assert call("GET", "/api/v1/account-platforms", user="bob")[0] == 200
    assert call("POST", inbox, user="alice", body={**body, "username": "bob"})[0] == 400
    assert call("POST", inbox, user="alice", body=body, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert call("POST", inbox, user="alice", body=body, headers={"X-ROMarr-Request": ""})[0] == 403
    code, payload = call("POST", inbox, user="alice", body=body)
    assert code == 201
    item = payload["item"]
    assert call("POST", inbox, user="alice", body=body)[0] == 409
    assert call("GET", inbox, user="alice")[1]["items"] == [item]
    assert call("GET", inbox, user="bob")[1]["items"] == []
    assert call("GET", inbox, user="owner")[1]["items"] == [{**item, "username": "alice"}]
    assert call("DELETE", inbox, user="alice", body={"id": item["id"]})[0] == 403
    assert call("DELETE", inbox, user="owner", body={"id": item["id"]})[0] == 200


def test_trusts_socket_peer_not_forwarded_ip(server):
    svc, call = server
    svc.sso.trusted_proxies = ["192.0.2.1"]
    assert call("GET", "/api/v1/config", user="owner", headers={"X-Forwarded-For": "192.0.2.1"})[0] == 401



def test_failed_group_is_not_rescued_by_stale_owner_cookie(server):
    svc, call = server
    svc.sso.required_group = "library"
    token = svc.auth.issue_session()
    assert call("GET", "/api/v1/config", user="alice",
                headers={"Cookie": f"{SESSION_COOKIE}={token}"})[0] == 403
    assert call("GET", "/api/v1/config", user="owner",
                headers={"Remote-Groups": "library"})[0] == 200
