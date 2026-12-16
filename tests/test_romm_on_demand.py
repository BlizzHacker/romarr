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
    captured = []
    active = threading.Event()
    release = threading.Event()

    def run(runtime, engine, **kwargs):
        captured.append((kwargs["rom_id"], kwargs["platform"], kwargs["target"]))
        active.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr(demand, "play", run)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    route = "/api/v1/systems/romm-on-demand"
    origin = f"http://127.0.0.1:{httpd.server_port}"
    password = "fixture-long-password"
    service.auth.password_hash = service.auth.hash_password(password)

    def login(credentials):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
        try:
            conn.request("POST", "/api/v1/login", json.dumps(credentials),
                         {"Origin": origin, "Content-Type": "application/json"})
            response = conn.getresponse()
            assert response.status == 200
            value = response.getheader("Set-Cookie").split(";", 1)[0]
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
        with_conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
        try:
            with_conn.request("POST", route, json.dumps(selection), request)
            response = with_conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            with_conn.close()

    def status(job, session=cookie, game="17"):
        query = f"?game_id={game}&library_id=owned-romm&job_id={job}"
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
        try:
            conn.request("GET", route + query, headers={"Cookie": session})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    try:
        assert post(headers={"Cookie": "", "X-Api-Key": "test-only-key"})[0] == 403
        assert post(headers={"Cookie": login({"apikey": "test-only-key"})})[0] == 403
        assert post(headers={"Origin": "http://localhost:8080"})[0] == 403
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
        assert status(job_id) == (200, {"state": "active", "job_id": job_id})
        assert status(job_id, session=other_cookie)[0] == 404
        assert status(job_id, game="18")[0] == 404
        assert post()[0] == 409
        assert captured == [(17, "snes", "https://romm.example.test")]
    finally:
        release.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        service.close()
