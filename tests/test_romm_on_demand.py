from pathlib import Path

import pytest

from romarr import romm_on_demand as demand


class FakeEngine:
    def __init__(self, directory, platform):
        assert directory.is_dir() and platform == "snes"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def connect(self, target, username, password):
        assert target == "https://romm.example.test"
        assert username == "fixture" and password == "dummy"

    def files(self):
        return [{"rom_id": 17, "file_id": 19, "filename": "Fixture.sfc",
                 "size_bytes": 7, "platform_slug": "snes"}]

    def open(self, file_id):
        assert file_id == 19
        return 1

    def read(self, handle, offset, size):
        assert handle == 1
        return b"fixture"[offset:offset+min(size, 2)]

    def close(self, handle):
        assert handle == 1


def test_private_download_then_configured_launcher(tmp_path):
    class Runtime:
        data_dir = tmp_path

        def launch_game(self, platform, path, *, on_launch, launch_env):
            assert not any(key.startswith("ROMARR_ON_DEMAND_") for key in launch_env)
            self.path = path
            assert platform == "snes" and path.name == "game.sfc"
            assert path.read_bytes() == b"fixture"
            assert path.parent.parent == self.data_dir

            class Emulator:
                def wait(self):
                    assert path.read_bytes() == b"fixture"
                    return 0

            on_launch(Emulator())

    runtime = Runtime()
    assert demand.play(runtime, FakeEngine, target="https://romm.example.test",
                       username="fixture", password="dummy", rom_id=17, file_id=19,
                       platform="snes") == 0
    assert not runtime.path.exists()


def test_selection_requires_exact_single_owner_and_bounds(tmp_path):
    row = FakeEngine(tmp_path, "snes").files()[0]
    assert demand.select_file([row], 17, 19, "snes") == (".sfc", 7)
    with pytest.raises(demand.OnDemandError, match="does not belong"):
        demand.select_file([row], 18, 19, "snes")
    with pytest.raises(demand.OnDemandError, match="uniquely"):
        demand.select_file([row, row], 17, 19, "snes")
    with pytest.raises(demand.OnDemandError, match="Unsupported"):
        demand.select_file([dict(row, size_bytes=demand.MAX_ROM + 1)], 17, 19, "snes")

def test_local_play_button_endpoint_uses_only_local_session_and_selected_game(tmp_path, monkeypatch):
    import http.client
    import json
    import shutil
    import ssl
    import subprocess
    import threading
    from http.server import ThreadingHTTPServer

    from romarr import romm_on_demand_host as host
    from romarr.app import ROMarr, make_handler
    from romarr.auth import SESSION_COOKIE
    from romarr.libraries import Game

    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "test-only-key"})
    cfg = {"id": "owned-romm", "type": "romm", "url": "https://romm.example.test"}
    service.game_libraries = [(cfg, object())]
    service._library_cache = ([Game("17", "Fixture", platform_slug="snes", library_id="owned-romm")], 0, "")
    settings = {"LIBRARY_ID": "owned-romm", "SERVER": "https://romm.example.test", "USERNAME": "test-user",
                "PASSWORD_FILE": "/mock/secret", "NATIVE_LIBRARY": "not-loaded", "NATIVE_SHA256": "not-loaded"}
    monkeypatch.setattr(host, "read_password", lambda path: "dummy-session")
    monkeypatch.setattr(host, "config", lambda env: settings)
    monkeypatch.setattr(service, "runtime_manager", lambda: object())
    from romarr import host_companion
    wheel_resource = None
    try:
        from rom_hub.export_host_companion import artifact_bytes
    except ImportError:
        # The host security regression also runs without optional ROM Hub.
        monkeypatch.setattr(host_companion, "on_demand_enabled", lambda _: True)
    else:
        import hashlib
        wheel_resource = artifact_bytes()
        digest = "08104389ac8e4d231831d4b1d7c0a078058565f796d47db8f602c30f0bf72a5c"
        assert hashlib.sha256(wheel_resource).hexdigest() == digest

    captured = []
    active = threading.Event()
    release = threading.Event()

    def run(runtime, engine, **kwargs):
        captured.append((kwargs["rom_id"], kwargs["platform"], kwargs["target"]))
        active.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr(demand, "play", run)
    openssl = shutil.which("openssl")
    if not openssl:
        git = shutil.which("git")
        if git:
            bundled = Path(git).parents[1] / "usr" / "bin" / "openssl.exe"
            if bundled.is_file():
                openssl = str(bundled)
    if not openssl:
        pytest.skip("OpenSSL CLI is required to create a loopback-only disposable test certificate")
    certificate, key = tmp_path / "loopback.crt", tmp_path / "loopback.key"
    subprocess.run([
        openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256",
        "-keyout", str(key), "-out", str(certificate), "-days", "1",
        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
    ], check=True, capture_output=True, timeout=30, cwd=tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    client_context = ssl.create_default_context(cafile=str(certificate))
    client_context.minimum_version = ssl.TLSVersion.TLSv1_2
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    route = "/api/v1/systems/romm-on-demand"
    origin = f"https://127.0.0.1:{httpd.server_port}"
    password = "fixture-long-password"
    service.auth.password_hash = service.auth.hash_password(password)

    def login(credentials):
        conn = http.client.HTTPSConnection("127.0.0.1", httpd.server_port, timeout=3,
                                            context=client_context)
        try:
            conn.connect()
            assert conn.sock.version() in {"TLSv1.2", "TLSv1.3"}
            conn.request("POST", "/api/v1/login", json.dumps(credentials),
                         {"Origin": origin, "Content-Type": "application/json"})
            response = conn.getresponse()
            assert response.status == 200
            set_cookie = response.getheader("Set-Cookie")
            assert ("; Secure" in set_cookie) == ("password" in credentials)
            value = set_cookie.split(";", 1)[0]
            response.read()
            assert value.startswith(SESSION_COOKIE + "=")
            return value
        finally:
            conn.close()

    cookie = login({"password": password})
    other_cookie = login({"password": password})
    assert cookie != other_cookie
    selection = {"game_id": "17", "library_id": "owned-romm"}

    def post(*, headers=None, selection=selection):
        request = {"Origin": origin, "X-ROMarr-Request": "1", "Content-Type": "application/json",
                   "Cookie": cookie, **(headers or {})}
        with_conn = http.client.HTTPSConnection("127.0.0.1", httpd.server_port, timeout=3,
                                            context=client_context)
        try:
            with_conn.request("POST", route, json.dumps(selection), request)
            response = with_conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            with_conn.close()

    def status(job, session=cookie, game="17"):
        query = f"?game_id={game}&library_id=owned-romm&job_id={job}"
        conn = http.client.HTTPSConnection("127.0.0.1", httpd.server_port, timeout=3,
                                            context=client_context)
        try:
            conn.request("GET", route + query, headers={"Cookie": session})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def companion(action, session=cookie, send_origin=origin):
        conn = http.client.HTTPSConnection("127.0.0.1", httpd.server_port, timeout=3,
                                            context=client_context)
        try:
            conn.request("POST", "/api/v1/hub/host-companion", json.dumps({"action": action}),
                         {"Cookie": session, "Origin": send_origin, "X-ROMarr-Request": "1", "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    try:
        if wheel_resource is not None:
            assert post()[0] == 404
            assert not captured
            assert companion("install") == (404, {"error": "Reviewed companion is not available"})
            monkeypatch.setattr(host_companion, "_REVIEWED_PACKAGE_DIGESTS", frozenset({digest}))
            monkeypatch.setattr(host_companion, "read_shipped_artifact", lambda: wheel_resource)
            assert companion("enable")[0] == 409
            assert companion("install", login({"apikey": "test-only-key"}))[0] == 403
            assert companion("install", send_origin="https://localhost:8080")[0] == 403
            assert companion("install")[1]["status"] == "installed"
            assert post()[0] == 404
            assert not captured
            assert companion("enable")[1]["status"] == "enabled"

        assert post(headers={"Cookie": "", "X-Api-Key": "test-only-key"})[0] == 403
        assert post(headers={"Cookie": login({"apikey": "test-only-key"})})[0] == 403
        assert post(headers={"Origin": f"http://127.0.0.1:{httpd.server_port}"})[0] == 403
        assert post(headers={"Origin": "https://localhost:8080"})[0] == 403
        assert post(headers={"X-Forwarded-For": "127.0.0.1"})[0] == 403
        assert post(headers={"Remote-User": "local-admin"})[0] == 403
        assert post(headers={"X-Auth-Request-User": "local-admin"})[0] == 403
        assert post(headers={"Host": f"localhost:{httpd.server_port}"})[0] == 403
        assert post(selection=dict(selection, library_id="different-romm"))[0] == 404
        cfg["url"] = "https://unrelated.example.test"
        assert post()[0] == 404
        cfg["url"] = settings["SERVER"]
        service.account_inbox = object()
        monkeypatch.setattr(httpd.RequestHandlerClass, "_account_identity", lambda _: ("member", "fixture"))
        assert post()[0] == 403
        service.account_inbox = None
        with monkeypatch.context() as blocked:
            blocked.setattr(service, "downloads_allowed", lambda: False)
            assert post()[0] == 403
            assert not captured

        with monkeypatch.context() as blocked:
            def disable_before_worker(job, owner, work):
                blocked.setattr(service, "downloads_allowed", lambda: False)
                assert work() == 1
                return "fixture-job"

            blocked.setattr(host.Launch, "submit", disable_before_worker)
            assert post() == (202, {"state": "active", "job_id": "fixture-job"})
            assert not captured

        code, response = post()
        assert code == 202 and response["state"] == "active"
        job_id = response["job_id"]
        assert len(job_id) == 32
        assert active.wait(3)
        if wheel_resource is not None:
            assert companion("disable")[1]["status"] == "installed"
            assert post()[0] == 404
            assert not release.is_set()
            assert companion("enable")[1]["status"] == "enabled"
        assert status(job_id) == (200, {"state": "active", "job_id": job_id})
        assert status(job_id, session=other_cookie)[0] == 404
        assert status(job_id, game="18")[0] == 404
        assert post()[0] == 409
        assert captured == [(17, "snes", "https://romm.example.test")]
        # A fallback plain server sharing the auth issuer must neither mint
        # a local-play grant nor accept a valid grant from the TLS listener.
        plain = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
        plain_thread = threading.Thread(target=plain.serve_forever, daemon=True)
        plain_thread.start()
        conn = http.client.HTTPConnection("127.0.0.1", plain.server_port, timeout=3)
        plain_origin = f"https://127.0.0.1:{plain.server_port}"
        try:
            conn.request("POST", "/api/v1/login", json.dumps({"password": password}),
                         {"Origin": plain_origin, "Content-Type": "application/json"})
            response = conn.getresponse()
            assert response.status == 200
            ordinary_cookie = response.getheader("Set-Cookie")
            assert "; Secure" not in ordinary_cookie
            assert not service.auth.check_local_play_session(ordinary_cookie.split(";", 1)[0].split("=", 1)[1])
            response.read()
            conn.request("POST", route, json.dumps(selection), {
                "Cookie": cookie, "Origin": plain_origin,
                "X-ROMarr-Request": "1", "Content-Type": "application/json",
            })
            response = conn.getresponse()
            assert response.status == 403
            response.read()
            assert captured == [(17, "snes", "https://romm.example.test")]
        finally:
            conn.close()
            plain.shutdown()
            plain.server_close()
            plain_thread.join()
    finally:
        release.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        service.close()
