"""Regression tests for Issue #884 (ClamAV >4 GiB / oversized data) and Issue #885 (SABnzbd paging)."""
from __future__ import annotations

import time
from types import SimpleNamespace
import pytest

from romarr import clamav, scanners
from romarr.app import ROMarr
from romarr.downloaders import SABnzbd, SabConfig
from romarr.store import QueueItem


# -- Issue #884: ClamAV oversized files ---------------------------------------

def test_clamav_skip_oversized_allows_data_files_but_blocks_executables(tmp_path, monkeypatch):
    data_blob = tmp_path / "fg-01.bin"
    data_blob.write_bytes(b"data")
    exe_file = tmp_path / "setup.exe"
    exe_file.write_bytes(b"MZ")

    # Non-executable oversized data file is skipped with warning when opted in.
    monkeypatch.setattr(scanners.clamav, "scan", lambda *a: ([], [str(data_blob)]))
    findings, skipped = scanners.scan(
        {"clamav_enabled": True, "clamav_address": "tcp://clamav:3310", "clamav_skip_oversized": True},
        {},
        data_blob,
    )
    assert findings == []
    assert skipped == [str(data_blob)]

    # Oversized executable, script, or extensionless launcher is STILL refused.
    for blocked_name in ("setup.exe", "launch.py", "launcher"):
        blocked_file = tmp_path / blocked_name
        blocked_file.write_bytes(b"MZ")
        monkeypatch.setattr(scanners.clamav, "scan", lambda *a, f=blocked_file: ([], [str(f)]))
        with pytest.raises(scanners.ScanUnavailable, match="cannot be skipped"):
            scanners.scan(
                {"clamav_enabled": True, "clamav_address": "tcp://clamav:3310", "clamav_skip_oversized": True},
                {},
                blocked_file,
            )


def test_clamav_skips_streaming_files_above_hard_4gib_limit(tmp_path, monkeypatch):
    big = tmp_path / "huge-repack.bin"
    big.write_bytes(b"x")
    streamed: list[str] = []
    pinged: list[str] = []

    monkeypatch.setattr(clamav, "CLAMD_HARD_MAX_BYTES", 0)
    monkeypatch.setattr(clamav, "_scan_file", lambda addr, path: streamed.append(str(path)) or "stream: OK")
    monkeypatch.setattr(clamav, "version", lambda addr: pinged.append(addr) or "ClamAV 1.4.0")

    found, too_large = clamav.scan("tcp://clamav:3310", big)
    assert found == []
    assert too_large == [str(big)]
    assert streamed == []
    assert pinged == ["tcp://clamav:3310"]


# -- Issue #885: SABnzbd history paging & liveness ----------------------------

def _sab() -> SABnzbd:
    return SABnzbd(SabConfig(base_url="http://127.0.0.1:8080", api_key="key", category="romarr"))


def test_sabnzbd_completed_pages_past_100(monkeypatch):
    sab = _sab()
    all_slots = [
        {"nzo_id": f"nzo_{i}", "name": f"Game {i}", "status": "Completed", "storage": f"/dl/{i}"}
        for i in range(250)
    ]
    seen_starts: list[int] = []

    def fake_call(mode, _timeout=None, **params):
        assert mode == "history"
        start = int(params.get("start", 0))
        limit = int(params.get("limit", 100))
        seen_starts.append(start)
        return {"history": {"slots": all_slots[start:start + limit]}}

    monkeypatch.setattr(sab, "_call", fake_call)
    completed = sab.completed()
    assert len(completed) == 250
    assert seen_starts == [0, 100, 200]
    assert completed[-1]["id"] == "nzo_249"
    assert sab._last_api_error is False


def test_sabnzbd_jobs_pages_history_past_100(monkeypatch):
    sab = _sab()
    all_slots = [
        {"nzo_id": f"nzo_{i}", "name": f"Game {i}", "status": "Completed"}
        for i in range(150)
    ]

    def fake_call(mode, _timeout=None, **params):
        if mode == "queue":
            return {"queue": {"slots": [], "kbpersec": "0"}}
        start = int(params.get("start", 0))
        limit = int(params.get("limit", 100))
        return {"history": {"slots": all_slots[start:start + limit]}}

    monkeypatch.setattr(sab, "_call", fake_call)
    jobs = sab._jobs(time.monotonic() + 30.0)
    assert "nzo_149" in jobs
    assert len(jobs) == 150


def test_sabnzbd_liveness_checks_direct_job_id_before_retiring(tmp_path, monkeypatch):
    from romarr.scheduler import Scheduler

    monkeypatch.setattr(Scheduler, "start", lambda self: None)
    sab = _sab()
    sab.romarr_id = "sab1"
    monkeypatch.setattr(sab, "completed", lambda timeout=None: [])

    def fake_call(mode, _timeout=None, **params):
        assert mode == "history"
        if params.get("nzo_ids") == "nzo_250":
            return {"history": {"slots": [{"nzo_id": "nzo_250", "status": "Completed"}]}}
        return {"history": {"slots": []}}

    monkeypatch.setattr(sab, "_call", fake_call)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "k"})
    service.clients = [sab]
    row = QueueItem("Old Game", "nes", "Old Game (USA)", 1, "grabbed",
                    download_id="nzo_250", download_client="sab1")
    assert service._download_liveness(row) is True
