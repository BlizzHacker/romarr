"""The RetroAchievements catalogue and release lists survive a restart when given a cache folder."""

import json
import time

from romarr import retroachievements as ra
from tests.test_retroachievements import ALIEN_HASHES, _fake_api

KEY = "operator-key-never-written"


def _files(folder):
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_a_restart_reads_the_saved_catalogue_and_release_lists(tmp_path, monkeypatch):
    calls = []
    _fake_api(monkeypatch, ALIEN_HASHES, calls)
    first = ra.Catalogue(tmp_path / "ra")
    listed = first.releases("snes", KEY, 273)
    assert listed["status"] == "available" and len(calls) == 2
    assert _files(tmp_path / "ra") == ["console-3.json", "releases.json"]
    assert all(KEY not in p.read_text() for p in (tmp_path / "ra").iterdir()), "the key is never written"

    calls.clear()
    again = ra.Catalogue(tmp_path / "ra")
    assert again.releases("snes", KEY, 273) == listed, "the same answer"
    assert again.title("snes", KEY, 273) == "Alien 3"
    assert calls == [], "nothing is fetched again"


def test_expired_or_unreadable_saves_are_fetched_again(tmp_path, monkeypatch):
    calls = []
    _fake_api(monkeypatch, ALIEN_HASHES, calls)
    ra.Catalogue(tmp_path / "ra").releases("snes", KEY, 273)
    for name in ("console-3.json", "releases.json"):
        path = tmp_path / "ra" / name
        data = json.loads(path.read_text())
        if "expires" in data:
            data["expires"] = time.time() - 1
        else:
            data["rows"] = {g: [time.time() - 1, rows] for g, (_, rows) in data["rows"].items()}
        path.write_text(json.dumps(data))
    calls.clear()
    assert ra.Catalogue(tmp_path / "ra").releases("snes", KEY, 273)["status"] == "available"
    assert len(calls) == 2, "expired saves are not used"

    for name in ("console-3.json", "releases.json"):
        (tmp_path / "ra" / name).write_text("{not json")
    calls.clear()
    assert ra.Catalogue(tmp_path / "ra").releases("snes", KEY, 273)["status"] == "available"
    assert len(calls) == 2, "unreadable saves are ignored"


def test_malformed_saved_release_lists_are_fetched_again(tmp_path, monkeypatch):
    calls = []
    _fake_api(monkeypatch, ALIEN_HASHES, calls)
    listed = ra.Catalogue(tmp_path / "ra").releases("snes", KEY, 273)
    path = tmp_path / "ra" / "releases.json"
    for broken in ("not a pair", [time.time() + 600, [{"bad": "row"}]]):
        path.write_text(json.dumps({"version": 1, "rows": {"273": broken}}))
        calls.clear()
        assert ra.Catalogue(tmp_path / "ra").releases("snes", KEY, 273) == listed, broken
        assert calls, "the malformed save is not used"


def test_without_a_cache_folder_nothing_is_written(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _fake_api(monkeypatch, ALIEN_HASHES, [])
    assert ra.Catalogue().releases("snes", KEY, 273)["status"] == "available"
    assert list(tmp_path.iterdir()) == []


def test_has_releases_says_whether_a_read_costs_a_request(tmp_path, monkeypatch):
    calls = []
    _fake_api(monkeypatch, ALIEN_HASHES, calls)
    cat = ra.Catalogue(tmp_path / "ra")
    assert cat.has_releases(273) is False
    cat.releases("snes", KEY, 273)
    assert cat.has_releases(273) is True
    assert ra.Catalogue(tmp_path / "ra").has_releases(273) is True, "a saved list counts after a restart"
