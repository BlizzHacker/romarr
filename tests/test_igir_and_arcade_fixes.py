"""Regression tests for #649, #650, #651, and #655 (Igir 1G1R, arcade DATs, cache lock, timeout)."""
from __future__ import annotations

import csv
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from http.server import ThreadingHTTPServer
from romarr import arcade_rebuild as ar
from romarr import dat, hub
from romarr.app import ROMarr, make_handler


def _fake_igir(tmp_path: Path, monkeypatch, *, pass1_rows: list[tuple[str, str]] | None = None):
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        if "--report-output" in cmd:
            rep = Path(cmd[cmd.index("--report-output") + 1].replace("%x", "test"))
            rep.parent.mkdir(parents=True, exist_ok=True)
            if "--single" not in cmd and pass1_rows is not None:
                with rep.open("w", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh)
                    w.writerow(["DAT Name", "Game Name", "Status", "ROM Files"])
                    for g, st in pass1_rows:
                        w.writerow(["TestDAT", g, st, f"{g}.rom"])
            else:
                rep.write_text(
                    "DAT Name,Game Name,Status,ROM Files\nTestDAT,Some Game (USA) (v3.00),FOUND,game.rom\n",
                    encoding="utf-8",
                )
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(hub, "HOME", tmp_path / "hub-home")
    monkeypatch.setattr(hub, "igir_status", lambda: {"available": True, "binary": "/usr/bin/igir"})
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("ROMARR_IGIR_CACHE", raising=False)
    return calls


# --- #650: dat.py loads <machine> entries + Igir keeps archive-ROM zips intact ---

def test_650_parse_dat_record_reads_machine_elements():
    xml = (
        '<?xml version="1.0"?>'
        '<datafile><header><name>MAME</name><version>0.270</version></header>'
        '<machine name="pacman">'
        '<rom name="pacman.6e" size="4096" crc="c1e6ab10" '
        'sha1="e87e059c5be45753f7e9f33dff851f16d6751181"/>'
        '</machine></datafile>'
    )
    name, version, entries = dat.parse_dat_record(xml)
    assert name == "MAME"
    assert version == "0.270"
    assert len(entries) == 1
    assert any("pacman" in str(field) for field in entries[0])
    assert any("e87e059c5be45753f7e9f33dff851f16d6751181" in str(field) for field in entries[0])


def test_650_igir_does_not_extract_arcade_zips(tmp_path: Path, monkeypatch):
    calls = _fake_igir(tmp_path, monkeypatch)
    inp = tmp_path / "mame"
    inp.mkdir()
    (inp / "pacman.zip").write_bytes(b"PK\x03\x04")
    out = tmp_path / "library" / "arcade"
    res = hub.run_igir({
        "input_dirs": [str(inp)],
        "output_dir": str(out),
        "dat_dirs": [str(tmp_path / "dats")],
        "dry_run": False,
        "prefer_hardlinks": False,
    })
    assert res["ok"] is True
    assert "extract" not in calls[0]
    assert "copy" in calls[0]
    assert "intact" in res.get("warning", "").lower()


def test_650_igir_hardlink_fallback_on_arcade_uses_zip_not_extract(tmp_path: Path, monkeypatch):
    calls = _fake_igir(tmp_path, monkeypatch)
    inp = tmp_path / "neogeo"
    inp.mkdir()
    (inp / "mslug.zip").write_bytes(b"PK\x03\x04")
    out = tmp_path / "library" / "neogeomvs"
    res = hub.run_igir({
        "input_dirs": [str(inp)],
        "output_dir": str(out),
        "dat_dirs": [str(tmp_path / "dats")],
        "dry_run": False,
        "prefer_hardlinks": True,
    })
    assert res["ok"] is True
    assert res.get("archive_fallback") is True
    assert "extract" not in calls[0]
    assert "zip" in calls[0]


# --- #649: Prefer what I own, then newest ---

def test_649_prefer_owned_runs_report_pass_and_passes_prefer_game_regex(tmp_path: Path, monkeypatch):
    calls = _fake_igir(
        tmp_path,
        monkeypatch,
        pass1_rows=[
            ("Some Game (USA) (v3.00)", "FOUND"),
            ("Other Game (USA, Europe)", "FOUND"),
            ("Missing Game (USA)", "MISSING"),
        ],
    )
    inp = tmp_path / "roms"
    inp.mkdir()
    res = hub.run_igir({
        "input_dirs": [str(inp)],
        "output_dir": str(tmp_path / "out"),
        "dat_dirs": [str(tmp_path / "dats")],
        "dry_run": True,
        "prefer_revision": "owned",
    })
    assert res["ok"] is True
    assert res["owned_matched"] == 2
    assert len(calls) == 2
    # Pass 1 is non-1G1R report
    assert "--single" not in calls[0]
    assert "report" in calls[0]
    # Pass 2 is 1G1R with --prefer-game-regex and --prefer-revision newer
    assert "--single" in calls[1]
    assert "--prefer-revision" in calls[1]
    assert calls[1][calls[1].index("--prefer-revision") + 1] == "newer"
    assert "--prefer-game-regex" in calls[1]
    regex = calls[1][calls[1].index("--prefer-game-regex") + 1]
    assert r"Some\ Game\ \(USA\)\ \(v3\.00\)" in regex
    assert r"Other\ Game\ \(USA,\ Europe\)" in regex
    assert "Missing" not in regex


# --- #651: Cache lock warning + HTTP 409 + async job polling ---

def test_651_busy_cache_reports_scratch_mode_and_warning(tmp_path: Path, monkeypatch):
    _fake_igir(tmp_path, monkeypatch)
    code = (
        "import sys; from romarr import hub; "
        "from pathlib import Path; hub.HOME = Path(sys.argv[1]); "
        "with_lock = hub._igir_cache_path(sys.argv[2]); "
        "print(with_lock.__enter__(), flush=True); sys.stdin.read(); "
        "with_lock.__exit__(None, None, None)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code, str(hub.HOME), str(tmp_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as holder:
        try:
            assert holder.stdout.readline().strip()
            res = hub.run_igir({
                "input_dirs": [str(tmp_path)],
                "output_dir": str(tmp_path / "out"),
                "dat_dirs": [str(tmp_path / "dats")],
                "dry_run": True,
            })
            assert res["ok"] is True
            assert res["cache"] == "scratch"
            assert "scratch cache" in res.get("warning", "").lower()
        finally:
            holder.stdin.close()
        assert holder.wait(timeout=10) == 0


def test_651_http_async_igir_job_and_concurrent_409(tmp_path: Path, monkeypatch):
    gate = threading.Event()
    started = threading.Event()

    def slow_run_igir(cfg):
        started.set()
        gate.wait(timeout=5)
        return {"ok": True, "command": "igir test report", "out": "finished", "cache": "persistent"}

    monkeypatch.setattr(hub, "run_igir", slow_run_igir)
    lib = tmp_path / "library"
    lib.mkdir()
    svc = ROMarr({
        "ROMARR_CONFIG": str(tmp_path / "data"),
        "ROMARR_LIBRARY": str(lib),
        "ROMARR_API_KEY": "test-key",
    }, defer_dats=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    hdrs = {"Content-Type": "application/json", "X-Api-Key": "test-key"}
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/hub/igir",
            data=json.dumps({"dry_run": True, "async": True}).encode("utf-8"),
            headers=hdrs,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 202
            body = json.loads(resp.read().decode("utf-8"))
        assert body["status"] == "running"
        job_id = body["job_id"]
        assert started.wait(timeout=5)

        # Second concurrent request is rejected with 409 Conflict
        req2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/hub/igir",
            data=json.dumps({"dry_run": True, "async": True}).encode("utf-8"),
            headers=hdrs,
            method="POST",
        )
        try:
            urllib.request.urlopen(req2, timeout=5)
            raise AssertionError("Expected HTTP 409 for concurrent Igir run")
        except urllib.error.HTTPError as err:
            assert err.code == 409

        gate.set()
        for _ in range(50):
            poll_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/hub/igir?job_id={job_id}",
                headers={"X-Api-Key": "test-key"},
            )
            with urllib.request.urlopen(poll_req, timeout=5) as poll:
                state = json.loads(poll.read().decode("utf-8"))
            if state["status"] != "running":
                break
            time.sleep(0.05)
        assert state["status"] == "done"
        assert state["ok"] is True
        assert state["out"] == "finished"
    finally:
        gate.set()
        srv.shutdown()
        srv.server_close()


# --- #655: Arcade rebuild honors ROMARR_IGIR_TIMEOUT ---

def test_655_arcade_rebuild_honors_romarr_igir_timeout(tmp_path: Path, monkeypatch):
    seen_timeouts: list[int | None] = []

    def fake_run(cmd, **kwargs):
        seen_timeouts.append(kwargs.get("timeout"))
        rep = Path(cmd[cmd.index("--report-output") + 1])
        rep.write_text("Status,Game Name,ROM Files\nFOUND,pacman,pacman.6e\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setenv("ROMARR_IGIR_TIMEOUT", "7200")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = ar._run("/usr/bin/igir", tmp_path / "src", tmp_path / "mame.dat",
                  "split", tmp_path / "out", tmp_path, build=False)
    assert res["counts"]["FOUND"] == 1
    assert seen_timeouts == [7200]
