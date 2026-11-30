"""The conversion endpoints: read-only by default, destructive only on request."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from format_support import FakeService, make_cue_set, write
from romarr import conversion_api
from romarr.openapi import DESCRIPTIONS, served_routes

ROUTES = ("/api/v1/conversion/formats", "/api/v1/conversion/preview",
          "/api/v1/conversion/run", "/api/v1/conversion/runs",
          "/api/v1/conversion/cleanup")


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.events: list = []

    def record(self, event):
        self.events.append(event)


@pytest.fixture
def env(tmp_path, monkeypatch):
    library = tmp_path / "library"
    (library / "psx").mkdir(parents=True)
    data = tmp_path / "data"
    data.mkdir()
    store = Store(data / "romarr.json")
    service = SimpleNamespace(_host_roots=lambda: [str(library), str(data)],
                              _env={}, store=store)
    fake = FakeService()
    monkeypatch.setattr(conversion_api, "_client", lambda _svc: fake)
    return SimpleNamespace(service=service, fake=fake, library=library,
                           psx=library / "psx", data=data, store=store)


def body(env, **extra):
    return {"directory": str(env.psx), "platform": "psx", **extra}


def test_the_routes_are_served_and_described():
    for route in ROUTES:
        assert route in served_routes() and route in DESCRIPTIONS


def test_formats_lists_platforms_then_players(env):
    status, everything = conversion_api.formats({})
    assert status == 200 and "psx" in everything["platforms"]
    assert everything["formats"]["pbp"]["writable"] is False
    assert everything["upstream_rows"]["ps2"] == ["chd", "zso"]
    status, one = conversion_api.formats({"platform": ["psx"], "player": ["duckstation"]})
    assert one["player"] == "duckstation"
    assert {p["player"] for p in one["players"]} == {"duckstation", "retroarch", "psp-pops"}


def test_preview_is_read_only_and_reports_the_plan(env):
    make_cue_set(env.psx, "Game")
    before = sorted(p.name for p in env.library.rglob("*"))
    status, out = conversion_api.preview(env.service, body(env))
    assert status == 200 and out["read_only"] is True
    assert out["items"][0]["format"] == "chd-cd" and out["items"][0]["tool_ready"] is True
    assert sorted(p.name for p in env.library.rglob("*")) == before
    assert env.fake.calls == [] and env.store.events == []


def test_folders_outside_the_configured_ones_are_refused(env, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for call in (conversion_api.preview, conversion_api.run):
        assert call(env.service, {"directory": str(elsewhere)})[0] == 403
        assert call(env.service, body(env, output_dir=str(elsewhere)))[0] == 403
    assert conversion_api.preview(env.service, {})[0] == 400
    assert conversion_api.preview(env.service, [])[0] == 400


def test_a_symlink_cannot_lead_out_of_the_configured_folders(env, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (env.library / "sneaky").symlink_to(elsewhere)
    assert conversion_api.preview(env.service,
                                  {"directory": str(env.library / "sneaky")})[0] == 403


def test_run_is_a_dry_run_unless_dry_run_is_exactly_false(env):
    make_cue_set(env.psx, "Game")
    for extra in ({}, {"dry_run": True}, {"dry_run": "false"}, {"dry_run": 0},
                  {"dry_run": None}):
        status, out = conversion_api.run(env.service, body(env, **extra))
        assert status == 200 and out["dry_run"] is True, extra
    assert env.fake.calls == [] and not (env.psx / "Game.chd").exists()


def test_a_real_run_converts_verifies_and_records_but_keeps_originals(env):
    cue = make_cue_set(env.psx, "Game")
    status, out = conversion_api.run(env.service, body(env, dry_run=False))
    assert status == 200 and out["counts"] == {"verified": 1}
    assert (env.psx / "Game.chd").is_file() and cue.exists()
    assert Path(out["manifest"]).parent == env.data / "conversions"
    assert out["tools"]["compressatorium"]["version"] == "4.5.2"
    assert env.store.events and env.store.events[0].kind == "convert"


def test_a_real_run_without_a_service_says_so(env, monkeypatch):
    make_cue_set(env.psx, "Game")
    monkeypatch.setattr(conversion_api, "_client", lambda _svc: None)
    status, out = conversion_api.run(env.service, body(env, dry_run=False))
    assert status == 409 and "no Compressatorium" in out["error"]
    assert conversion_api.preview(env.service, body(env))[0] == 200   # preview still works


def test_cleanup_needs_the_word_of_the_operator(env):
    cue = make_cue_set(env.psx, "Game")
    _, out = conversion_api.run(env.service, body(env, dry_run=False))
    for sent in ({"run_id": out["run_id"]},
                 {"run_id": out["run_id"], "authorize": "true"},
                 {"run_id": out["run_id"], "authorize": 1},
                 {"run_id": out["run_id"], "authorize": False}):
        status, refused = conversion_api.cleanup(env.service, sent)
        assert status == 403 and "authorization" in refused["error"], sent
    assert cue.exists()
    status, done = conversion_api.cleanup(env.service, {"run_id": out["run_id"],
                                                        "authorize": True})
    assert status == 200 and done["results"][0]["status"] == "removed"
    assert not cue.exists() and (env.psx / "Game.chd").exists()
    assert "originals removed for 1 of 1" in env.store.events[-1].detail


def test_cleanup_of_an_unknown_run_is_a_404(env):
    status, _ = conversion_api.cleanup(env.service, {"run_id": "nope", "authorize": True})
    assert status == 404
    assert conversion_api.cleanup(env.service, {"run_id": "x", "authorize": True,
                                                "only": "a"})[0] == 400


def test_cleanup_ignores_a_manifest_that_names_files_outside_the_roots(env, tmp_path):
    make_cue_set(env.psx, "Game")
    _, out = conversion_api.run(env.service, body(env, dry_run=False))
    victim = write(tmp_path / "elsewhere" / "precious.bin", b"keep me")
    manifest = Path(out["manifest"])
    data = json.loads(manifest.read_text())
    data["items"][0]["payload"][0]["path"] = str(victim)
    manifest.write_text(json.dumps(data))
    status, done = conversion_api.cleanup(env.service, {"run_id": out["run_id"],
                                                        "authorize": True})
    assert done["results"][0]["status"] == "kept"
    assert victim.read_bytes() == b"keep me"


def test_runs_lists_and_reads_back(env):
    make_cue_set(env.psx, "Game")
    _, out = conversion_api.run(env.service, body(env, dry_run=False))
    status, listed = conversion_api.runs(env.service, {})
    assert listed["runs"][0]["run_id"] == out["run_id"]
    status, one = conversion_api.runs(env.service, {"id": [out["run_id"]]})
    assert status == 200 and one["items"][0]["status"] == "verified"
    assert conversion_api.runs(env.service, {"id": ["../etc/passwd"]})[0] == 404
