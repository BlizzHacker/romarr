"""Handheld Sync as a plugin: its switch, routes, presets, jobs and health."""

import time

import pytest

from romarr import builtin_plugins, handheld_routes, handheld_sync
from romarr.store import Store


KEY = "10.0.0.5 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEXAMPLEKEYEXAMPLEKEY"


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
           ("project-rom", {"name": "x", "mapping": "roms-batocera", "disc_dir": "media"}),
           ("project-rom", {"name": "x", "mapping": "roms-batocera", "disc_dir": "../d"}),
           ("deploy-rom", {"name": "d", "source": "RG", "remote_path": "/roms",
                           "endpoints": {"lan": {"host": "-oProxyCommand=x"}}}),
           ("deploy-rom", {"name": "d", "source": "RG", "remote_path": "/roms", "endpoints": {}}),
           ("deploy-rom", {"name": "d", "source": "RG", "remote_path": "/roms",
                           "endpoints": {"lan": {"host": "10.0.0.5"}}}),  # no host key
           ("deploy-rom", {"name": "d", "source": "RG", "remote_path": "/roms", "known_hosts": KEY,
                           "endpoints": {"lan": {"host": "10.0.0.5"}}, "max_delete": -1}),
           ("nope", {"name": "x"})]
    for kind, preset in bad:
        code, _ = post(svc, "/api/v1/handheld/presets/save", {"kind": kind, "preset": preset})
        assert code == 400, (kind, preset)


def test_deploy_preset_password_is_never_returned(svc, monkeypatch):
    on(svc)
    monkeypatch.setattr(handheld_sync, "obscure", lambda p: "OBSCURED-" + p[::-1])
    preset = {"name": "home", "source": "RG35XX", "user": "root", "remote_path": "/userdata/roms",
              "endpoints": {"lan": {"host": "10.0.0.5", "port": 22}}, "known_hosts": KEY, "password": "hunter2"}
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
    (root / "Dev" / hp.STAGE_DIR).mkdir(parents=True)
    (root / "Dev" / "gba").mkdir(parents=True)
    ours = root / "Dev" / hp.STAGE_DIR / "0123abcd.hs-tmp"
    ours.write_text("x")
    theirs = [root / "Dev" / "notes.hs-tmp", root / "Dev" / "gba" / ".notes.hs-tmp",
              root / "Other" / ".x.hs-tmp"]
    theirs[2].parent.mkdir()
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


def test_a_reset_job_keeps_the_slot_until_its_worker_stops(svc):
    import threading
    sync = on(svc)
    gate, seen = threading.Event(), {}

    def slow(job):
        cancel = sync._cancel_for(job)
        gate.wait(5)
        seen["cancelled"] = cancel.is_set()

    sync.start("slow", slow)
    assert post(svc, "/api/v1/handheld/job/reset", {})[1]["finishing"] is True
    code, body = post(svc, "/api/v1/handheld/audit", {"audit": "duplicates"})
    assert code == 409 and "still finishing" in body["error"]
    gate.set()
    for _ in range(200):
        if not any(w.is_alive() for w in sync._workers):
            break
        time.sleep(0.02)
    assert seen["cancelled"] is True
    assert post(svc, "/api/v1/handheld/audit", {"audit": "duplicates"})[0] == 200
    assert wait(sync)["state"] == "done"
    assert sync.job()["history"][1]["state"] == "reset"


def test_a_push_that_did_not_work_is_failed_with_its_details(svc):
    sync = on(svc)
    sync.start("Push x", lambda job: {"ok": False, "exit_code": 3, "errors": ["denied"]},
               fail_when_not_ok=True)
    job = wait(sync)
    assert job["state"] == "failed" and job["message"] == "denied"
    assert job["result"]["exit_code"] == 3
    sync.start("Test x", lambda job: {"ok": False, "steps": [
        {"step": "list", "ok": False, "detail": "host key mismatch"}]}, fail_when_not_ok=True)
    assert "host key mismatch" in wait(sync)["message"]


def test_settings_that_cannot_be_written_are_not_reported_saved(svc, tmp_path, monkeypatch):
    sync = on(svc)
    assert post(svc, "/api/v1/handheld/settings", {"projections_root": str(tmp_path / "P"),
                                                     "romm_api_token": "old"})[0] == 200

    def full(*, raise_on_error=False):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(svc.store, "save", full)
    code, body = post(svc, "/api/v1/handheld/settings", {"projections_root": str(tmp_path / "Q"),
                                                           "romm_api_token": "new"})
    assert code == 500 and "could not be saved" in body["error"]
    assert sync.settings["projections_root"] == str(tmp_path / "P")
    assert sync.secrets.get("romm:api_token") == "old"


def test_the_general_settings_save_leaves_handheld_settings_alone(svc):
    from romarr import app
    assert "handheld_sync" in app.SERVER_OWNED_SETTINGS


def test_a_bad_new_password_leaves_a_renamed_preset_as_it_was(svc, monkeypatch):
    sync = on(svc)
    monkeypatch.setattr(handheld_sync, "obscure", lambda p: "OBSCURED")
    preset = {"name": "home", "source": "RG35XX", "user": "root", "remote_path": "/userdata/roms",
              "endpoints": {"lan": {"host": "10.0.0.5", "port": 22}}, "known_hosts": KEY, "password": "one"}
    assert post(svc, "/api/v1/handheld/presets/save", {"kind": "deploy-rom", "preset": preset})[0] == 200
    renamed = {**preset, "name": "away", "password": "two\nlines"}
    code, body = post(svc, "/api/v1/handheld/presets/save",
                      {"kind": "deploy-rom", "preset": renamed, "previous_name": "home"})
    assert code == 400 and "line break" in body["error"]
    assert sync.preset("deploy-rom", "home") and sync.secrets.has("deploy-rom:home")
    code, _ = post(svc, "/api/v1/handheld/presets/password",
                   {"kind": "deploy-rom", "name": "home", "password": "a\nb"})
    assert code == 400 and sync.secrets.get("deploy-rom:home") == "OBSCURED"


def test_a_half_made_collection_is_reported_with_its_id(svc):
    sync = on(svc)

    def fail(cid, ids):
        raise handheld_sync.RommError("RomM answered 503")

    svc.fake.add_to_collection = fail
    sync.catalogue()
    assert sync._catalogue is not None
    post(svc, "/api/v1/handheld/tools",
         {"tool": "build-create", "expression": {"collection": "Favourites"}, "name": "New"})
    job = wait(sync)
    assert job["state"] == "failed" and "(id 7)" in job["message"]
    assert sync._catalogue is None


def test_a_catalogue_read_overtaken_by_a_change_is_not_kept(svc):
    sync = on(svc)
    original = svc.fake.collections

    def changed_meanwhile():
        sync._forget_catalogue()
        return original()

    svc.fake.collections = changed_meanwhile
    assert sync.catalogue()["roms"]
    assert sync._catalogue is None
    svc.fake.collections = original
    sync.catalogue()
    assert sync._catalogue is not None


def test_protected_folders_do_not_count_as_coverage(svc, tmp_path):
    sync = on(svc)
    sync.mappings.save("roms-custom", "gba\tsaves\n")
    preset = {"name": "P", "mapping": "roms-custom", "platforms": {"mode": "all"}}
    assert post(svc, "/api/v1/handheld/presets/save", {"kind": "project-rom", "preset": preset})[0] == 200
    assert sync._projected_ids(sync.catalogue()) == set()


def test_a_damaged_manifest_fails_the_health_check(svc, tmp_path):
    from romarr import handheld_projection as hp
    sync = on(svc)
    root = tmp_path / "Projections"
    assert post(svc, "/api/v1/handheld/settings", {"projections_root": str(root)})[0] == 200
    (root / "Dev").mkdir(parents=True)
    (root / "Dev" / hp.ROM_MANIFEST).write_text('{"files": []}')
    checks = {c["check"]: c for c in sync.health()["checks"]}
    assert checks["Projections"]["state"] == "fail" and "Dev/" in checks["Projections"]["detail"]
    (root / "Dev" / hp.ROM_MANIFEST).write_text('{"files": {}}')
    (root / "Dev" / hp.BIOS_MANIFEST).write_bytes(b"\xff")  # a good ROM manifest hides nothing
    checks = {c["check"]: c for c in sync.health()["checks"]}
    assert checks["Projections"]["state"] == "fail"


def test_a_renamed_preset_keeps_its_old_password_if_the_new_one_cannot_be_saved(svc, monkeypatch):
    sync = on(svc)
    monkeypatch.setattr(handheld_sync, "obscure", lambda p: "OBSCURED-" + p)
    preset = {"name": "home", "source": "RG35XX", "user": "root", "remote_path": "/userdata/roms",
              "endpoints": {"lan": {"host": "10.0.0.5", "port": 22}}, "known_hosts": KEY,
              "password": "one"}
    assert post(svc, "/api/v1/handheld/presets/save", {"kind": "deploy-rom", "preset": preset})[0] == 200
    real_set = sync.secrets.set

    def failing_set(key, value):
        if value:
            raise OSError(28, "No space left on device")
        real_set(key, value)

    monkeypatch.setattr(sync.secrets, "set", failing_set)
    code, _ = post(svc, "/api/v1/handheld/presets/save",
                   {"kind": "deploy-rom", "preset": {**preset, "name": "away", "password": "two"},
                    "previous_name": "home"})
    assert code == 500
    assert sync.secrets.get("deploy-rom:home") == "OBSCURED-one"
    assert sync.preset("deploy-rom", "home")
    assert not (sync._preset_dir("deploy-rom") / "away.json").exists()


def test_a_preset_cannot_be_renamed_onto_another(svc, monkeypatch):
    sync = on(svc)
    monkeypatch.setattr(handheld_sync, "obscure", lambda p: "OBSCURED-" + p)
    base = {"source": "RG35XX", "user": "root", "remote_path": "/userdata/roms",
            "endpoints": {"lan": {"host": "10.0.0.5", "port": 22}}, "known_hosts": KEY}
    for name, pw in (("home", "one"), ("away", "two")):
        assert post(svc, "/api/v1/handheld/presets/save",
                    {"kind": "deploy-rom", "preset": {**base, "name": name, "password": pw}})[0] == 200
    code, body = post(svc, "/api/v1/handheld/presets/save",
                      {"kind": "deploy-rom", "preset": {**base, "name": "away", "password": "three"},
                       "previous_name": "home"})
    assert code == 400 and "already exists" in body["error"]
    assert sync.secrets.get("deploy-rom:away") == "OBSCURED-two"
    assert sync.secrets.get("deploy-rom:home") == "OBSCURED-one"
    assert sync.preset("deploy-rom", "away") and sync.preset("deploy-rom", "home")


def test_hardlink_probe_reports_a_filesystem_without_hardlinks(tmp_path, monkeypatch):
    from romarr import handheld_sync
    assert handheld_sync.hardlinks_work(tmp_path) in (True, False)
    assert list(tmp_path.iterdir()) == []  # the probe cleans up after itself

    def no_links(*a, **k):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(handheld_sync.os, "link", no_links)
    assert handheld_sync.hardlinks_work(tmp_path) is False
    assert list(tmp_path.iterdir()) == []


def test_health_probes_hardlinks_only_inside_an_existing_projections_folder(svc, tmp_path, monkeypatch):
    """The health check may make one test link in the projections folder it
    owns, and never writes into that folder's parent before the folder exists."""
    sync = on(svc)
    parent = tmp_path / "Shared"
    parent.mkdir()
    (parent / "user-file.txt").write_text("mine")
    assert post(svc, "/api/v1/handheld/settings", {"projections_root": str(parent / "Projections")})[0] == 200
    probed = []
    real = handheld_sync.hardlinks_work

    def spy(folder):
        probed.append(folder)
        return real(folder)

    monkeypatch.setattr(handheld_sync, "hardlinks_work", spy)
    sync.health()
    assert probed == []
    assert sorted(p.name for p in parent.iterdir()) == ["user-file.txt"]
    (parent / "Projections").mkdir()
    sync.health()
    assert probed == [parent / "Projections"]
    assert list((parent / "Projections").iterdir()) == []
