"""Handheld Sync as a plugin: its switch, routes, presets, jobs and health."""

import time

import pytest

from romarr import builtin_plugins, handheld_routes, handheld_sync
from romarr.store import Store


class FakeRomm:
    configured = True

    def __init__(self):
        self.created = []

    def version(self):
        return "5.6.0"

    def platforms(self):
        return [{"id": 1, "slug": "gba"}]

    def roms(self, progress=None):
        return [{"id": 1, "platform_slug": "gba", "platform_fs_slug": "gba", "fs_path": "roms/gba",
                 "fs_name": "a.gba", "name": "A"}]

    def collections(self):
        return [{"key": "manual:1", "id": 1, "name": "Favourites", "rom_ids": [1]}]

    def firmware(self, platforms=None):
        return []

    def create_collection(self, name, description=""):
        self.created.append(name)
        return {"id": 7, "name": name}

    def add_to_collection(self, cid, ids):
        return len(list(ids))


class Service:
    def __init__(self, tmp_path):
        self.store = Store(tmp_path / "romarr.json")
        self.library = tmp_path / "lib"
        (self.library / "roms" / "gba").mkdir(parents=True)
        (self.library / "roms" / "gba" / "a.gba").write_bytes(b"a")
        self.romm = None


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    service = Service(tmp_path)
    fake = FakeRomm()
    monkeypatch.setattr(handheld_sync.HandheldSync, "romm", lambda self: fake)
    service.fake = fake
    return service


def wait(sync):
    for _ in range(200):
        job = sync.job()["job"]
        if job and job["state"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_plugin_is_off_until_switched_on(svc):
    code, body = handheld_routes.get_route(svc, "/api/v1/handheld/status", {})
    assert code == 404 and "switched off" in body["error"]
    assert handheld_routes.builtin_catalogue(svc)["plugins"][0]["enabled"] is False
    assert handheld_routes.builtin_toggle(svc, {"slug": "handheld-sync", "enabled": "yes"})[0] == 400
    assert handheld_routes.builtin_toggle(svc, {"slug": "nope", "enabled": True})[0] == 404
    code, body = handheld_routes.builtin_toggle(svc, {"slug": "handheld-sync", "enabled": True})
    assert code == 200 and body["enabled"] and "RetroBridge" in body["credit"]
    assert svc.store.settings["builtin_plugins"] == {"handheld-sync": True}
    code, body = handheld_routes.get_route(svc, "/api/v1/handheld/status", {})
    assert code == 200 and "onion" in body["profiles"]


def test_set_enabled_does_not_touch_live_settings():
    settings = {}
    assert builtin_plugins.set_enabled(settings, "handheld-sync", True) == {"handheld-sync": True}
    assert settings == {}


def on(svc):
    handheld_routes.builtin_toggle(svc, {"slug": "handheld-sync", "enabled": True})
    return handheld_sync.get(svc)


def post(svc, path, body):
    return handheld_routes.post_route(svc, path, body)


def test_projection_job_end_to_end(svc, tmp_path):
    sync = on(svc)
    code, _ = post(svc, "/api/v1/handheld/settings", {"projections_root": str(tmp_path / "Projections")})
    assert code == 200
    assert post(svc, "/api/v1/handheld/settings", {"projections_root": "relative"})[0] == 400
    preset = {"name": "RG35XX", "mapping": "roms-batocera", "platforms": {"mode": "all"}}
    code, body = post(svc, "/api/v1/handheld/presets/save", {"kind": "project-rom", "preset": preset})
    assert code == 200, body
    code, body = post(svc, "/api/v1/handheld/project", {"name": "RG35XX", "apply": True})
    assert code == 200
    job = wait(sync)
    assert job["state"] == "done", job
    assert job["result"]["adds"] == 1 and job["result"]["applied"]["written"] == 1
    assert (tmp_path / "Projections" / "RG35XX" / "gba" / "a.gba").exists()
    health = sync.health()
    states = {c["check"]: c["state"] for c in health["checks"]}
    assert states["RomM"] == "ok" and states["Hardlinks"] == "ok" and len(states) == 8


def test_a_second_job_waits_its_turn(svc):
    sync = on(svc)
    gate = __import__("threading").Event()
    sync.start("slow", lambda job: gate.wait(5))
    code, body = post(svc, "/api/v1/handheld/audit", {"audit": "duplicates"})
    assert code == 409 and "slow" in body["error"]
    assert post(svc, "/api/v1/handheld/purge", {})[0] == 409
    gate.set()
    wait(sync)
    assert post(svc, "/api/v1/handheld/job/reset", {})[0] == 200


def test_bad_presets_are_refused(svc):
    on(svc)
    bad = [("project-rom", {"name": "x", "mapping": "roms-nope"}),
           ("project-rom", {"name": "../x", "mapping": "roms-esde"}),
           ("deploy-rom", {"name": "d", "source": "RG", "remote_path": "/roms",
                           "endpoints": {"lan": {"host": "-oProxyCommand=x"}}}),
           ("deploy-rom", {"name": "d", "source": "RG", "remote_path": "/roms", "endpoints": {}}),
           ("nope", {"name": "x"})]
    for kind, preset in bad:
        code, _ = post(svc, "/api/v1/handheld/presets/save", {"kind": kind, "preset": preset})
        assert code == 400, (kind, preset)


def test_deploy_preset_password_is_never_returned(svc, monkeypatch):
    on(svc)
    monkeypatch.setattr(handheld_sync, "obscure", lambda p: "OBSCURED-" + p[::-1])
    preset = {"name": "home", "source": "RG35XX", "user": "root", "remote_path": "/userdata/roms",
              "endpoints": {"lan": {"host": "10.0.0.5", "port": 22}}, "password": "hunter2"}
    assert post(svc, "/api/v1/handheld/presets/save", {"kind": "deploy-rom", "preset": preset})[0] == 200
    listed = handheld_routes.get_route(svc, "/api/v1/handheld/presets", {})[1]
    text = repr(listed)
    assert "hunter2" not in text and "OBSCURED" not in text
    assert listed["deploy-rom"][0]["password_set"] is True
    code, body = post(svc, "/api/v1/handheld/presets/copy",
                       {"kind": "deploy-rom", "name": "home", "to_kind": "deploy-bios",
                        "new_name": "home bios", "remote_path": "/userdata/bios"})
    assert code == 200
    sync = handheld_sync.get(svc)
    assert sync.preset("deploy-bios", "home bios")["remote_path"] == "/userdata/bios"
    assert sync.secrets.has("deploy-bios:home bios")


def test_collection_builder_creates_a_romm_collection(svc):
    sync = on(svc)
    body = {"tool": "build-create", "expression": {"collection": "Favourites"}, "name": "Favourites"}
    post(svc, "/api/v1/handheld/tools", body)
    assert "already has" in wait(sync)["message"]
    body["name"] = "Pocket picks"
    post(svc, "/api/v1/handheld/tools", body)
    job = wait(sync)
    assert job["state"] == "done" and job["result"]["created"]["roms"] == 1
    assert svc.fake.created == ["Pocket picks"]


def test_purge_waits_for_jobs_and_keeps_other_files(svc, tmp_path):
    import threading
    from romarr import handheld_projection as hp
    sync = on(svc)
    root = tmp_path / "Projections"
    assert post(svc, "/api/v1/handheld/settings", {"projections_root": str(root)})[0] == 200
    (root / "Dev" / "gba").mkdir(parents=True)
    (root / "Dev" / hp.ROM_MANIFEST).write_text("{}")
    ours = root / "Dev" / "gba" / ".Game.gba.hs-tmp"
    ours.write_text("x")
    theirs = [root / "Dev" / "notes.hs-tmp", root / "Other" / ".x.hs-tmp"]
    theirs[1].parent.mkdir()
    for path in theirs:
        path.write_text("keep")
    gate = threading.Event()
    sync.start("slow", lambda job: gate.wait(5))
    assert post(svc, "/api/v1/handheld/job/reset", {})[0] == 200
    assert post(svc, "/api/v1/handheld/purge", {})[0] == 409  # reset, but still writing
    gate.set()
    for _ in range(200):
        if not any(w.is_alive() for w in sync._workers):
            break
        time.sleep(0.02)
    code, body = post(svc, "/api/v1/handheld/purge", {})
    assert code == 200 and body["temp_files_removed"] == 1
    assert not ours.exists() and all(p.read_text() == "keep" for p in theirs)


def test_hardlink_probe_reports_a_filesystem_without_hardlinks(tmp_path, monkeypatch):
    from romarr import handheld_sync
    assert handheld_sync.hardlinks_work(tmp_path) in (True, False)
    assert list(tmp_path.iterdir()) == []  # the probe cleans up after itself

    def no_links(*a, **k):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(handheld_sync.os, "link", no_links)
    assert handheld_sync.hardlinks_work(tmp_path) is False
    assert list(tmp_path.iterdir()) == []
