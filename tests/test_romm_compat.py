"""Keeping up with RomM: the compatibility record, its updater, and the health check."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from romarr import handheld_romm, health, romm_compat

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "romm_releases", ROOT / "scripts" / "romm_contract" / "romm_releases.py")
releases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(releases)

RECORD = {"minimum": "5.4.0", "stable": "5.5.2", "prerelease": "", "known_broken": ["5.5.1"]}


@pytest.mark.parametrize("version, status", [
    ("5.5.2", "tested"), ("5.5.0", "tested"), ("v5.4.0", "tested"),
    ("5.6.0", "newer"), ("5.6.0-beta.1", "prerelease"),
    ("5.3.1", "too_old"), ("4.9.2", "too_old"),
    ("5.5.1", "broken"), ("5.6.0-abc1234", "unknown"), ("", "unknown"), ("nightly", "unknown"),
])
def test_assess_places_each_romm_version(version, status):
    assert romm_compat.assess(version, RECORD)["status"] == status


def test_the_shipped_record_is_readable_and_consistent():
    data = json.loads((ROOT / "romarr" / "romm_compat.json").read_text(encoding="utf-8"))
    rec = romm_compat.record()
    assert rec["minimum"] == data["minimum"]
    assert romm_compat.is_release(rec["minimum"]) and romm_compat.is_release(rec["stable"])
    assert romm_compat.assess(rec["stable"])["status"] == "tested"


TAGS = ["1.6.2", "v2.0.0", "3.0.0", "5.4.0", "5.5.0-alpha.1", "5.5.0-beta.3", "5.5.0",
        "5.5.2", "5.6.0-alpha.1", "5.6.0-beta.2", "5.6.0-rc.1", "nightly-old", "5.6.0-beta.10"]


def test_releases_sort_prereleases_correctly_and_drop_history():
    ordered = releases.releases(TAGS)
    assert ordered[0] == "3.0.0" and ordered[-1] == "5.6.0-rc.1"
    assert ordered.index("5.6.0-beta.2") < ordered.index("5.6.0-beta.10")
    assert "nightly-old" not in ordered and "2.0.0" not in ordered


def test_the_plan_tests_stable_newest_prerelease_floor_and_nightly():
    record = {"minimum": "5.4.0", "tested": {"stable": "5.5.2", "prerelease": ""}, "known_broken": []}
    plan = releases.plan(TAGS, record)
    rows = {row["label"]: row for row in plan["include"]}
    assert rows["stable"]["romm"] == "5.5.2" and rows["prerelease"]["romm"] == "5.6.0-rc.1"
    assert rows["floor"]["romm"] == "5.4.0"
    assert rows["nightly"] == {"label": "nightly", "romm": "nightly", "blocking": False}
    assert plan["new"] == ["5.6.0-rc.1"]


def test_no_prerelease_is_tested_once_its_stable_is_out():
    record = {"minimum": "5.4.0", "tested": {"stable": "5.5.2"}, "known_broken": []}
    plan = releases.plan(["5.4.0", "5.5.0-beta.3", "5.5.2"], record)
    assert [row["label"] for row in plan["include"]] == ["stable", "floor", "nightly"]
    assert plan["new"] == []


def test_recording_a_passing_stable_clears_its_prerelease():
    record = {"minimum": "5.4.0", "tested": {"stable": "5.5.2", "prerelease": "5.6.0-beta.2"},
              "known_broken": ["5.6.0-alpha.1"]}
    out, changes = releases.record_results(record, [
        {"label": "stable", "requested": "5.6.0", "ok": True},
        {"label": "nightly", "requested": "nightly", "ok": False},
    ])
    assert out["tested"]["stable"] == "5.6.0" and out["tested"]["prerelease"] == ""
    assert "tested stable -> 5.6.0" in changes
    assert out["known_broken"] == ["5.6.0-alpha.1"]


def test_recording_a_failure_marks_the_release_broken_and_a_pass_unmarks_it():
    record = {"minimum": "5.4.0", "tested": {"stable": "5.5.2", "prerelease": ""}, "known_broken": []}
    broken, changes = releases.record_results(record, [
        {"label": "prerelease", "requested": "5.6.0-beta.1", "ok": False}])
    assert broken["known_broken"] == ["5.6.0-beta.1"] and changes == ["5.6.0-beta.1 breaks ROMarr"]
    fixed, changes = releases.record_results(broken, [
        {"label": "prerelease", "requested": "5.6.0-beta.1", "ok": True}])
    assert fixed["known_broken"] == [] and fixed["tested"]["prerelease"] == "5.6.0-beta.1"


def test_nightly_never_lands_in_the_release_record():
    record = {"minimum": "5.4.0", "tested": {"stable": "5.5.2"}, "known_broken": []}
    out, _ = releases.record_results(record, [{"label": "nightly", "requested": "nightly", "ok": False}])
    assert out["known_broken"] == []


# --- Handheld Sync reads ask for a token that can read BIOS files ----------------

def _service(username="admin", password="pw", api_token=""):
    config = SimpleNamespace(base_url="http://romm.test", username=username,
                             password=password, api_token=api_token)
    romm = SimpleNamespace(_config=config, token=lambda: "library-token")
    return SimpleNamespace(romm=romm)


def test_handheld_reads_use_a_grant_with_firmware_read(monkeypatch):
    asked = []
    def grant(url, *, timeout, data):
        asked.append(data["scope"])
        return SimpleNamespace(ok=True, json=lambda: {"access_token": "read-token"})

    monkeypatch.setattr(handheld_romm.requests, "post", grant)
    api = handheld_romm.from_service(_service())
    assert api._token(False) == "read-token"
    assert api._token(False) == "read-token"
    assert asked == [handheld_romm.READ_SCOPES]
    assert "firmware.read" in handheld_romm.READ_SCOPES


def test_handheld_reads_fall_back_to_the_library_token(monkeypatch):
    monkeypatch.setattr(handheld_romm.requests, "post",
                        lambda *a, **kw: SimpleNamespace(ok=False, status_code=403))
    assert handheld_romm.from_service(_service())._token(False) == "library-token"


# --- the health page names a RomM it was not proved against ---------------------

class _Library:
    def __init__(self, version):
        self.version = version

    def server_version(self):
        return self.version


def _findings(monkeypatch, version):
    monkeypatch.setattr(romm_compat, "record", lambda: RECORD)
    service = SimpleNamespace(game_libraries=[({"id": "lib1", "name": "Home RomM"}, _Library(version)),
                                              ({"id": "x", "name": "Folder"}, object())])
    probes = {"romm_versions": {"value": health._romm_versions(service)}}
    return health._check_romm_version(service, probes)


@pytest.mark.parametrize("version, severity", [
    ("4.9.2", "warning"), ("5.5.1", "warning"), ("5.6.0", "info"), ("5.6.0-beta.1", "info")])
def test_health_flags_untested_or_old_romm(monkeypatch, version, severity):
    found = _findings(monkeypatch, version)
    assert [f["severity"] for f in found] == [severity]
    assert found[0]["id"] == "romm-version:lib1" and version in found[0]["title"] + found[0]["explanation"]


@pytest.mark.parametrize("version", ["5.5.2", "5.4.0", "", "5.6.0-abc1234"])
def test_health_is_quiet_for_tested_or_unknown_romm(monkeypatch, version):
    assert _findings(monkeypatch, version) == []


def test_the_romm_check_is_registered():
    assert ("romm", health._check_romm_version) in health.CHECKS


def test_server_version_reads_the_heartbeat_and_never_raises():
    from romarr.clients import Romm, RommConfig
    import requests

    class Answer:
        def __init__(self, ok, body):
            self.ok, self._body = ok, body

        def json(self):
            if isinstance(self._body, Exception):
                raise self._body
            return self._body

    romm = Romm(RommConfig("http://romm.test", "u", "p"))
    for answer, expected in [
        (Answer(True, {"SYSTEM": {"VERSION": "5.5.2"}}), "5.5.2"),
        (Answer(True, {"SYSTEM": "odd"}), ""),
        (Answer(False, {}), ""),
        (Answer(True, ValueError("not json")), ""),
    ]:
        romm._session = SimpleNamespace(get=lambda *a, answer=answer, **k: answer)
        assert romm.server_version() == expected

    def down(*_a, **_k):
        raise requests.ConnectionError("down")
    romm._session = SimpleNamespace(get=down)
    assert romm.server_version() == ""
