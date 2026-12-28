"""The revision scan and compare endpoints use RetroAchievements support when asked."""

import hashlib
import threading
from http.server import ThreadingHTTPServer

import pytest
import requests

from romarr import retroachievements as ra
from romarr.app import ROMarr, make_handler
from romarr.libraries import Game

ORIGINAL = b"AB" * 4096
REV1 = b"CD" * 4096


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


RELEASES = [{"name": name, "hash": digest, "labels": [], "patch_url": "", "english": ra.english(name)}
            for name, digest in (("Alien 3 (Europe)", "1" * 32), ("Alien 3 (USA)", md5(ORIGINAL)))]


@pytest.fixture
def served(tmp_path, monkeypatch):
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    media = tmp_path / "media"
    (media / "snes").mkdir(parents=True)
    owned = {"1": ("Alien 3 (USA) (Rev 1).sfc", REV1), "2": ("Super Fixture (USA).sfc", ORIGINAL)}
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "config.json"), "ROMARR_API_KEY": "k",
                      "ROMARR_RETROACHIEVEMENTS_API_KEY": "never-return-this-key",
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(media)})
    service.store.update_settings({"retroachievements_compatibility": True})
    library_id = str(service.game_libraries[0][0]["id"])
    rows = []
    for gid, (name, data) in owned.items():
        path = media / "snes" / name
        path.write_bytes(data)
        rows.append(Game(id=gid, name=name.split(" (")[0], platform_slug="snes", file_name=name,
                         local_path=str(path), library_id=library_id))
    service._library_cache = (rows, 0, "")
    calls = []
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, p, k, digest: (
        {"status": "available", "game_id": 273, "achievements": 30} if digest == md5(ORIGINAL)
        else {"status": "no_match"}))
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: (
        {"status": "available", "games": [{"game_id": 273, "title": "Alien 3"}]} if name.startswith("Alien 3")
        else {"status": "no_match"}))

    def releases(_s, platform, key, game_id):
        calls.append(game_id)
        return {"status": "available", "game_id": game_id, "title": "Alien 3", "releases": [dict(r) for r in RELEASES]}

    monkeypatch.setattr(ra.Catalogue, "releases", releases)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield service, f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def get(root, path, **params):
    return requests.get(root + path, params=params, headers={"X-Api-Key": "k"}, timeout=5)


def test_scan_without_the_flag_is_unchanged(served):
    _, root, calls = served
    out = get(root, "/api/v1/upgrades/revisions").json()
    assert out["upgradeable_count"] == 0 and "retroachievements" not in out and calls == []


def test_scan_with_the_flag_recommends_the_supported_release(served):
    service, root, calls = served
    res = get(root, "/api/v1/upgrades/revisions", retroachievements="1")
    out = res.json()
    assert out["retroachievements"]["status"] == "available"
    assert out["retroachievements_checked"] == 2 and out["retroachievements_supported"] == 1
    [alien] = out["opportunities"]
    # Equally ranked English retail releases prefer the owned file's region.
    assert alien["id"] == "1" and alien["target_release"] == "Alien 3 (USA)", "the owned file is a USA release"
    assert calls == [273], "only the unsupported file needs a release list"
    assert "never-return-this-key" not in res.text


def test_scan_defers_release_lookups_past_the_cap(served, monkeypatch):
    _, root, calls = served
    monkeypatch.setattr(ROMarr, "REVISION_RELEASE_LOOKUPS", 0)
    out = get(root, "/api/v1/upgrades/revisions", retroachievements="1").json()
    assert out["retroachievements"]["deferred"] == 1 and calls == [] and out["upgradeable_count"] == 0


def test_scan_without_a_key_reports_disabled(served):
    service, root, _ = served
    service._ra_key = ""
    out = get(root, "/api/v1/upgrades/revisions", retroachievements="1").json()
    assert out["retroachievements"] == {"status": "disabled"} and out["upgradeable_count"] == 0


def test_compare_with_a_game_uses_support(served):
    _, root, _ = served
    plain = get(root, "/api/v1/upgrades/compare", current="Alien 3 (USA).sfc",
                candidate="Alien 3 (USA) (Rev 1).sfc").json()
    assert plain["upgrade"] is True and "retroachievements" not in plain
    aware = get(root, "/api/v1/upgrades/compare", current="Alien 3 (USA).sfc",
                candidate="Alien 3 (USA) (Rev 1).sfc", platform="snes", game="273").json()
    assert aware["upgrade"] is False and aware["retroachievements"] == {"current": True, "candidate": False}
    bad = get(root, "/api/v1/upgrades/compare", current="a", candidate="b", platform="snes", game="nope")
    assert bad.status_code == 400
