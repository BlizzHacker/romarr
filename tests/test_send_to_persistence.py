"""Send To settings belong to the private data file, not a device or library."""
import http.client
import json
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from http.server import ThreadingHTTPServer

from romarr import builtin_plugins, state_crypto, targets_routes
from romarr.app import ROMarr, make_handler


@contextmanager
def api(service):
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def call(method, suffix, data=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=45)
            try:
                conn.request(method, "/api/v1/targets" + ("/" + suffix if suffix else ""),
                             json.dumps(data) if data is not None else None,
                             {"X-Api-Key": "local-target-fixture", "X-ROMarr-Request": "1"})
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            finally:
                conn.close()

        try:
            yield call
        finally:
            server.shutdown()
            worker.join(timeout=5)


def test_send_to_settings_persist_and_only_send_writes_the_device(tmp_path, monkeypatch):
    state = tmp_path / "data" / "romarr.json"
    library = tmp_path / "library"
    rom = library / "snes" / "Game (USA).sfc"
    rom.parent.mkdir(parents=True)
    rom.write_bytes(b"synthetic rom")
    dest = tmp_path / "card"
    dest.mkdir()
    sentinel = dest / "existing.txt"
    sentinel.write_bytes(b"keep")
    env = {"ROMARR_DATA": str(state), "LIBRARY_PATH": str(library),
           "ROMARR_API_KEY": "local-target-fixture"}
    body = {"slug": "attract-mode", "destination": str(dest), "device_root": "/Games",
            "options": {"executable": "ra"}, "include": ["games", "settings"]}
    svc = ROMarr(env)
    # The scheduler lazily creates this empty table on its first due check.
    # Settle that startup bookkeeping before taking the full-state baseline.
    assert svc.store.list_items("batches") == []
    svc.store.update_settings({builtin_plugins.SETTINGS_KEY: {"attract-mode": True}})
    before = json.loads(state.read_text(encoding="utf-8"))["settings"]
    prepared, changed = threading.Event(), threading.Event()
    save_target = svc.store.save_send_to_settings

    def pause_before_store(slug, entry):
        prepared.set()
        assert changed.wait(35), "the concurrent update did not finish"
        save_target(slug, entry)

    monkeypatch.setattr(svc.store, "save_send_to_settings", pause_before_store)
    with api(svc) as call, ThreadPoolExecutor(max_workers=1) as request:
        sending = request.submit(call, "POST", "save", {**body, "unrelated": "do-not-persist"})
        try:
            assert prepared.wait(30), "the authenticated Save did not reach persistence"
            svc.store.update_settings({"collection_batch_interval_minutes": 7})
        finally:
            changed.set()
        status, saved = sending.result(timeout=45)
        assert status == 200
        assert saved["saved"] == {
            **{key: value for key, value in body.items() if key != "slug"},
            "options": {"executable": "ra", "args": '"[romfilename]"'},
        }
        assert call("POST", "save", {**body, "destination": ["not text"]})[0] == 400
        assert call("POST", "save", {**body, "options": {"unknown": "ignored?"}})[0] == 400
        assert call("POST", "save", {**body, "slug": "unknown"})[0] == 404
    raw = state.read_text(encoding="utf-8")
    assert "local-target-fixture" not in raw and "do-not-persist" not in raw
    persisted = json.loads(raw)
    assert persisted["settings"] == {
        **before, "collection_batch_interval_minutes": 7,
        "send_to": {"attract-mode": saved["saved"]},
    }
    assert sorted(p.name for p in dest.iterdir()) == ["existing.txt"]
    assert list(library.rglob("*.sfc")) == [rom]

    restarted = ROMarr(env)
    monkeypatch.setattr(restarted, "frontend_rows", lambda platform="": [
        {"title": "Game", "platform": "snes", "filename": rom.name, "path": str(rom)}])
    completed = threading.Event()
    target_service = targets_routes.for_service(restarted)
    run = target_service._run

    def mark_completed(*args):
        try:
            run(*args)
        finally:
            completed.set()

    monkeypatch.setattr(target_service, "_run", mark_completed)
    with api(restarted) as call:
        status, data = call("GET", "")
        assert status == 200
        target = next(row for row in data["targets"] if row["slug"] == body["slug"])
        assert target["saved"] == saved["saved"]
        status, plan = call("POST", "plan", {"slug": body["slug"], **target["saved"]})
        assert status == 200 and plan["games"] == 1
        assert sorted(p.name for p in dest.iterdir()) == ["existing.txt"]
        for protected in (library, state.parent):
            assert call("POST", "send", {**body, "destination": str(protected)})[0] == 400
        assert call("POST", "send", {"slug": body["slug"], **target["saved"]})[0] == 200
        assert completed.wait(8)
        assert call("GET", "job")[1]["current"]["state"] == "finished"
    assert (dest / "roms" / "snes" / rom.name).read_bytes() == b"synthetic rom"
    assert "executable           ra" in (dest / "emulators" / "snes.cfg").read_text()
    assert sentinel.read_bytes() == b"keep"
    assert list(library.rglob("*")) == [rom.parent, rom]
    assert json.loads(state.read_text(encoding="utf-8"))["settings"]["send_to"] == {"attract-mode": target["saved"]}



def test_catalogue_never_returns_a_save_that_rolls_back(tmp_path, monkeypatch):
    state = tmp_path / "romarr.json"
    env = {"ROMARR_DATA": str(state), "ROMARR_API_KEY": "local-target-fixture"}
    svc = ROMarr(env)
    svc.store.update_settings({builtin_plugins.SETTINGS_KEY: {"attract-mode": True}})
    body = {"slug": "attract-mode", "destination": "old"}
    writing, reading, fail = threading.Event(), threading.Event(), threading.Event()
    snapshot = svc.store.settings_snapshot

    def fail_write(*args, **kwargs):
        writing.set()
        assert fail.wait(35), "did not release the synthetic write"
        raise OSError("synthetic pre-replace failure")

    def flag_snapshot(*keys):
        reading.set()
        return snapshot(*keys)

    with api(svc) as call, ThreadPoolExecutor(max_workers=2) as requests:
        assert call("POST", "save", body)[0] == 200
        original = state.read_bytes()
        monkeypatch.setattr(svc.store, "_write_state", fail_write)
        monkeypatch.setattr(svc.store, "settings_snapshot", flag_snapshot)
        saving = requests.submit(call, "POST", "save", {**body, "destination": "uncommitted"})
        try:
            assert writing.wait(30)
            catalogue = requests.submit(call, "GET", "")
            assert reading.wait(30)
        finally:
            fail.set()
        assert saving.result(timeout=45)[0] == 500
        code, data = catalogue.result(timeout=45)
        assert code == 200
        assert next(row for row in data["targets"] if row["slug"] == body["slug"])["saved"]["destination"] == "old"
    assert state.read_bytes() == original


@pytest.mark.skipif(os.name != "posix", reason="encrypted state needs POSIX private keys")
def test_encrypted_directory_sync_failure_keeps_visible_state(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    state = tmp_path / "state" / "romarr.json"
    keys = tmp_path / "vault"
    state_crypto.create_key(keys)
    env = {"ROMARR_DATA": str(state), "ROMARR_API_KEY": "local-target-fixture",
           "ROMARR_ENCRYPT_STATE": "1", "ROMARR_KEYS_DIR": str(keys)}
    svc = ROMarr(env)
    svc.store.update_settings({builtin_plugins.SETTINGS_KEY: {"attract-mode": True}})
    body = {"slug": "attract-mode", "destination": "old"}
    with api(svc) as call:
        assert call("POST", "save", body)[0] == 200
        before = state.read_bytes()
        fsync = os.fsync

        def fail_directory_sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("synthetic directory fsync failure after replacement")
            return fsync(fd)

        with monkeypatch.context() as fault:
            fault.setattr(os, "fsync", fail_directory_sync)
            status, message = call("POST", "save", {**body, "destination": "new-visible"})
        assert status == 503 and "storage could not confirm" in message["error"]

        def destination(data):
            return next(row for row in data["targets"] if row["slug"] == body["slug"])["saved"]["destination"]
        code, data = call("GET", "")
        assert code == 200 and destination(data) == "new-visible"
    encrypted = state.read_bytes()
    assert encrypted != before and b"new-visible" not in encrypted
    with api(ROMarr(env)) as restarted:
        code, data = restarted("GET", "")
        assert code == 200 and destination(data) == "new-visible"
        assert restarted("POST", "save", {**body, "destination": "retry-confirmed"})[0] == 200
    with api(ROMarr(env)) as reopened:
        code, data = reopened("GET", "")
        assert code == 200 and destination(data) == "retry-confirmed"
