import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from romarr.account_roles import load_oidc_roles, load_roles
from romarr.app import ROMarr, make_handler
from romarr.auth import Auth, SESSION_COOKIE
from romarr.libraries import Game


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
        # Longer than the server waits for a locked SQLite file (5 s for the
        # inbox, 30 s for the state database), so a slow runner is not a failure.
        with_connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=60)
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


def test_apple_install_icons_are_constant_even_before_sign_in(server):
    from romarr.ui import app_icon

    _, call = server
    for path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"):
        assert call("GET", path) == (200, app_icon(180))
    assert call("GET", "/assets/apple-touch-icon.png")[0] == 401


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
    assert call("GET", inbox, user="owner")[1]["items"] == [
        {**item, "username": "alice", "reviewer": None, "reviewed_at": None},
    ]
    decision = {"id": item["id"], "status": "approved"}
    assert call("PUT", inbox, user="alice", body=decision)[0] == 403
    assert call("PUT", inbox, user="owner", body=decision) == (200, {"ok": True, "status": "approved"})
    assert call("PUT", inbox, user="owner", body={**decision, "status": "declined"})[0] == 409
    assert call("GET", inbox, user="alice")[1]["items"] == [{**item, "status": "approved"}]
    reviewed = call("GET", inbox, user="owner")[1]["items"][0]
    assert reviewed["reviewer"] == "owner" and reviewed["reviewed_at"]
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


def test_member_browses_only_public_library_fields(server):
    svc, call = server
    svc._library_cache = ([
        Game("/private/media/first.sfc", "First title", platform="snes",
             local_path="/private/media/first.sfc"),
        Game("second", "Second title", platform="nes"),
    ], 0, "")
    route = "/api/v1/account-library"
    assert call("GET", route, user="alice")[0] == 403
    assert call("GET", route, user="bob") == (200, {
        "items": [{"title": "First title", "platform": "snes"},
                  {"title": "Second title", "platform": "nes"}],
        "more": False,
    })
    assert call("GET", route + "?title=second", user="bob")[1]["items"] == [
        {"title": "Second title", "platform": "nes"},
    ]
    assert call("GET", route + "?offset=-1", user="bob")[0] == 400
    assert call("GET", "/", user="bob")[1].count(b'id="library"') == 1
    assert b'id="library"' not in call("GET", "/", user="alice")[1]
    assert call("GET", "/api/v1/config", user="bob")[0] == 403


def test_oidc_role_map_rejects_insecure_modes_and_duplicate_groups():
    assert load_oidc_roles(None, "disabled") is None
    assert load_oidc_roles('{"library":"member"}', "") == {"library": "member"}
    for value, mode in [('{"x":"admin"}', "disabled"), ('{"x":"admin"}', "forward"),
                        ('{"x":"root"}', ""), ('{"x":"admin","x":"member"}', "")]:
        with pytest.raises(ValueError):
            load_oidc_roles(value, mode)


def _unlink_once_released(path, wait=5.0):
    """Delete a file the server just sent, once its handler has closed it.

    The client has every byte before the handler's `with` block closes the
    file; Windows refuses to delete a file that is still open.
    """
    import time

    deadline = time.monotonic() + wait
    while True:
        try:
            path.unlink()
            return
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def test_member_download_stays_in_the_indexed_library(server, tmp_path):
    from types import SimpleNamespace

    svc, call = server
    library = tmp_path / "library"
    library.mkdir()
    rom = library / "sample.nes"
    rom.write_bytes(b"synthetic cartridge")
    outside = tmp_path / "outside.nes"
    outside.write_bytes(b"private bytes")
    svc.game_libraries = [({"id": "test", "name": "Local", "path": str(library)},
                           SimpleNamespace(name="Folder"))]
    games = [
        Game("game", "Sample", platform="nes", source="Local", library_id="test",
             file_name=rom.name, local_path=str(rom)),
        Game("escaped", "Outside", platform="nes", source="Local", library_id="test",
             file_name=outside.name, local_path=str(outside)),
    ]
    svc._library_cache = (games, 0, "")
    _, result = call("GET", "/api/v1/account-library", user="bob")
    assert "download" not in result["items"][0]
    assert result["items"][1]["title"] == "Sample"
    url = result["items"][1]["download"]
    assert call("GET", url, user="alice")[0] == 403
    assert call("GET", url, user="bob") == (200, b"synthetic cartridge")
    _unlink_once_released(rom)
    assert call("GET", url, user="bob")[0] == 404


def test_role_session_cannot_authorize_the_legacy_owner_gate():
    """Removing a role map must not promote a still-valid role cookie."""
    issuer = Auth(api_key="shared-test-key")
    admin_only = Auth(api_key="shared-test-key")
    scoped = issuer.issue_session(subject="stable-id", role="member", policy="first-policy")
    assert issuer.session_account(scoped, "first-policy") == ("member", "stable-id")
    assert not admin_only.authorised({}, {}, {SESSION_COOKIE: scoped})
    owner = issuer.issue_session()
    assert admin_only.authorised({}, {}, {SESSION_COOKIE: owner})


def test_member_and_request_only_cannot_reach_admin_route_table(server, monkeypatch):
    """Exercise the HTTP gate for each documented route and method."""
    from romarr.account_roles import PUBLIC, SCOPED
    from romarr.openapi import spec

    service, call = server
    monkeypatch.setattr(service.limiter, "check", lambda *args: (True, 0))
    for user, role in (("alice", "request-only"), ("bob", "member")):
        public_or_scoped = PUBLIC | SCOPED[role]
        for path, methods in spec()["paths"].items():
            for method in methods:
                verb = method.upper()
                if (verb, path) in public_or_scoped:
                    continue
                status, _ = call(verb, path, user=user)
                expected = 401 if path == "/api/v1/widget" else 403
                assert status == expected, (role, verb, path, status)


def test_personal_oidc_keys_inherit_roles_are_hidden_and_can_be_revoked(server, monkeypatch):
    """Use the HTTP gate for creation, scoping, introspection, and revocation."""
    from types import SimpleNamespace

    from romarr import account_roles

    svc, call = server
    svc.sso = None
    svc.forward_roles = None
    svc.oidc_roles = {"players": "member", "guests": "request-only"}
    svc.oidc = SimpleNamespace(verify_signature=True, issuer="https://idp.example", client_id="test")
    policy = account_roles.oidc_policy(svc.oidc, svc.oidc_roles)
    alice = svc.auth.issue_session(subject="oidc:alice", role="member", policy=policy)
    bob = svc.auth.issue_session(subject="oidc:bob", role="request-only", policy=policy)
    alice_session = {"Cookie": f"{SESSION_COOKIE}={alice}"}
    bob_session = {"Cookie": f"{SESSION_COOKIE}={bob}"}
    owner = {"X-Api-Key": "owner-key"}
    path = account_roles.KEYS
    status, item = call("POST", path, headers=alice_session, body={})
    assert status == 201
    key = item["key"]
    assert key.encode() not in svc.account_inbox.path.read_bytes()
    header = {"X-Api-Key": key}
    assert call("GET", "/api/v1/config", headers=header)[0] == 403
    assert call("GET", account_roles.LIBRARY, headers=header)[0] == 200
    assert call("POST", path, headers=header, body={})[0] == 403
    assert call("GET", path, headers=header)[0] == 403
    assert call("GET", path, headers=bob_session) == (200, {"items": []})
    assert call("DELETE", path, headers=bob_session, body={"id": item["id"]})[0] == 404
    listed = call("GET", path, headers=owner)[1]["items"]
    assert listed == [{"id": item["id"], "expires_at": item["expires_at"],
                       "username": "oidc:alice", "role": "member"}]
    monkeypatch.setattr(account_roles.time, "time", lambda: item["expires_at"] + 1)
    assert call("GET", account_roles.LIBRARY, headers=header)[0] == 401
    assert call("DELETE", path, headers=owner, body={"id": item["id"]}) == (200, {"ok": True})
    assert call("DELETE", path, headers=owner, body={"id": item["id"]})[0] == 404


def test_personal_key_issuance_uses_the_policy_from_the_admitted_session(server, monkeypatch):
    """Changing OIDC settings in flight requires a new session to issue a key."""
    from types import SimpleNamespace

    from romarr import account_roles

    service, call = server
    service.sso = None
    service.forward_roles = None
    service.oidc_roles = {"players": "member"}
    old = SimpleNamespace(verify_signature=True, issuer="https://idp.example", client_id="old")
    new = SimpleNamespace(verify_signature=True, issuer=old.issuer, client_id="new")
    service.oidc = old
    policy = account_roles.oidc_policy(old, service.oidc_roles)
    token = service.auth.issue_session(subject="oidc:member", role="member", policy=policy)
    validate = service.auth.session_account

    def validate_before_settings_change(cookie, candidate):
        principal = validate(cookie, candidate)
        service.oidc = new
        return principal

    monkeypatch.setattr(service.auth, "session_account", validate_before_settings_change)
    status, _ = call("POST", account_roles.KEYS, headers={"Cookie": f"{SESSION_COOKIE}={token}"}, body={})
    assert status == 403
    updated = account_roles.oidc_policy(new, service.oidc_roles)
    assert not service.account_inbox.keys(None, account_roles.key_policy(updated, service.auth.api_key))


def test_oidc_role_admin_cross_site_steam_and_cloud_callbacks_succeed(server, monkeypatch):
    """Issue #828: Steam OpenID and Cloud OAuth returns arrive without the SameSite=Strict cookie."""
    from types import SimpleNamespace
    import urllib.parse

    from romarr import account_roles, cloud_routes, connect

    svc, call = server
    svc.sso = None
    svc.forward_roles = None
    svc.oidc_roles = {"admins": "admin", "family": "request-only", "players": "member"}
    svc.oidc = SimpleNamespace(verify_signature=True, issuer="https://idp.example", client_id="test")
    policy = account_roles.oidc_policy(svc.oidc, svc.oidc_roles)
    admin_cookie = {"Cookie": f"{SESSION_COOKIE}={svc.auth.issue_session(subject='oidc:admin', role='admin', policy=policy)}"}
    family_cookie = {"Cookie": f"{SESSION_COOKIE}={svc.auth.issue_session(subject='oidc:family', role='request-only', policy=policy)}"}
    member_cookie = {"Cookie": f"{SESSION_COOKIE}={svc.auth.issue_session(subject='oidc:member', role='member', policy=policy)}"}

    # --- Steam OpenID return ---
    # 1. Scoped users cannot start Steam connect.
    assert call("GET", "/api/v1/connect/steam", headers=family_cookie)[0] == 403
    assert call("GET", "/api/v1/connect/steam", headers=member_cookie)[0] == 403

    # 2. Admin starts Steam connect and gets a single-use state token.
    state = svc.connect_states.issue()
    connected_ids = []
    monkeypatch.setattr(connect, "steam_verify", lambda q: "76561198000000001")
    monkeypatch.setattr(svc, "connect_steam", lambda sid: connected_ids.append(sid) or {"message": f"Connected {sid}"})

    # 3. Bare anonymous callback without state is still denied (401).
    assert call("GET", "/api/v1/connect/steam/return")[0] == 401
    assert call("GET", "/api/v1/connect/steam/return?state=")[0] == 401
    assert call("POST", f"/api/v1/connect/steam/return?state={state}")[0] == 401

    # 4. Scoped users presenting their own credentials get 403 and do NOT spend the admin's state.
    assert call("GET", f"/api/v1/connect/steam/return?state={state}", headers=family_cookie)[0] == 403
    assert call("GET", f"/api/v1/connect/steam/return?state={state}", headers=member_cookie)[0] == 403
    assert connected_ids == []

    # 5. Cross-site return from Steam with NO session cookie succeeds via single-use state.
    qs = urllib.parse.urlencode({"state": state, "openid.mode": "id_res"})
    code, body = call("GET", f"/api/v1/connect/steam/return?{qs}")
    assert code == 200
    assert b"Steam connected" in body
    assert connected_ids == ["76561198000000001"]

    # 6. Replaying the spent state without a cookie fails cleanly (400 expired) without re-connecting.
    code, body = call("GET", f"/api/v1/connect/steam/return?{qs}")
    assert code == 400
    assert b"expired" in body
    assert connected_ids == ["76561198000000001"]

    # --- Cloud OAuth direct callback ---
    cloud_calls = []

    def fake_oauth_callback(_service, query):
        cloud_calls.append(query)
        if query.get("state") == "cloud-valid-state" and query.get("code") == "oauth-code":
            return True, ""
        return False, "That sign-in is unknown or expired; start again"

    monkeypatch.setattr(cloud_routes, "oauth_callback", fake_oauth_callback)

    # Bare anonymous callback without state is denied (401); non-GET is denied (401).
    assert call("GET", "/api/v1/cloud/oauth/callback")[0] == 401
    assert call("GET", "/api/v1/cloud/oauth/callback?state=")[0] == 401
    assert call("POST", "/api/v1/cloud/oauth/callback?state=cloud-valid-state&code=oauth-code")[0] == 401

    # Scoped users presenting their own credentials get 403 and never reach oauth_callback.
    assert call("GET", "/api/v1/cloud/oauth/callback?state=cloud-valid-state&code=oauth-code", headers=family_cookie)[0] == 403
    assert call("GET", "/api/v1/cloud/oauth/callback?state=cloud-valid-state&code=oauth-code", headers=member_cookie)[0] == 403
    assert cloud_calls == []

    # Cross-site OAuth return with NO session cookie succeeds with a same-origin hop to /#cloud
    # so the SameSite=Strict session cookie rides the navigation back into the UI.
    code, body = call("GET", "/api/v1/cloud/oauth/callback?state=cloud-valid-state&code=oauth-code")
    assert code == 200
    assert b"url=/#cloud" in body
    assert len(cloud_calls) == 1

    # Invalid/expired state returns 400.
    code, payload = call("GET", "/api/v1/cloud/oauth/callback?state=bad-state&code=oauth-code")
    assert code == 400
    assert "expired" in payload["error"].lower()

    # Admin presenting admin cookie can still reach /api/v1/connect/steam.
    assert call("GET", "/api/v1/connect/steam", headers=admin_cookie)[0] == 303


def test_a_key_is_issued_while_another_writer_holds_the_inbox(server):
    """A write waits for a locked inbox, as a busy runner's did for over 3 s, and still answers."""
    import sqlite3
    import time
    from types import SimpleNamespace

    from romarr import account_roles

    svc, call = server
    svc.sso = None
    svc.forward_roles = None
    svc.oidc_roles = {"players": "member"}
    svc.oidc = SimpleNamespace(verify_signature=True, issuer="https://idp.example", client_id="test")
    policy = account_roles.oidc_policy(svc.oidc, svc.oidc_roles)
    session = svc.auth.issue_session(subject="oidc:alice", role="member", policy=policy)
    other = sqlite3.connect(svc.account_inbox.path, isolation_level=None, check_same_thread=False)
    other.execute("BEGIN EXCLUSIVE")
    release = threading.Timer(3.5, lambda: other.execute("COMMIT"))
    started = time.monotonic()
    release.start()
    try:
        status, item = call("POST", account_roles.KEYS, headers={"Cookie": f"{SESSION_COOKIE}={session}"}, body={})
        assert status == 201 and item["key"], (status, item)
        assert time.monotonic() - started >= 3, "the write waited for the lock"
    finally:
        release.join()
        other.close()
