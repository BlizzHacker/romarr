"""Send To settings belong to the private data file, not a device or library."""
import http.client
import json
import threading
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

from romarr import builtin_plugins, targets_routes
from romarr.app import ROMarr, make_handler


@contextmanager
def api(service):
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def call(method, suffix, data=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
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
    svc.store.update_settings({builtin_plugins.SETTINGS_KEY: {"attract-mode": True}})
    before = json.loads(state.read_text(encoding="utf-8"))["settings"]
    prepared, changed = threading.Event(), threading.Event()
    save_target = svc.store.save_send_to_settings

    def pause_before_store(slug, entry):
        prepared.set()
        assert changed.wait(5)
        save_target(slug, entry)

    def change_general_settings():
        assert prepared.wait(5)
        svc.store.update_settings({"collection_batch_interval_minutes": 7})
        changed.set()

    monkeypatch.setattr(svc.store, "save_send_to_settings", pause_before_store)
    concurrent_update = threading.Thread(target=change_general_settings, daemon=True)
    concurrent_update.start()
    with api(svc) as call:
        status, saved = call("POST", "save", {**body, "unrelated": "do-not-persist"})
        assert status == 200
        assert saved["saved"] == {
            **{key: value for key, value in body.items() if key != "slug"},
            "options": {"executable": "ra", "args": '"[romfilename]"'},
        }
        assert call("POST", "save", {**body, "destination": ["not text"]})[0] == 400
        assert call("POST", "save", {**body, "options": {"unknown": "ignored?"}})[0] == 400
        assert call("POST", "save", {**body, "slug": "unknown"})[0] == 404
    concurrent_update.join(timeout=5)
    assert changed.is_set() and not concurrent_update.is_alive()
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
