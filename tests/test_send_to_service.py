"""The send-to service and routes, against a stand-in for ROMarr's service."""

from __future__ import annotations

import http.client
import json
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from romarr import builtin_plugins, targets_routes
from romarr.app import ROMarr, make_handler
from romarr.targets.service import SETTINGS_KEY


class Store:
    def __init__(self, root: Path):
        self.path = root / "data" / "romarr.db"
        self.path.parent.mkdir(parents=True)
        self.settings: dict = {}

    def update_settings(self, patch):
        self.settings.update(patch)
        return self.settings

    def settings_snapshot(self, *keys):
        from copy import deepcopy
        return {key: deepcopy(self.settings[key]) for key in keys if key in self.settings}

    def save_send_to_settings(self, slug, entry):
        self.settings.setdefault(SETTINGS_KEY, {})[slug] = entry


class Service:
    def __init__(self, root: Path):
        self.store = Store(root)
        self.library = root / "library"
        (self.library / "snes").mkdir(parents=True)
        rom = self.library / "snes" / "Game (USA).sfc"
        rom.write_bytes(b"rom")
        self.rows = [{"title": "Game", "platform": "snes", "filename": rom.name, "path": str(rom)}]

    def frontend_rows(self, platform=""):
        return [r for r in self.rows if not platform or r["platform"] == platform]

    def bios_folder(self):
        return None

    def _library_roots(self):
        return [self.library]


@pytest.fixture()
def service(tmp_path):
    svc = Service(tmp_path)
    svc.store.settings[builtin_plugins.SETTINGS_KEY] = {"attract-mode": True}
    return svc


def _wait(send_to):
    for _ in range(200):
        job = send_to.job()["current"]
        if job and job["state"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("send did not finish")


def test_a_switched_off_target_answers_404(tmp_path):
    svc = Service(tmp_path)
    code, body = targets_routes.post_route(svc, "/api/v1/targets/plan", {"slug": "attract-mode"})
    assert code == 404 and "switched off" in body["error"]
    code, body = targets_routes.get_route(svc, "/api/v1/targets", {})
    assert code == 200
    card = next(t for t in body["targets"] if t["slug"] == "attract-mode")
    assert card["enabled"] is False


def test_save_preview_send_and_job(service, tmp_path, monkeypatch):
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "http-state" / "romarr.json"),
                  "LIBRARY_PATH": str(service.library),
                  "ROMARR_API_KEY": "local-target-fixture"})
    svc.store.update_settings({builtin_plugins.SETTINGS_KEY: {"attract-mode": True}})
    worker_started, release_worker, worker_finished = (threading.Event() for _ in range(3))
    send_to = targets_routes.for_service(service)
    monkeypatch.setattr(targets_routes, "for_service", lambda _: send_to)
    run = send_to._run

    def gated_run(*args):
        worker_started.set()
        try:
            assert release_worker.wait(timeout=10)
            run(*args)
        finally:
            worker_finished.set()

    monkeypatch.setattr(send_to, "_run", gated_run)
    dest = tmp_path / "card"
    dest.mkdir()
    body = {"slug": "attract-mode", "destination": str(dest), "options": {"executable": "ra"}}
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc)) as server:
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        def call(method, suffix, payload=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request(method, "/api/v1/targets/" + suffix,
                             json.dumps(payload) if payload is not None else None,
                             {"X-Api-Key": "local-target-fixture", "X-ROMarr-Request": "1"})
                response = conn.getresponse()
                result = json.loads(response.read())
                assert response.status == 200, result
                return result
            finally:
                conn.close()

        try:
            call("POST", "save", body)
            assert service.store.settings[SETTINGS_KEY]["attract-mode"]["options"]["executable"] == "ra"
            assert call("POST", "plan", body)["games"] == 1
            assert call("POST", "send", body)["job"]["state"] == "running"
            assert worker_started.wait(timeout=5)
            assert call("GET", "job")["current"]["state"] == "running"
            release_worker.set()
            assert worker_finished.wait(timeout=10)
            job = call("GET", "job")["current"]
            assert job["state"] == "finished", job
        finally:
            release_worker.set()
            server.shutdown()
            server_thread.join(timeout=5)
    assert (dest / "roms" / "snes" / "Game (USA).sfc").read_bytes() == b"rom"
    assert "executable           ra" in (dest / "emulators" / "snes.cfg").read_text()


def test_send_refuses_the_library_and_bad_input(service, tmp_path):
    code, body = targets_routes.post_route(service, "/api/v1/targets/send",
                                           {"slug": "attract-mode",
                                            "destination": str(service.library / "snes")})
    assert code == 400
    code, body = targets_routes.post_route(service, "/api/v1/targets/plan",
                                           {"slug": "attract-mode", "include": ["everything"]})
    assert code == 400
    code, body = targets_routes.post_route(service, "/api/v1/targets/plan",
                                           {"slug": "attract-mode", "options": {"nope": 1}})
    assert code == 400


def test_bundle_is_a_zip(service):
    code, (name, data) = targets_routes.bundle_route(service, {"slug": "attract-mode"})
    assert code == 200 and name == "romarr-attract-mode.zip" and data[:2] == b"PK"

def test_attract_send_uses_the_windows_path_seen_by_the_device(service, tmp_path):
    dest = tmp_path / "card"
    dest.mkdir()
    payload = {"slug": "attract-mode", "destination": str(dest), "device_root": "D:\\Attract"}
    code, _ = targets_routes.post_route(service, "/api/v1/targets/send", payload)
    assert code == 200
    assert _wait(targets_routes.for_service(service))["state"] == "finished"
    cfg = (dest / "emulators" / "snes.cfg").read_text(encoding="utf-8")
    assert "rompath              D:\\Attract\\roms\\snes" in cfg
    assert (dest / "roms" / "snes" / "Game (USA).sfc").read_bytes() == b"rom"


def test_send_leaves_device_untouched_when_library_cannot_be_verified(service, tmp_path, monkeypatch):
    dest = tmp_path / "card"
    dest.mkdir()
    def unavailable():
        raise OSError("mock library inventory failure")
    monkeypatch.setattr(service, "_library_roots", unavailable)
    code, body = targets_routes.post_route(service, "/api/v1/targets/send",
                                          {"slug": "attract-mode", "destination": str(dest)})
    assert code == 503
    assert "no files were sent" in body["error"]
    assert list(dest.iterdir()) == []
