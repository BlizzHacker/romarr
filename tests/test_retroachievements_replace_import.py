"""A verified download for a game already in the library replaces the old file."""

import hashlib
import threading
from http.server import ThreadingHTTPServer
from xml.sax.saxutils import quoteattr

import pytest
import requests

from romarr.app import QueueItem, ROMarr, make_handler
from romarr.dat import DatIndex, parse_dat

USA = bytes(range(256)) * 32
REV1 = bytes(reversed(range(256))) * 32


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Alien 3", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def _service(tmp_path):
    lib = tmp_path / "roms"
    (lib / "snes").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    return svc, lib


@pytest.fixture
def service(tmp_path):
    svc, lib = _service(tmp_path)
    old = lib / "snes" / "Alien 3 (USA) (Rev 1).sfc"
    old.write_bytes(REV1)
    rescans = []
    svc._rescan_library = lambda *a, **k: rescans.append(old.exists())
    return svc, lib, old, rescans, tmp_path


def sweep(svc, tmp_path, data):
    folder = tmp_path / "dl"
    folder.mkdir(exist_ok=True)
    drop = folder / "Alien 3 (USA).sfc"
    drop.write_bytes(data)
    item = QueueItem(game="Alien 3", platform="snes", release="Alien 3", indexer="x",
                     seeders=1, state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    svc._import_finished()
    return item


def kinds(svc):
    return [(e["kind"], e["detail"]) for e in svc.store.history(500) if e["game"] == "Alien 3"]


def test_a_verified_download_replaces_the_old_file_before_the_rescan(service):
    svc, lib, old, rescans, tmp = service
    code, out = svc.request_replacement("Alien 3", "snes", str(old), [md5(USA)])
    assert code == 200 and out["replaces"] == str(old.resolve())
    item = sweep(svc, tmp, USA)
    assert item.state == "imported"
    assert not old.exists(), "the old file is retired"
    assert (lib / "snes" / "Alien 3 (USA).sfc").read_bytes() == USA, "the new file is kept"
    assert rescans == [False], "the library rescans once, after the old file is gone"
    assert any(k == "replaced" and str(old.resolve()) in d for k, d in kinds(svc)), "History says so"
    assert not svc.store.wants("Alien 3", "snes"), "the request is fulfilled"


def test_a_wrong_download_leaves_the_old_file_in_place(service):
    svc, lib, old, rescans, tmp = service
    svc.request_replacement("Alien 3", "snes", str(old), [md5(USA)])
    item = sweep(svc, tmp, b"\x01" * 8192)
    assert item.state == "import-failed" and item.release_fault is True
    assert old.read_bytes() == REV1, "the old file is untouched"
    assert not (lib / "snes" / "Alien 3 (USA).sfc").exists()
    assert rescans == [] and not any(k == "replaced" for k, _ in kinds(svc))
    assert svc.store.replaces("Alien 3", "snes") == str(old.resolve()), "still wanted as a replacement"


def test_a_request_changed_during_the_import_is_not_retired(service):
    """The import verified request A; request B replaced it before retirement."""
    svc, lib, old, rescans, tmp = service
    other = lib / "snes" / "Alien 3 (Japan).sfc"
    other.write_bytes(b"\x02" * 8192)
    svc.request_replacement("Alien 3", "snes", str(old), [md5(USA)])
    build = svc._retroachievements_import_check

    def racing(platform, queue_item):
        check = build(platform, queue_item)

        def run(path):
            renamed = check(path)
            svc.request_replacement("Alien 3", "snes", str(other), [md5(b"\x03" * 8192)])
            return renamed
        return run

    svc._retroachievements_import_check = racing
    sweep(svc, tmp, USA)
    assert other.exists() and old.exists(), "neither file is deleted on another request's check"
    assert svc.store.replaces("Alien 3", "snes") == str(other.resolve()), "request B stays wanted"
    assert any(k == "failed" and "request changed" in d for k, d in kinds(svc))


def test_a_vanished_old_file_is_recorded_and_the_new_one_kept(service):
    svc, lib, old, rescans, tmp = service
    svc.request_replacement("Alien 3", "snes", str(old), [md5(USA)])
    old.unlink()
    item = sweep(svc, tmp, USA)
    assert item.state == "imported" and (lib / "snes" / "Alien 3 (USA).sfc").exists()
    assert any(k == "failed" and "not retired" in d for k, d in kinds(svc))
    assert not svc.store.wants("Alien 3", "snes")


def test_an_ordinary_request_retires_nothing(service):
    svc, lib, old, rescans, tmp = service
    svc.store.want("Alien 3", "snes")
    svc.store.set_required_hashes("Alien 3", "snes", [md5(USA)])
    sweep(svc, tmp, USA)
    assert old.exists() and (lib / "snes" / "Alien 3 (USA).sfc").exists()


def test_clearing_the_required_hashes_cancels_the_replacement(service):
    svc, lib, old, rescans, tmp = service
    svc.request_replacement("Alien 3", "snes", str(old), [md5(USA)])
    assert svc.store.set_required_hashes("Alien 3", "snes", [])
    assert svc.store.replaces("Alien 3", "snes") == ""
    sweep(svc, tmp, USA)
    assert old.exists(), "no hash check, no replacement"


def test_another_import_or_a_reconcile_does_not_end_a_replacement(tmp_path):
    """The file a replacement is for is a verified dump with the same title."""
    svc, lib = _service(tmp_path)
    old = lib / "snes" / "Alien 3 (USA) (Rev 1).sfc"
    old.write_bytes(REV1)
    xml = ("<datafile><header><name>T</name></header><game name=%s><rom name=%s size=%s sha1=%s/>"
           "</game></datafile>" % (quoteattr("Alien 3 (USA) (Rev 1)"), quoteattr("Alien 3 (USA) (Rev 1).sfc"),
                                   quoteattr(str(len(REV1))), quoteattr(hashlib.sha1(REV1).hexdigest())))
    svc.dats = DatIndex()
    svc.dats.add(parse_dat(xml))
    svc.store.want("Alien 3 (USA) (Rev 1)", "snes")
    svc.request_replacement("Alien 3", "snes", str(old), [md5(USA)])
    svc.reconcile_platform("snes")
    assert not svc.store.wants("Alien 3 (USA) (Rev 1)", "snes"), "an ordinary entry is reconciled"
    assert svc.store.replaces("Alien 3", "snes") == str(old.resolve()), "the replacement is not"


def test_replacement_endpoint_validates_and_persists(service):
    svc, lib, old, rescans, tmp = service
    outside = tmp / "elsewhere.sfc"
    outside.write_bytes(REV1)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/v1/wanted/replacement"
    headers = {"X-Api-Key": "k"}
    body = {"game": "Alien 3", "platform": "snes", "file": str(old), "hashes": [md5(USA).upper()]}
    try:
        assert requests.post(url, json=body, timeout=3).status_code == 401
        for bad in ({**body, "hashes": []}, {**body, "hashes": ["nope"]}, {**body, "hashes": "x"},
                    {**body, "file": str(outside)}, {**body, "file": "snes/Alien 3 (USA) (Rev 1).sfc"},
                    {**body, "file": str(lib / "snes")}, {**body, "file": str(lib / "snes" / "gone.sfc")},
                    {**body, "platform": "nowhere"}, {**body, "game": ""}):
            assert requests.post(url, json=bad, headers=headers, timeout=3).status_code == 400, bad
        assert not svc.store.wants("Alien 3", "snes"), "nothing is added for a refused request"
        got = requests.post(url, json=body, headers=headers, timeout=3)
        assert got.status_code == 200, got.text
        assert got.json()["replaces"] == str(old.resolve())
        assert got.json()["required_hashes"] == [md5(USA)]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert old.exists(), "requesting a replacement deletes nothing"
    reloaded = ROMarr(env={"ROMARR_DATA": str(tmp / "s.json"), "LIBRARY_PATH": str(lib),
                           "ROMARR_API_KEY": "k"}, defer_dats=True)
    assert reloaded.store.replaces("alien 3", "snes") == str(old.resolve())
    assert reloaded.store.required_hashes("alien 3", "snes") == [md5(USA)]
