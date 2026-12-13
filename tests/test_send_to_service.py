"""The send-to service and routes, against a stand-in for ROMarr's service."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from romarr import builtin_plugins, targets_routes
from romarr.targets.service import SETTINGS_KEY


class Store:
    def __init__(self, root: Path):
        self.path = root / "data" / "romarr.db"
        self.path.parent.mkdir(parents=True)
        self.settings: dict = {}

    def update_settings(self, patch):
        self.settings.update(patch)
        return self.settings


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


def test_save_preview_send_and_job(service, tmp_path):
    dest = tmp_path / "card"
    dest.mkdir()
    body = {"slug": "attract-mode", "destination": str(dest), "options": {"executable": "ra"}}
    code, saved = targets_routes.post_route(service, "/api/v1/targets/save", body)
    assert code == 200
    assert service.store.settings[SETTINGS_KEY]["attract-mode"]["options"]["executable"] == "ra"
    code, preview = targets_routes.post_route(service, "/api/v1/targets/plan", body)
    assert code == 200 and preview["games"] == 1
    code, started = targets_routes.post_route(service, "/api/v1/targets/send", body)
    assert code == 200 and started["job"]["state"] == "running"
    job = _wait(targets_routes.for_service(service))
    assert job["state"] == "finished", job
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
