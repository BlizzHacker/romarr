"""Credential ownership invariants for library configuration and portal routing."""
from romarr.app import ROMarr
from romarr.libraries import build_library, library_environment_profile, merge_library_secrets, redact_library


def test_romm_same_origin_edit_preserves_explicit_authenticator(tmp_path):
    """A name or same-origin route edit keeps credentials and browser redaction."""
    original = {"type": "romm", "name": "Original", "url": "https://romm.example.test/base",
                "username": "case-user", "password": "fixture-password", "api_key": "fixture-key"}
    form = redact_library(original)
    assert form["password"] == form["api_key"] == "********"
    edited = merge_library_secrets(dict(form, name="New name", url="https://ROMM.example.test:443/next"), original)
    assert (edited["username"], edited["password"], edited["api_key"]) == (
        "case-user", "fixture-password", "fixture-key")
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "app.json"), "LIBRARY_PATH": str(tmp_path / "roms")})
    app.store.put_item("libraries", edited)
    profile = app._portal_targets()["https://ROMM.example.test:443"]
    assert (profile["username"], profile["password"], profile["api_key"]) == (
        "case-user", "fixture-password", "fixture-key")


def test_new_destination_or_type_requires_credentials_for_that_profile():
    """A masked or blank field cannot carry an old profile secret to another service."""
    profile = {"type": "romm", "url": "https://romm.example.test", "username": "case-user",
               "password": "fixture-password", "api_key": "fixture-key"}
    form = redact_library(profile)
    for edit in (
        {"url": "https://another.example.test"},
        {"url": "https://romm.example.test:8443"},
        {"url": "http://romm.example.test"},
        {"url": ""},
        {"type": "jellyemu"},
    ):
        updated = merge_library_secrets(dict(form, **edit), profile)
        assert updated["api_key"] == ""
        if updated["type"] == "romm":
            assert updated["password"] == ""
    assert merge_library_secrets(dict(form, url="https://another.example.test",
                                      api_key="new-fixture-key"), profile)["api_key"] == "new-fixture-key"


def test_portal_profiles_compose_without_sharing_credentials(tmp_path):
    """Each endpoint owns its own explicitly selected login configuration."""
    env = {"ROMARR_DATA": str(tmp_path / "app.json"), "LIBRARY_PATH": str(tmp_path / "roms"),
           "LIBRARY_KIND": "jellyemu", "LIBRARY_URL": "https://jelly.example.test",
           "LIBRARY_API_KEY": "jelly-fixture", "ROMM_URL": "https://romm.example.test",
           "ROMM_USERNAME": "romm-user", "ROMM_PASSWORD": "romm-password", "ROMM_API_TOKEN": "romm-fixture",
           "ROMM_PUBLIC_URL": "https://public-romm.example.test", "GGREQUESTZ_URL": "https://requests.example.test"}
    app = ROMarr(env)
    app.store.put_item("libraries", {"type": "romm", "url": "https://other-romm.example.test",
                                    "name": "Other independently configured RomM"})
    origins = app._portal_targets()
    assert origins[env["LIBRARY_URL"]]["api_key"] == "jelly-fixture"
    assert origins[env["LIBRARY_URL"]]["password"] == ""
    assert origins[env["ROMM_URL"]]["type"] == "romm"
    assert (origins[env["ROMM_URL"]]["username"], origins[env["ROMM_URL"]]["password"],
            origins[env["ROMM_URL"]]["api_key"]) == ("romm-user", "romm-password", "romm-fixture")
    for base in (env["ROMM_PUBLIC_URL"], env["GGREQUESTZ_URL"], "https://other-romm.example.test"):
        assert all(origins[base][name] == "" for name in ("username", "password", "api_key"))

    env.pop("LIBRARY_API_KEY")
    assert build_library("jellyemu", env).cfg.api_key == ""
    assert build_library("jellyemu", {"ROMM_URL": env["ROMM_URL"]}).cfg.base_url == ""
    env["LIBRARY_KIND"] = "romm"
    env["LIBRARY_URL"] = "https://new-romm.example.test"
    generic = library_environment_profile("romm", env)
    assert not (generic["username"] or generic["password"] or generic["api_key"])
    env["LIBRARY_URL"] = "https://romm.example.test:443/base"
    assert library_environment_profile("romm", env)["api_key"] == "romm-fixture"


def test_saved_romm_password_still_authenticates_through_portal(tmp_path):
    """An ordinary RomM redirect retains its saved authenticator and nothing else."""
    from base64 import b64encode
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    expected = "Basic " + b64encode(b"case-user:fixture-password").decode()
    seen = []

    class FakeRomm(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization"), self.headers.get("X-Api-Key")))
            if self.path == "/web":
                self.send_response(302)
                self.send_header("Location", "/ready")
            else:
                self.send_response(200 if self.headers.get("Authorization") == expected else 401)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), FakeRomm) as upstream:
        worker = Thread(target=upstream.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{upstream.server_port}"
            app = ROMarr({"ROMARR_DATA": str(tmp_path / "app.json"), "LIBRARY_PATH": str(tmp_path / "roms")})
            saved = app.store.put_item("libraries", {"type": "romm", "url": url, "username": "case-user",
                                                     "password": "fixture-password", "api_key": "unused-fixture"})
            form = dict(redact_library(saved), name="Renamed")
            app.store.put_item("libraries", merge_library_secrets(form, saved))
            app.reload_libraries()
            assert app.proxy_portal(url=url, path="/web")[0] == 200
        finally:
            upstream.shutdown()
            worker.join(timeout=2)
    assert [item for item in seen if item[0] in ("/web", "/ready")] == [("/web", expected, None), ("/ready", expected, None)]


def test_portal_authenticator_changes_retire_cookie_jar_and_inflight_response(tmp_path):
    """Cookie reuse survives rename only, and late responses cannot refill a retired jar."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    entered, unblock = Event(), Event()
    seen = []

    class SyntheticLibrary(BaseHTTPRequestHandler):
        def do_GET(self):
            cookie = self.headers.get("Cookie")
            seen.append((self.path, cookie))
            if self.path == "/slow-fixture":
                entered.set()
                if not unblock.wait(timeout=5):
                    self.send_error(503)
                    return
            self.send_response(200)
            if self.path in ("/set-fixture", "/slow-fixture"):
                self.send_header("Set-Cookie", "portal_fixture=old; Path=/")
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), SyntheticLibrary) as fake:
        server_thread = Thread(target=fake.serve_forever, daemon=True)
        server_thread.start()
        try:
            url = f"http://127.0.0.1:{fake.server_port}"
            app = ROMarr({"ROMARR_DATA": str(tmp_path / "app.json"), "LIBRARY_PATH": str(tmp_path / "roms")})

            def update(row):
                with app._metadata_lock:
                    saved = app.store.put_item("libraries", row)
                    app.reload_libraries()
                return saved

            profile = update({"type": "romm", "url": url, "api_key": "old-fixture-key"})
            assert app.proxy_portal(url=url, path="/set-fixture")[0] == 200
            prior, old_jar = app._portal_auth_context(url)
            profile = update(dict(profile, name="Renamed"))
            assert app._portal_auth_context(url)[1] is old_jar
            assert app.proxy_portal(url=url, path="/check-before")[0] == 200
            late_status = []
            outstanding = Thread(target=lambda: late_status.append(app.proxy_portal(url=url, path="/slow-fixture")[0]))
            outstanding.start()
            assert entered.wait(timeout=5)
            profile = update(dict(profile, type="jellyemu", api_key="new-fixture-key"))
            assert app._portal_auth_context(url, expected=prior, create=True) == (None, None)
            assert app._portal_auth_context(url)[1] is None
            assert app.proxy_portal(url=url, path="/check-new")[0] == 200
            new_jar = app._portal_auth_context(url)[1]
            assert new_jar is not None and new_jar is not old_jar
            unblock.set()
            outstanding.join(timeout=5)
            assert late_status == [200]
            assert app.proxy_portal(url=url, path="/check-late")[0] == 200

            with app._metadata_lock:
                assert app.store.delete_item("libraries", profile["id"])
                app.reload_libraries()
            assert app._portal_auth_context(url) == (None, None)
            update(profile)  # Even recreation with identical ID and settings is a new jar.
            assert app._portal_auth_context(url)[1] is None
            assert app.proxy_portal(url=url, path="/check-recreated")[0] == 200
            from dataclasses import replace
            generation = app._portal_sessions[url]
            assert "new-fixture-key" not in repr(generation)
            assert "new-fixture-key" not in repr(generation.profile)
            app._portal_sessions[url] = replace(generation, expires_at=0.0)
            assert app._portal_auth_context(url)[1] is None
            assert app._portal_auth_context(url, create=True)[1] is not generation.session
        finally:
            unblock.set()
            fake.shutdown()
            server_thread.join(timeout=2)

    actual = dict(seen)
    assert actual["/check-before"] == "portal_fixture=old"
    assert actual["/check-new"] is actual["/check-late"] is actual["/check-recreated"] is None


def test_environment_namespaces_require_explicit_matching_valid_origins():
    """Cross-family fallbacks require two valid URLs that identify one origin."""
    from types import SimpleNamespace

    romm = "https://romm.example.test"
    generic_token = "generic-fixture"
    legacy_token = "legacy-fixture"

    def targets(env):
        service = SimpleNamespace(
            _env=env,
            initial_library_kind="romm",
            game_libraries=[],
            store=SimpleNamespace(settings={}, list_items=lambda _: []),
        )
        return ROMarr._portal_targets(service)

    for bad in ("", "not a server", "https://romm.example.test:bad", "http://[broken",
                "https://romm.example.test:0", "https://user@romm.example.test"):
        legacy_side = {"LIBRARY_URL": bad, "LIBRARY_API_KEY": generic_token, "ROMM_URL": romm}
        assert library_environment_profile("romm", legacy_side)["api_key"] == ""
        assert targets(legacy_side)[romm]["api_key"] == ""
        generic_side = {"LIBRARY_URL": romm, "ROMM_URL": bad, "ROMM_API_TOKEN": legacy_token}
        assert library_environment_profile("romm", generic_side)["api_key"] == ""
        assert romm not in targets(generic_side)

    legacy_side = {"ROMM_URL": romm, "ROMM_API_TOKEN": legacy_token}
    assert library_environment_profile("romm", legacy_side)["api_key"] == legacy_token
    assert targets(legacy_side)[romm]["api_key"] == legacy_token
    generic_side = {"LIBRARY_URL": romm, "LIBRARY_API_KEY": generic_token}
    assert library_environment_profile("romm", generic_side)["api_key"] == generic_token
    mixed = dict(legacy_side, LIBRARY_URL="https://ROMM.example.test:443/ui")
    assert library_environment_profile("romm", mixed)["api_key"] == legacy_token
    mixed = dict(generic_side, ROMM_URL="https://ROMM.example.test:443/ui")
    assert targets(mixed)["https://ROMM.example.test:443"]["api_key"] == generic_token

    split = dict(legacy_side, LIBRARY_URL="https://other.example.test", LIBRARY_API_KEY=generic_token)
    assert targets(split)[romm]["api_key"] == legacy_token
    assert library_environment_profile("romm", split)["api_key"] == generic_token
    assert library_environment_profile("jellyemu", mixed)["api_key"] == generic_token


def test_unauthenticated_auth_callback_does_not_use_shared_portal_jar(tmp_path):
    """Unauthenticated GET /api/auth/callback must not read or overwrite _portal_sessions."""
    import http.client
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from romarr.app import ROMarr, make_handler

    seen_cookies = []

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            seen_cookies.append(self.headers.get("Cookie"))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Set-Cookie", "gg_admin=attacker-session; Path=/")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    gg_url = f"http://127.0.0.1:{upstream.server_port}"
    up_thread = Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()
    server = None
    try:
        app = ROMarr({
            "ROMARR_DATA": str(tmp_path / "app.json"),
            "LIBRARY_PATH": str(tmp_path / "roms"),
            "ROMARR_PASSWORD": "fixture-password-123",
            "ROMARR_API_KEY": "fixture-api-key-123",
        })
        with app._metadata_lock:
            app.store.put_item("libraries", {"type": "ggrequestz", "url": gg_url, "enable": True})
            app.reload_libraries()
        _, shared_jar = app._portal_auth_context(gg_url, create=True)
        shared_jar.cookies.set("gg_admin", "secret-admin-session", domain="127.0.0.1", path="/")

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        srv_thread = Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()

        # 1. Unauthenticated callback must NOT send or overwrite shared portal cookies
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("GET", "/api/auth/callback?code=attacker&state=test")
        resp = conn.getresponse()
        resp.read()
        conn.close()

        assert seen_cookies == [None]
        assert [(c.name, c.value) for c in shared_jar.cookies] == [("gg_admin", "secret-admin-session")]

        # 2. Authenticated callback still uses and updates the shared portal jar
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("GET", "/api/auth/callback?code=legit&state=ok", headers={"X-Api-Key": "fixture-api-key-123"})
        resp = conn.getresponse()
        resp.read()
        conn.close()

        assert seen_cookies == [None, "gg_admin=secret-admin-session"]
        assert [(c.name, c.value) for c in shared_jar.cookies] == [("gg_admin", "attacker-session")]
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        upstream.shutdown()
        upstream.server_close()
        up_thread.join(timeout=2)
