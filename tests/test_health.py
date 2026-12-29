"""The Health report and its fixes.

Each test plants one specific fault in a real service object and asserts the
report names it in plain language with a recommended fix, and that the fix
behaves: safe ones run at once, destructive ones refuse without a confirmation
and a fresh backup.
"""

from __future__ import annotations

import dataclasses
import errno
from contextlib import contextmanager
import json
import os
import threading
import time
import urllib.error
import urllib.request
import zipfile
import io
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from romarr import health, health_fixes
from romarr.app import ROMarr, make_handler
from romarr.store import QueueItem


@pytest.fixture
def service(tmp_path, monkeypatch):
    lib = tmp_path / "roms"
    lib.mkdir()
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                  "LIBRARY_PATH": str(lib)})
    # A fresh test box has no helper tools and may have little disk; pin the
    # environment so each test controls exactly the fault it is about.
    monkeypatch.setattr(health, "_tool_path", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(health, "_free_bytes", lambda path: (500 * health.GIB, 1000 * health.GIB))
    monkeypatch.setattr(health, "_write_probe", lambda path: None)
    monkeypatch.setattr(health, "_read_probe", lambda path: None)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda service, env=None: None)
    monkeypatch.setattr(svc, "download_clients", lambda: [])
    monkeypatch.setattr(svc, "libraries_status", lambda: [])
    monkeypatch.setattr(svc, "ggrequestz", lambda: {"configured": False, "ok": False})
    return svc


def ids(report) -> set[str]:
    return {f["id"] for f in report["findings"]}


def by_id(report, fid) -> dict:
    return next(f for f in report["findings"] if f["id"] == fid)


def fix_ids(finding) -> set[str]:
    return {f["id"] for f in finding["fixes"]}


# --- report shape -----------------------------------------------------------

def test_every_finding_has_the_full_plain_language_shape(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": False,
         "detail": "could not reach qBittorrent (ConnectionError)"}]
    report = health.build_report(service)
    assert report["status"] == "error"
    assert report["counts"]["error"] >= 1
    for f in report["findings"]:
        assert set(f) >= {"id", "category", "severity", "title",
                          "explanation", "fix", "fixes", "detail"}
        assert f["severity"] in health.SEVERITIES
        assert f["explanation"] and f["fix"] and f["title"]


def test_a_clean_install_reports_ok_apart_from_info(service):
    report = health.build_report(service)
    assert report["status"] in ("ok", "warning")
    assert report["counts"]["error"] == 0
    assert "summary" in report and report["checks_run"] == len(health.CHECKS)


def test_findings_are_sorted_most_severe_first(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "A", "configured": True, "ok": False, "detail": ""}]
    report = health.build_report(service)
    assert len(report["findings"]) >= 2
    ranks = [health._RANK[f["severity"]] for f in report["findings"]]
    assert ranks == sorted(ranks)


# --- services and credentials ----------------------------------------------

def test_an_unreachable_client_is_explained_with_a_retest_fix(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": False,
         "detail": "could not reach qBittorrent (ConnectionError)"}]
    finding = by_id(health.build_report(service), "unreachable:client:c1")
    assert finding["category"] == "services" and finding["severity"] == "error"
    assert "qBittorrent" in finding["title"]
    assert fix_ids(finding) == {"retest-client:c1"}
    assert all(f["safe"] for f in finding["fixes"])


def test_rejected_client_credentials_are_a_credentials_finding(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": False,
         "detail": "qBittorrent rejected the username or password (401)"}]
    report = health.build_report(service)
    finding = by_id(report, "credentials:client:c1")
    assert finding["category"] == "credentials"
    assert "refused" in finding["title"]
    assert "unreachable:client:c1" not in ids(report)


def test_an_old_qbittorrent_is_an_incompatible_version(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": True,
         "detail": "qBittorrent v4.0.4, signed in"}]
    finding = by_id(health.build_report(service), "version:client:c1")
    assert finding["category"] == "versions"
    assert "4.1.0" in finding["explanation"]


def test_a_current_qbittorrent_is_fine(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": True,
         "detail": "qBittorrent v5.0.2, signed in"}]
    assert "version:client:c1" not in ids(health.build_report(service))


def test_unconfigured_clients_are_not_failures(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "SABnzbd", "configured": False, "ok": False, "detail": ""}]
    assert not any(f["id"].endswith(":c1") for f in health.build_report(service)["findings"])


def test_unreachable_library_and_rejected_romm_credentials(service):
    service.libraries_status = lambda: [
        {"id": "l1", "name": "RomM", "type": "romm", "url": "http://romm:8080",
         "path": "/mnt/roms", "path_exists": True, "path_hint": "", "is_default": True,
         "ok": False, "readable": True, "detail": ""},
        {"id": "l2", "name": "Retrom", "type": "retrom", "url": "http://retrom",
         "path": "/mnt/retrom", "path_exists": True, "path_hint": "", "is_default": False,
         "ok": True, "readable": False, "detail": "401 Unauthorized: bad token"}]
    report = health.build_report(service)
    assert by_id(report, "unreachable:library:l1")["severity"] == "error"
    cred = by_id(report, "credentials:library:l2")
    assert cred["severity"] == "warning"
    assert "retest-library:l2" in fix_ids(cred)


def test_a_missing_library_folder_uses_the_existing_hint(service):
    service.libraries_status = lambda: [
        {"id": "l1", "name": "RomM", "type": "romm", "url": "u", "path": "/mnt/roms",
         "path_exists": False, "path_hint": "Mount your ROMs at /mnt/roms.",
         "is_default": True, "ok": True, "readable": True, "detail": ""}]
    finding = by_id(health.build_report(service), "path-missing:library:l1")
    assert finding["fix"] == "Mount your ROMs at /mnt/roms."


def test_prowlarr_with_a_rejected_key(service, monkeypatch):
    service.store.settings["_prowlarr_url"] = "http://prowlarr:9696"
    service.prowlarr._config = dataclasses.replace(
        service.prowlarr._config, api_key="k" * 32)
    monkeypatch.setattr(service, "test_indexer",
                        lambda cfg: {"ok": False, "message": "Rejected the API key"})
    finding = by_id(health.build_report(service), "credentials:indexer:prowlarr")
    assert "Prowlarr" in finding["title"]
    assert "retest-indexer:prowlarr" in fix_ids(finding)


def test_prowlarr_address_without_a_key_is_a_config_warning(service):
    service.store.settings["_prowlarr_url"] = "http://prowlarr:9696"
    service.prowlarr._config = dataclasses.replace(
        service.prowlarr._config, api_key="")
    assert "config:prowlarr-key" in ids(health.build_report(service))


def test_no_search_source_is_a_note_not_an_error(service):
    finding = by_id(health.build_report(service), "config:no-search-source")
    assert finding["severity"] == "info"


def test_metadata_provider_without_credentials(service):
    service.store.settings["metadata_providers"] = [
        {"id": "m1", "type": "rawg", "enable": True, "api_key": ""},
        {"id": "m2", "type": "nonsense", "enable": True},
        {"id": "m3", "type": "rawg", "enable": False, "api_key": ""}]
    report = health.build_report(service)
    assert "credentials:metadata:m1" in ids(report)
    assert "config:metadata:m2" in ids(report)
    assert not any(i.endswith(":m3") for i in ids(report))
    assert "retest-metadata:m1" in fix_ids(by_id(report, "credentials:metadata:m1"))


def test_a_probe_that_hangs_is_reported_not_waited_for(service):
    release = threading.Event()
    service.download_clients = lambda: release.wait(5) or []
    started = time.monotonic()
    report = health.build_report(service, deadline=0.3)
    release.set()
    assert time.monotonic() - started < 3
    assert "slow:clients" in ids(report)


def test_a_probe_that_raises_becomes_a_finding(service):
    def boom():
        raise RuntimeError("secret-bearing text must not leak")
    service.libraries_status = boom
    finding = by_id(health.build_report(service), "check-failed:libraries")
    assert "secret-bearing" not in json.dumps(finding)


# --- tools -------------------------------------------------------------------

def test_missing_tools_are_named_with_their_consequence(service, monkeypatch):
    """A blocked import names the missing reader and why it is needed."""
    monkeypatch.setattr(health, "_tool_path", lambda name: "")
    service.queue.append(QueueItem(
        game="Example", platform="psx", release="Example.7z", seeders=0,
        state="import-failed", detail="Example.7z is a .7z archive and bsdtar is not installed"))
    report = health.build_report(service)
    assert by_id(report, "tool:bsdtar")["severity"] == "warning"
    assert "7z" in by_id(report, "tool:bsdtar")["explanation"]
    assert not {"tool:7z", "tool:chdman"} & ids(report)


# --- jobs and queue ----------------------------------------------------------

def test_a_failed_job_offers_to_run_it_again(service):
    job = service.scheduler._jobs[0]
    job.last_error = "RuntimeError: indexer exploded"
    finding = by_id(health.build_report(service), f"job-failed:{job.name}")
    assert f"retry-task:{job.name}" in fix_ids(finding)
    assert "indexer exploded" in finding["detail"]


def test_a_job_that_stopped_running_is_stalled(service, monkeypatch):
    job = service.scheduler._jobs[0]
    job.last_error = ""
    monkeypatch.setattr(service.scheduler, "status", lambda: [{
        "name": job.name, "label": job.label, "interval_seconds": 900, "enabled": True,
        "last_run": (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(),
        "last_result": "ok", "last_error": ""}])
    assert f"job-stalled:{job.name}" in ids(health.build_report(service))


def test_a_dead_scheduler_thread_is_an_error(service):
    class Dead:
        def is_alive(self):
            return False
    service.scheduler._thread = Dead()
    finding = by_id(health.build_report(service), "jobs:scheduler-dead")
    assert finding["severity"] == "error"


def test_stalled_downloads_are_found_and_the_sweep_is_offered(service):
    service.store.settings["stalled_timeout_minutes"] = 60
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    service.queue = [
        QueueItem(game="Sonic", platform="genesis", release="Sonic.zip", seeders=0,
                  state="grabbed", at=old),
        QueueItem(game="Fresh", platform="snes", release="Fresh.zip", seeders=3,
                  state="grabbed")]
    finding = by_id(health.build_report(service), "queue:stalled")
    assert "1 download" in finding["title"]
    assert "retry-task:FailedDownloads" in fix_ids(finding)


def test_a_stall_timeout_of_zero_never_reports_stalls(service):
    service.store.settings["stalled_timeout_minutes"] = 0
    old = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
    service.queue = [QueueItem(game="G", platform="snes", release="G.zip", seeders=0,
                               state="grabbed", at=old)]
    assert "queue:stalled" not in ids(health.build_report(service))


# --- disk, permissions, configuration ---------------------------------------

def test_low_disk_space_warns_then_errors(service, monkeypatch):
    monkeypatch.setattr(health, "_free_bytes", lambda p: (5 * health.GIB, 100 * health.GIB))
    report = health.build_report(service)
    assert any(f["category"] == "disk" and f["severity"] == "warning"
               for f in report["findings"])
    monkeypatch.setattr(health, "_free_bytes", lambda p: (1 * health.GIB, 100 * health.GIB))
    assert any(f["category"] == "disk" and f["severity"] == "error"
               for f in health.build_report(service)["findings"])


def test_an_unwritable_folder_is_a_permission_error(service, monkeypatch):
    monkeypatch.setattr(health, "_write_probe", lambda p: PermissionError(errno.EACCES, "Permission denied"))
    report = health.build_report(service)
    finding = next(f for f in report["findings"] if f["category"] == "permissions")
    assert finding["severity"] == "error"
    assert "test file" in finding["explanation"]


def test_real_probe_does_not_depend_on_access_flags(tmp_path, monkeypatch):
    """A filesystem that denies ACCESS can still let this process write."""
    monkeypatch.setattr(health.os, "access", lambda *args, **kwargs: False)
    original = tmp_path / "original.txt"
    original.write_text("unchanged")
    assert health._write_probe(tmp_path) is None
    assert list(tmp_path.iterdir()) == [original]
    assert original.read_text() == "unchanged"


def test_real_probe_cleans_up_after_write_error(tmp_path, monkeypatch):
    """A failed write leaves no new entry and preserves the actual errno."""
    original = health.NamedTemporaryFile

    @contextmanager
    def failing_file(**kwargs):
        with original(**kwargs):
            class Failing:
                def write(self, _data):
                    raise OSError(errno.ENOSPC, "No space left")
            yield Failing()

    monkeypatch.setattr(health, "NamedTemporaryFile", failing_file)
    assert health._write_probe(tmp_path).errno == errno.ENOSPC
    assert not list(tmp_path.iterdir())


def test_directory_read_denied_is_not_reported_as_write_denied(service, monkeypatch, tmp_path):
    """An account can be allowed to write and still be unable to list files."""
    monkeypatch.setattr(health, "_watched_paths", lambda _: {"library 1": tmp_path})
    monkeypatch.setattr(health, "_read_probe", lambda _: PermissionError(errno.EACCES, "Permission denied"))
    monkeypatch.setattr(health, "_write_probe", lambda _: None)
    report = health.build_report(service)
    assert "permission:read:library-1" in ids(report)
    assert "permission:library-1" not in ids(report)


def test_duplicate_paths_are_probed_once_and_storage_errors_are_precise(service, monkeypatch, tmp_path):
    """Multiple clients can share a path, and space errors are not permission errors."""
    monkeypatch.setattr(health, "_watched_paths", lambda _: {"download folder 1": tmp_path,
                                                         "download folder 2": tmp_path})
    attempts = []

    def full(path):
        attempts.append(path)
        return OSError(errno.ENOSPC, "No space left")

    monkeypatch.setattr(health, "_write_probe", full)
    report = health.build_report(service)
    assert attempts == [tmp_path]
    assert {"storage:write-check:download-folder-1", "storage:write-check:download-folder-2"} <= ids(report)
    assert not any(f["category"] == "permissions" for f in report["findings"])


def test_slow_storage_does_not_block_the_health_report(service, monkeypatch):
    """An unresponsive share consumes one slot across report requests."""
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow(path):
        calls.append(path)
        started.set()
        release.wait(5)
        return None

    monkeypatch.setattr(health, "_write_probe", slow)
    monkeypatch.setattr(health, "_free_bytes", lambda _: (health.GIB, 100 * health.GIB))
    try:
        for _ in range(2):
            report = health.build_report(service, deadline=.1)
            assert "slow:storage" in ids(report)
            assert any(f["id"].startswith("disk:") and f["severity"] == "error"
                       for f in report["findings"])
        assert started.is_set()
        assert len(calls) == 1
    finally:
        release.set()
        service._health_inflight["storage"].join(5)


def test_invalid_configuration_is_reported(service):
    service.store.settings["download_clients"] = [
        {"id": "c1", "type": "qbittorrent", "enable": True, "url": "localhost:8080"},
        {"id": "c1", "type": "qbittorrent", "enable": True, "url": "http://ok:8080"}]
    service.store.settings["stalled_timeout_minutes"] = -5
    report = health.build_report(service)
    assert "config:url:download_clients:c1" in ids(report)
    assert "config:duplicate:download_clients:c1" in ids(report)
    assert "config:stall-timeout" in ids(report)


def test_a_check_that_crashes_does_not_hide_the_others(service, monkeypatch):
    def broken(service, probes):
        raise ValueError("kaboom")
    monkeypatch.setattr(health, "CHECKS", (("jobs", broken),) + tuple(
        c for c in health.CHECKS if c[0] == "tools"))
    monkeypatch.setattr(health, "_tool_path", lambda name: "")
    service.queue.append(QueueItem(
        game="Example", platform="psx", release="Example.7z", seeders=0,
        state="import-failed", detail="Example.7z is a .7z archive and bsdtar is not installed"))
    report = health.build_report(service)
    assert "check-failed:jobs" in ids(report)
    assert "tool:bsdtar" in ids(report)


# --- the update path and its lock -------------------------------------------

def make_lock(tmp_path, *, files=(), age=0):
    lock = tmp_path / "romarr-selfupdate.lock"
    lock.mkdir()
    for name in files:
        (lock / name).write_text("x" if name != "run_id" else "abc123def456abc123")
    stamp = time.time() - age
    os.utime(lock, (stamp, stamp))
    return lock


def test_lock_states(tmp_path):
    inspect = health_fixes.inspect_update_lock
    assert inspect(None)["state"] == "absent"
    assert inspect(tmp_path / "nope")["state"] == "absent"
    (tmp_path / "a").mkdir()
    assert inspect(make_lock(tmp_path / "a", age=5))["state"] == "reserving"
    (tmp_path / "b").mkdir()
    assert inspect(make_lock(tmp_path / "b", age=3600))["state"] == "stale"
    (tmp_path / "c").mkdir()
    claimed = make_lock(tmp_path / "c", files=("run_id", "run.sh"), age=3600)
    assert inspect(claimed, active=lambda run_id: True)["state"] == "running"
    assert inspect(claimed, active=lambda run_id: False)["state"] == "recovery"
    assert inspect(claimed, active=lambda run_id: None)["state"] == "unknown"


def test_a_stale_lock_is_found_and_cleared_by_a_safe_fix(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, age=3600)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr("romarr.selfupdate.detect", lambda *a, **k: type(
        "E", (), {"kind": "git", "repo": str(tmp_path), "detail": ""})())
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)
    report = health.build_report(service)
    finding = by_id(report, "update:stale-lock")
    assert fix_ids(finding) == {"clear-update-lock"}
    assert finding["fixes"][0]["safe"] is True
    assert health.apply_fix(service, "clear-update-lock")["ok"] is True
    assert not lock.exists()


def test_a_lock_that_is_not_provably_stale_is_never_cleared(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    result = health.apply_fix(service, "clear-update-lock")
    assert result["ok"] is False and lock.exists()


def test_releasing_a_failed_updates_lock_needs_confirmation_and_a_backup(
        service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr(health_fixes, "unit_active", lambda run_id: False)
    monkeypatch.setattr(health_fixes, "inspect_update_lock",
                        lambda l, **k: {"state": "recovery"})
    # 1. No confirmation: refused, and says so.
    refused = health.apply_fix(service, "release-update-lock")
    assert refused["ok"] is False and refused["needs_confirmation"] is True
    # 2. Confirmed but no backup exists: refused.
    refused = health.apply_fix(service, "release-update-lock", confirm=True)
    assert refused["ok"] is False and refused["needs_backup"] is True
    assert lock.exists()
    # 3. Back up, then confirm: released.
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"] is True
    done = health.apply_fix(service, "release-update-lock", confirm=True)
    assert done["ok"] is True
    assert not lock.exists()


def test_an_old_backup_does_not_count(service, tmp_path, monkeypatch):
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    backup = health_fixes.latest_backup(service)
    stamp = time.time() - 3 * 86400
    os.utime(backup, (stamp, stamp))
    lock = make_lock(tmp_path, files=("run_id",), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr(health_fixes, "unit_active", lambda run_id: False)
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["needs_backup"] is True and lock.exists()


def test_backup_is_private_and_pruned(service):
    Path(service.store.path).write_text('{"secret": "kept-locally"}')
    for n in range(health_fixes.BACKUPS_KEPT + 3):
        time.sleep(0.01)
        health_fixes.create_backup(service)
        stamp = time.time() + n
        os.utime(health_fixes.latest_backup(service), (stamp, stamp))
    files = list(health_fixes.backup_dir(service).glob("romarr-*.json.bak"))
    assert len(files) <= health_fixes.BACKUPS_KEPT
    if os.name == "posix":
        assert (files[0].stat().st_mode & 0o777) == 0o600


def test_the_failed_update_log_is_surfaced(service, monkeypatch, tmp_path):
    env = type("E", (), {"kind": "git", "repo": str(tmp_path), "detail": ""})()
    monkeypatch.setattr("romarr.selfupdate.detect", lambda *a, **k: env)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("romarr.update_safety.read_log",
                        lambda e, n=40: "STATUS: CODE ROLLED BACK; RECOVERY REQUIRED")
    assert "update:last-failed" in ids(health.build_report(service))


def test_an_install_that_cannot_update_itself_says_so(service, monkeypatch):
    env = type("E", (), {"kind": "none", "repo": "", "detail": "no git checkout"})()
    monkeypatch.setattr("romarr.selfupdate.detect", lambda *a, **k: env)
    assert by_id(health.build_report(service), "update:unknown-install")["severity"] == "info"


# --- the other safe fixes ----------------------------------------------------

def test_unknown_fixes_are_refused(service):
    assert health.apply_fix(service, "format-disk")["ok"] is False
    assert health.apply_fix(service, "")["ok"] is False


def test_retest_client_runs_the_real_test(service, monkeypatch):
    service.store.settings["download_clients"] = [
        {"id": "c1", "type": "qbittorrent", "enable": True, "url": "http://x:1",
         "password": "pw-never-echoed"}]
    seen = {}
    monkeypatch.setattr(service, "test_client",
                        lambda cfg: seen.update(cfg=cfg) or {"ok": True, "message": "Connected"})
    result = health.apply_fix(service, "retest-client:c1")
    assert result == {"ok": True, "message": "Connected"}
    assert seen["cfg"]["id"] == "c1"
    assert health.apply_fix(service, "retest-client:gone")["ok"] is False


def test_retest_messages_are_scrubbed(service, monkeypatch):
    service.store.settings["download_clients"] = [{"id": "c1", "type": "qbittorrent"}]
    monkeypatch.setattr(service, "test_client", lambda cfg: {
        "ok": False, "message": "failed http://u:hunter2pass@host/x?apikey=ABCDEF123456"})
    message = health.apply_fix(service, "retest-client:c1")["message"]
    assert "hunter2pass" not in message and "ABCDEF123456" not in message


def test_retest_indexer_and_library(service, monkeypatch):
    service.store.settings["indexers"] = [
        {"id": "i1", "type": "torznab", "url": "http://x", "api_key": "k"}]
    monkeypatch.setattr(service, "test_indexer", lambda cfg: {"ok": True, "message": "Connected"})
    assert health.apply_fix(service, "retest-indexer:i1")["ok"] is True
    assert health.apply_fix(service, "retest-indexer:nope")["ok"] is False
    monkeypatch.setattr(service, "test_library", lambda cfg: {"ok": True, "message": "ok"})
    service.game_libraries = [({"id": "l1", "is_default": True}, object())]
    assert health.apply_fix(service, "retest-library:l1")["ok"] is True
    assert health.apply_fix(service, "retest-library:default")["ok"] is True
    assert health.apply_fix(service, "retest-library:zzz")["ok"] is False


def test_retry_task_reports_the_task_outcome(service):
    job = service.scheduler._jobs[0]
    job.run = lambda: "did the thing"
    assert health.apply_fix(service, f"retry-task:{job.name}") == {
        "ok": True, "message": "did the thing"}
    job.run = lambda: (_ for _ in ()).throw(RuntimeError("still broken"))
    again = health.apply_fix(service, f"retry-task:{job.name}")
    assert again["ok"] is False and "still broken" in again["message"]
    assert health.apply_fix(service, "retry-task:NoSuchTask")["ok"] is False


# --- over HTTP ---------------------------------------------------------------

@pytest.fixture
def health_request_done():
    """Signal only after the server finishes the request and its outcome log."""
    return threading.Event()


@pytest.fixture
def served(service, health_request_done):
    service.auth.api_key = "test-key-health-0123456789"

    class ObservedHandler(make_handler(service)):
        def _health_request(self, handler):
            """Signal completion after the real response attempt and logging."""
            try:
                return super()._health_request(handler)
            finally:
                health_request_done.set()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ObservedHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield service, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _call(url, *, method="GET", body=None, key=None):
    request = urllib.request.Request(url, method=method)
    if body is not None:
        request.add_header("Content-Type", "application/json")
        request.data = json.dumps(body).encode()
    if key:
        request.add_header("X-Api-Key", key)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


KEY = "test-key-health-0123456789"


def test_http_report_needs_a_credential_and_answers_json(served):
    _service, url = served
    assert _call(url + "/api/v1/health/report")[0] in (401, 302)
    status, body, _ = _call(url + "/api/v1/health/report", key=KEY)
    report = json.loads(body)
    assert status == 200 and report["status"] in ("ok", "warning", "error")


@pytest.mark.parametrize(("report", "outcome", "level"), [
    ({"ok": True}, "completed", "INFO"),
    ({"ok": True, "truncated": True}, "partial", "WARNING"),
    ({"ok": True, "coverage_complete": False}, "partial", "WARNING"),
    ({"ok": False}, "unavailable", "WARNING"),
])
def test_http_library_doctor_logs_scan_outcome(served, monkeypatch, caplog, health_request_done,
                                               report, outcome, level):
    """An explicit scan records its result, never the library data."""
    from romarr import app

    _service, url = served
    payload = {**report, "root": "/example/private-library"}
    monkeypatch.setattr(app, "scan_library_health", lambda *_args, **_kwargs: payload)
    with caplog.at_level("INFO", logger="romarr.app"):
        status, body, _headers = _call(url + "/api/v1/doctor/scan?max_files=3", key=KEY)
        assert health_request_done.wait(5), "request outcome did not finish"
    assert status == 200 and json.loads(body) == payload
    records = [r for r in caplog.records if r.getMessage().startswith("Health Library Doctor scan ")]
    assert len(records) == 1
    record = records[0]
    assert record.levelname == level
    message = record.getMessage()
    assert message.startswith(f"Health Library Doctor scan {outcome} (")
    assert message.endswith(" ms)")
    assert "/example/private-library" not in message and KEY not in message


def test_http_library_doctor_logs_partial_on_directory_read_error(served, monkeypatch, caplog,
                                                                health_request_done):
    """An unreadable folder stays partial without leaking its path into the log."""
    from romarr import library_doctor

    svc, url = served
    library = Path(svc.library).resolve()
    (library / "visible.nes").write_bytes(b"example")
    unreadable = library / "private-unreadable-folder"
    unreadable.mkdir()
    real_scandir = library_doctor._scoped_scandir

    def scandir_with_error(base, path, identity):
        """Raises a PermissionError when the path matches the unreadable marker, otherwise delegates to the real scandir function."""
        if path == unreadable:
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(base, path, identity)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", scandir_with_error)
    with caplog.at_level("INFO", logger="romarr.app"):
        status, body, _headers = _call(url + "/api/v1/doctor/scan", key=KEY)
        assert health_request_done.wait(5), "request outcome did not finish"
    report = json.loads(body)
    assert status == 200 and report["ok"] is True
    assert report["total_files"] == 1 and report["truncated"] is False
    assert report["coverage_complete"] is False
    records = [r for r in caplog.records if r.getMessage().startswith("Health Library Doctor scan ")]
    assert len(records) == 1 and records[0].levelname == "WARNING"
    message = records[0].getMessage()
    assert message.startswith("Health Library Doctor scan partial (") and message.endswith(" ms)")
    assert str(unreadable) not in message and KEY not in message

@pytest.mark.parametrize("fail", [False, True])
def test_http_revision_upgrades_logs_scan_outcome(served, monkeypatch, caplog, health_request_done, fail):
    """Log the scan outcome and time without changing its HTTP response."""
    from romarr import app

    _service, url = served
    payload = {"scanned": 1, "upgradeable_count": 1, "tier_breakdown": {"beta": 1},
               "opportunities": [{"file_name": "example-library-private.sfc"}]}

    def scan(_games):
        if fail:
            raise RuntimeError("synthetic revision scan error")
        return payload

    monkeypatch.setattr(app, "scan_upgrade_candidates", scan)
    with caplog.at_level("INFO", logger="romarr.app"):
        status, body, _ = _call(url + "/api/v1/upgrades/revisions", key=KEY)
        assert health_request_done.wait(5), "request outcome did not finish"
    assert status == (500 if fail else 200)
    assert json.loads(body) == ({"error": "RuntimeError: synthetic revision scan error"} if fail else payload)
    prefix = "Health Revision Upgrades scan "
    records = [record for record in caplog.records if record.getMessage().startswith(prefix)]
    assert len(records) == 1
    assert records[0].levelname == ("WARNING" if fail else "INFO")
    outcome = "failed" if fail else "completed"
    message = records[0].getMessage()
    assert message.startswith(f"{prefix}{outcome} (") and message.endswith(" ms)")
    assert message.removeprefix(f"{prefix}{outcome} (").removesuffix(" ms)").isdecimal()


def test_http_fix_endpoint_statuses(served):
    _service, url = served
    assert _call(url + "/api/v1/health/fix", method="POST", body={}, key=KEY)[0] == 400
    status, body, _ = _call(url + "/api/v1/health/fix", method="POST",
                            body={"id": "release-update-lock"}, key=KEY)
    assert status == 409 and json.loads(body)["needs_confirmation"] is True
    status, _b, _h = _call(url + "/api/v1/health/fix", method="POST",
                           body={"id": "create-backup"}, key=KEY)
    assert status in (200, 409)


def test_http_support_bundle_is_a_zip_download(served):
    _service, url = served
    assert _call(url + "/api/v1/health/support-bundle")[0] in (401, 302)
    status, body, headers = _call(url + "/api/v1/health/support-bundle", key=KEY)
    assert status == 200 and headers["Content-Type"] == "application/zip"
    assert "attachment" in headers["Content-Disposition"]
    assert "romarr-support-" in headers["Content-Disposition"]
    names = zipfile.ZipFile(io.BytesIO(body)).namelist()
    assert "report.json" in names and "README.txt" in names
    assert KEY.encode() not in body


# --- plugins and the metadata re-test ----------------------------------------

def test_plugin_problems_are_reported(service, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "available", lambda: True)
    monkeypatch.setattr(hub, "sandbox_state", lambda: (False, "pyseccomp is not installed"))
    monkeypatch.setattr(hub, "plugins", lambda: {
        "error": "catalogue offline",
        "items": [{"slug": "good", "installed": True},
                  {"slug": "bad", "installed": True, "error": "manifest invalid"},
                  {"slug": "away", "installed": False, "error": "ignored"}]})
    report = health.build_report(service)
    assert {"plugins:unconfined", "plugins:catalogue", "plugin:bad"} <= ids(report)
    assert "plugin:good" not in ids(report) and "plugin:away" not in ids(report)
    assert "manifest invalid" in by_id(report, "plugin:bad")["detail"]


def test_an_unreadable_plugin_list_is_a_finding(service, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "available", lambda: True)
    monkeypatch.setattr(hub, "sandbox_state", lambda: (True, ""))

    def boom():
        raise OSError("disk")
    monkeypatch.setattr(hub, "plugins", boom)
    assert "plugins:unreadable" in ids(health.build_report(service))


def test_without_the_hub_there_are_no_plugin_findings(service, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "available", lambda: False)
    assert not any(f["category"] == "plugins" for f in health.build_report(service)["findings"])


def test_retest_metadata_reports_found_empty_and_error(service, monkeypatch):
    from romarr import metadata
    service.store.settings["metadata_providers"] = [
        {"id": "m1", "type": "rawg", "enable": True, "api_key": "k"}]
    spec = metadata.PROVIDERS["rawg"]
    found = type("Info", (), {"found": True})()
    empty = type("Info", (), {"found": False})()
    monkeypatch.setitem(spec, "lookup", lambda cfg, term: found)
    assert health.apply_fix(service, "retest-metadata:m1")["ok"] is True
    monkeypatch.setitem(spec, "lookup", lambda cfg, term: empty)
    assert "found nothing" in health.apply_fix(service, "retest-metadata:m1")["message"]

    def boom(cfg, term):
        raise RuntimeError("down")
    monkeypatch.setitem(spec, "lookup", boom)
    assert "RuntimeError" in health.apply_fix(service, "retest-metadata:m1")["message"]
    assert health.apply_fix(service, "retest-metadata:zzz")["ok"] is False


def test_a_fix_that_raises_is_an_answer_not_a_crash(service, monkeypatch):
    monkeypatch.setitem(health_fixes.HANDLERS, "retry-task",
                        lambda s, a: (_ for _ in ()).throw(ValueError("nope")))
    result = health.apply_fix(service, "retry-task:x")
    assert result["ok"] is False and "ValueError" in result["message"]


def test_backup_with_no_settings_file_is_refused(service):
    path = Path(service.store.path)
    if path.exists():
        path.unlink()
    assert health.apply_fix(service, "create-backup")["ok"] is False


# --- review fixes ------------------------------------------------------------

def test_every_displayed_field_is_scrubbed_of_url_credentials(service):
    service.libraries_status = lambda: [
        {"id": "l1", "name": "RomM", "type": "romm",
         "url": "http://admin:s3cretpw@library:8080", "path": "/mnt/roms",
         "path_exists": True, "path_hint": "", "is_default": True,
         "ok": False, "readable": True, "detail": ""}]
    blob = json.dumps(health.build_report(service))
    assert "s3cretpw" not in blob


def test_a_failed_gg_requestz_probe_is_reported(service):
    def boom():
        raise RuntimeError("down")
    service.ggrequestz = boom
    assert "check-failed:ggrequestz" in ids(health.build_report(service))


def test_a_hung_probe_is_not_restarted_by_the_next_report(service):
    release = threading.Event()
    calls = []

    def hang():
        calls.append(1)
        release.wait(5)
        return []
    service.download_clients = hang
    health.build_report(service, deadline=0.2)
    second = health.build_report(service, deadline=0.2)
    release.set()
    assert len(calls) == 1
    assert "slow:clients" in ids(second)


def test_a_download_the_client_says_is_alive_is_not_stalled(service, monkeypatch):
    service.store.settings["stalled_timeout_minutes"] = 60
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    row = QueueItem(game="Big", platform="psx", release="Big.zip", seeders=3,
                    state="grabbed", at=old)
    service.queue = [row]
    monkeypatch.setattr(service, "_download_liveness", lambda r: True)
    assert "queue:stalled" not in ids(health.build_report(service))


def test_time_spent_waiting_in_the_client_queue_does_not_count(service):
    service.store.settings["stalled_timeout_minutes"] = 60
    now = datetime.now(timezone.utc)
    row = QueueItem(game="Queued", platform="psx", release="Queued.zip", seeders=3,
                    state="grabbed", at=(now - timedelta(hours=5)).isoformat())
    row.waited_at = (now - timedelta(minutes=5)).isoformat(timespec="seconds")
    service.queue = [row]
    assert "queue:stalled" not in ids(health.build_report(service))


def test_the_stall_probe_leaves_the_row_as_it_found_it(service, monkeypatch):
    service.store.settings["stalled_timeout_minutes"] = 60
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    row = QueueItem(game="G", platform="psx", release="G.zip", seeders=1,
                    state="grabbed", at=old)
    service.queue = [row]

    def noting(r):
        assert r is not row, "the probe must work on a detached copy"
        r.waited_at = "2020-01-01T00:00:00+00:00"
        return False
    monkeypatch.setattr(service, "_download_liveness", noting)
    health.build_report(service)
    assert getattr(row, "waited_at", "") == ""


def test_an_unanswered_service_manager_never_makes_a_lock_releasable(
        service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr(health_fixes, "unit_active", lambda run_id: None)
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False and lock.exists()


def test_a_lock_that_changes_during_release_is_put_back(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    answers = iter([{"state": "recovery"}, {"state": "running"}])
    monkeypatch.setattr(health_fixes, "inspect_update_lock", lambda l, **k: next(answers))
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False and result["state"] == "running"
    assert lock.exists(), "a live worker's lock must be restored"
    assert not list(tmp_path.glob("*.releasing-*"))


def test_a_new_lock_taken_during_release_is_never_deleted(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    state = {"calls": 0}

    def inspect(path, **kwargs):
        state["calls"] += 1
        if state["calls"] == 2:
            lock.mkdir()          # a new update reserved the freed name
            (lock / "run_id").write_text("new-worker")
            return {"state": "running"}
        return {"state": "recovery"}
    monkeypatch.setattr(health_fixes, "inspect_update_lock", inspect)
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False
    assert (lock / "run_id").read_text() == "new-worker"


def test_a_backup_of_an_old_settings_file_counts_as_fresh(service):
    source = Path(service.store.path)
    source.write_text("{}")
    stamp = time.time() - 5 * 86400
    os.utime(source, (stamp, stamp))
    assert health.apply_fix(service, "create-backup")["ok"]
    assert health_fixes.backup_age_seconds(service) < 60


def test_retrying_the_update_check_never_installs(service, monkeypatch):
    seen = {}
    monkeypatch.setattr(service, "check_update",
                        lambda manual=False: seen.update(manual=manual) or {"message": "up to date"})
    result = health.apply_fix(service, "retry-task:UpdateCheck")
    assert result == {"ok": True, "message": "up to date"}
    assert seen["manual"] is True


def test_http_fix_rejects_a_non_object_body(served):
    _service, url = served
    for payload in ([], None, "x", 5):
        status, _b, _h = _call(url + "/api/v1/health/fix", method="POST",
                               body=payload, key=KEY)
        assert status == 400, payload


def test_an_unreachable_client_is_not_evidence_of_a_stall(service, monkeypatch):
    service.store.settings["stalled_timeout_minutes"] = 60
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    service.queue = [QueueItem(game="G", platform="psx", release="G.zip", seeders=1,
                               state="grabbed", at=old)]

    class Down:
        configured = True
        protocol = "torrent"

        def completed(self, **kw):
            raise ConnectionError("down")

        def torrents(self):
            raise ConnectionError("down")
    service.clients = [Down()]
    assert service._download_liveness(service.queue[0]) is None
    assert service._is_download_active_or_complete(service.queue[0]) is False
    assert "queue:stalled" not in ids(health.build_report(service))


def test_retrying_decompress_is_only_a_dry_run(service, monkeypatch):
    seen = {}
    monkeypatch.setattr(service, "decompress_batch",
                        lambda directory="", delete_originals=False, dry_run=False:
                        seen.update(dry=dry_run, delete=delete_originals) or {"message": "preview"})
    assert health.apply_fix(service, "retry-task:Decompress")["ok"] is True
    assert seen == {"dry": True, "delete": False}


def test_a_busy_task_refusal_is_a_failure_not_a_success(service, monkeypatch):
    monkeypatch.setattr(service, "check_update",
                        lambda manual=False: {"ok": False, "busy": True,
                                              "message": "an update check is already running"})
    result = health.apply_fix(service, "retry-task:UpdateCheck")
    assert result["ok"] is False and "already running" in result["message"]


def test_a_lock_swapped_for_a_new_claim_before_the_rename_is_not_deleted(
        service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    real = health_fixes.inspect_update_lock

    def swap_after_inspection(path, **kwargs):
        verdict = real(path, **kwargs) if path == lock else {"state": "recovery"}
        if path == lock and not swap_after_inspection.done:
            swap_after_inspection.done = True
            verdict = {"state": "recovery"}
            import shutil
            shutil.rmtree(lock)            # the old lock goes away...
            lock.mkdir()                   # ...and a new update claims the name
            (lock / "run_id").write_text("brand-new-worker")
        return verdict
    swap_after_inspection.done = False
    monkeypatch.setattr(health_fixes, "inspect_update_lock", swap_after_inspection)
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False
    assert (lock / "run_id").read_text() == "brand-new-worker"


@pytest.mark.parametrize("failure", ["stat", "cue"])
def test_library_doctor_reports_partial_coverage_on_file_read_errors(tmp_path, monkeypatch, failure):
    """A failed directory entry stat or descriptor read leaves scan coverage incomplete."""
    from romarr import library_doctor

    root = tmp_path / "library"
    (root / "psx").mkdir(parents=True)
    cue = root / "psx" / "Example Game.cue"
    cue.write_text('FILE "Example Game.bin" BINARY\n')
    (root / "psx" / "Example Game.bin").write_bytes(b"x" * 16)

    if failure == "stat":
        real_scandir = library_doctor._scoped_scandir

        class UnreadableEntry:
            """Simulates a file entry that raises a PermissionError when its stat method is called."""
            name = "Example Game.bin"

            def stat(self, *, follow_symlinks):
                """Raises a PermissionError to simulate an unreadable file entry."""
                _ = follow_symlinks
                raise PermissionError(13, "Permission denied")

        from contextlib import contextmanager

        @contextmanager
        def scandir(base, path, identity):
            """Yields an UnreadableEntry for the specific game file and delegates other entries to the real scandir function."""
            with real_scandir(base, path, identity) as entries:
                yield (UnreadableEntry() if entry.name == "Example Game.bin" else entry
                       for entry in entries)

        monkeypatch.setattr(library_doctor, "_scoped_scandir", scandir)
    else:
        def unreadable_descriptor(*_args, **_kwargs):
            """Raises a PermissionError to simulate an unreadable file descriptor."""
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(library_doctor, "_read_inventory_descriptor", unreadable_descriptor)

    partial = library_doctor.scan_library_health(root)
    assert partial["coverage_complete"] is False
    assert partial["total_files"] > 0
    monkeypatch.undo()
    clean = library_doctor.scan_library_health(root)
    assert clean["coverage_complete"] is True


def test_health_report_bounds_independent_checks_and_unknown_backup(service, monkeypatch):
    """Slow plugin/update/backup checks must not stall or look completed."""
    release = threading.Event()
    calls = []

    def blocked_backup(_service):
        calls.append("backup")
        release.wait()
        return {"exists": True, "age_seconds": 0, "fresh": True}

    def blocked_check(_service, _probes):
        calls.append("plugins")
        release.wait()
        return []

    monkeypatch.setattr(health, "_backup_state", blocked_backup)
    monkeypatch.setattr(health, "CHECKS", tuple(
        (name, blocked_check if name == "plugins" else check)
        for name, check in health.CHECKS))
    try:
        for _ in range(2):
            started = time.monotonic()
            report = health.build_report(service, deadline=.1)
            assert time.monotonic() - started < .7
            assert "slow:plugins" in ids(report)
            assert "slow:backup" in ids(report)
            assert report["status"] != "ok"
            assert report["checks_run"] < report["checks_total"]
            assert report["backup"] == {"exists": None, "age_seconds": None, "fresh": None}
        assert calls.count("backup") == calls.count("plugins") == 1
    finally:
        release.set()
        for thread in service.__dict__.get("_health_inflight", {}).values():
            thread.join(2)


@pytest.mark.parametrize("failure", ["listing", "stat"])
def test_health_backup_read_failure_is_unknown_and_repair_refuses(service, monkeypatch, failure):
    """An inaccessible existing backup is not evidence that no backup exists."""
    folder = health_fixes.backup_dir(service)
    folder.mkdir()
    backup = folder / "romarr-test.json.bak"
    backup.write_text("{}")
    if failure == "listing":
        iterdir = Path.iterdir

        def denied_listing(path):
            if path == folder:
                raise PermissionError("backup directory unavailable")
            return iterdir(path)

        monkeypatch.setattr(Path, "iterdir", denied_listing)
    else:
        stat = Path.stat

        def denied_stat(path, *args, **kwargs):
            if path == backup:
                raise PermissionError("backup metadata unavailable")
            return stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", denied_stat)
    report = health.build_report(service)
    assert report["backup"] == {"exists": None, "age_seconds": None, "fresh": None}
    assert "check-failed:backup" in ids(report)
    assert health.apply_fix(service, "release-update-lock", confirm=True)["needs_backup"]


def test_health_no_backup_directory_is_known_missing(service):
    assert health.build_report(service)["backup"] == {
        "exists": False, "age_seconds": None, "fresh": False}


def test_health_report_distinguishes_timeout_and_configuration(service):
    """Local configuration failures and timeouts are not credential refusals."""
    service.download_clients = lambda: [
        {"id": "timeout", "name": "Client 1", "configured": True, "ok": False,
         "detail": "ReadTimeout: service timed out"},
        {"id": "setup", "name": "Client 2", "configured": True, "ok": False,
         "detail": "the API key field still holds the masked placeholder"},
    ]
    report = health.build_report(service)
    assert "timeout:client:timeout" in ids(report)
    assert "config:client:setup" in ids(report)
    assert "credentials:client:setup" not in ids(report)


@pytest.mark.parametrize("detail", [
    "The API key contains a line break, space, or invalid character. Paste it again from qBittorrent.",
    "qBittorrent requires a login: set a username and password, or an API key (qBittorrent 5.2+)",
])
def test_health_qbittorrent_setup_messages_are_configuration_errors(service, detail):
    """Malformed or missing login settings are not unreachable clients."""
    service.download_clients = lambda: [
        {"id": "qbit", "name": "qBittorrent", "configured": True, "ok": False,
         "detail": detail},
    ]
    report = health.build_report(service)
    assert "config:client:qbit" in ids(report)
    assert "unreachable:client:qbit" not in ids(report)
    assert "credentials:client:qbit" not in ids(report)


def test_health_report_does_not_flag_unused_archive_tools(service, monkeypatch):
    """An archive reader is optional until a real import needs it."""
    monkeypatch.setattr(health, "_tool_path", lambda _: "")
    from romarr import library
    monkeypatch.setattr(library, "rar_tool", lambda: None)
    assert not any(i.startswith("tool:") for i in ids(health.build_report(service)))
    service.queue.append(QueueItem(
        game="Example", platform="psx", release="Example.rar", seeders=0,
        state="import-failed", detail="bsdtar reads one part at a time, so it cannot join them."))
    assert "tool:rar-blocked" in ids(health.build_report(service))


def test_health_storage_probe_uses_client_mapping_and_does_not_probe_invalid_path(service, monkeypatch, tmp_path):
    """Report the actual local mapped path and skip a malformed override."""
    local = tmp_path / "mounted"
    local.mkdir()
    (local / "complete").mkdir()
    service.store.settings["download_clients"] = [
        {"id": "valid", "save_path": "/remote/complete", "remote_path": "/remote", "local_path": str(local)},
        {"id": "invalid", "save_path": "/untouched", "remote_path": "/untouched", "local_path": ""},
        {"id": "disabled", "enable": False, "save_path": "/disabled"},
    ]
    written = []
    monkeypatch.setattr(health, "_write_probe", lambda path: written.append(path))
    report = health.build_report(service)
    assert local / "complete" in written
    assert Path("/remote/complete") not in written
    assert Path("/untouched") not in written
    assert Path("/disabled") not in written
    assert "storage:mapping:download-folder-2" in ids(report)


def test_health_report_missing_or_unreadable_storage_is_not_healthy(service, monkeypatch, tmp_path):
    """Missing paths or failed disk capacity queries are explicit findings."""
    missing = tmp_path / "absent"
    monkeypatch.setattr(health, "_watched_paths", lambda _: {"library 1": missing})
    monkeypatch.setattr(health, "_read_probe", lambda _: FileNotFoundError(errno.ENOENT, "not found"))
    monkeypatch.setattr(health, "_write_probe", lambda _: FileNotFoundError(errno.ENOENT, "not found"))
    monkeypatch.setattr(health, "_free_bytes", lambda _: None)
    report = health.build_report(service)
    assert "storage:missing:library-1" in ids(report)
    assert "disk:unavailable:library-1" in ids(report)


def test_health_report_configured_dat_and_local_scanner_capability(service, monkeypatch):
    """Warn only for configured DAT and scanner capabilities that are missing."""
    from romarr import scanners
    monkeypatch.setattr(scanners, "defender_path", lambda: "")
    service.store.settings["dat_path"] = "/not-loaded"
    service.store.settings["scanner_defender_enabled"] = True
    monkeypatch.setattr(service, "dats_status", lambda: {"loaded": 0, "loading": False})
    report = health.build_report(service)
    assert "capability:dats" in ids(report)
    assert "capability:defender" in ids(report)


def test_health_mapping_rejects_traversal_and_invalid_global_prefix(service, tmp_path):
    """A health write probe must never use a mapping to leave its local mount."""
    local = tmp_path / "mount"
    local.mkdir()
    service.store.settings["remote_path_mappings"] = [{"remote": "/remote", "local": str(local)}]
    with pytest.raises(ValueError):
        health._download_probe_path(service, {"save_path": "/remote/../outside"})
    service.store.settings["remote_path_mappings"].append({"remote": "/remote/complete", "local": ""})
    with pytest.raises(ValueError):
        health._download_probe_path(service, {"save_path": "/remote/complete"})
    assert health._download_probe_path(service, {"save_path": "/remote/other"}) == local / "other"


def test_health_mapping_checks_actual_global_destination_spelling(service, tmp_path):
    """Global mappings preserve spaces; per-client mappings trim them."""
    local = tmp_path / "mount"
    local.mkdir()
    service.store.settings["remote_path_mappings"] = [
        {"remote": "/remote", "local": " " + str(local)},
    ]
    with pytest.raises(ValueError):
        health._download_probe_path(service, {"save_path": "/remote/file"})
    row = {"save_path": "/remote/file", "remote_path": " /remote ",
           "local_path": " " + str(local) + " "}
    assert health._download_probe_path(service, row) == local / "file"


def test_health_romm_version_timeout_becomes_warning(service, monkeypatch):
    """An unavailable version result cannot silently count as a completed check."""
    release = threading.Event()
    monkeypatch.setattr(health, "_romm_versions", lambda _: release.wait(1))
    try:
        report = health.build_report(service, deadline=.1)
        assert "slow:romm_versions" in ids(report)
        assert report["checks_run"] < report["checks_total"]
    finally:
        release.set()
        service._health_inflight["romm_versions"].join(2)


def test_health_does_not_claim_root_only_mapping_works_when_importer_cannot_resolve_it(service, tmp_path):
    """Do not probe a filesystem root mapping the actual importer cannot use."""
    from romarr.library import map_remote_path
    mapping = {"remote": "/__romarr_health_example__", "local": tmp_path.anchor}
    raw = mapping["remote"] + "/child"
    intended = Path(tmp_path.anchor) / "child"
    assert map_remote_path(raw, [mapping]) != intended
    service.store.settings["remote_path_mappings"] = [mapping]
    with pytest.raises(ValueError):
        health._download_probe_path(service, {"save_path": raw})


def test_http_library_doctor_uses_enabled_configured_roots(served, tmp_path, caplog, health_request_done):
    """Scan both enabled library paths, not disabled or unused default paths."""
    svc, url = served
    first, second, disabled = (tmp_path / name for name in ("first", "second", "disabled"))
    for root in (first, second, disabled):
        root.mkdir()
    (first / "Game.nes").write_bytes(b"a")
    (second / "second-empty.nes").touch()
    (disabled / "not-checked.nes").touch()
    # Replace the seeded settings for this isolated test.
    svc.store.settings["libraries"] = []
    for root, enabled in ((first, True), (second, True), (disabled, False)):
        svc.store.put_item("libraries", {"type": "folder", "path": str(root), "enable": enabled})
    with caplog.at_level("INFO", logger="romarr.app"):
        status, body, _headers = _call(url + "/api/v1/doctor/scan", key=KEY)
        assert health_request_done.wait(5), "request outcome did not finish"
    report = json.loads(body)
    assert status == 200 and report["coverage_complete"]
    assert report["total_files"] == 2
    assert report["empty_files"] == [str(second.resolve() / "second-empty.nes")]
    assert {row["path"] for row in report["roots"]} == {str(first.resolve()), str(second.resolve())}
    assert any("Health Library Doctor scan completed" in record.getMessage() for record in caplog.records)


def test_http_library_doctor_identifies_unreadable_single_configured_root(served, tmp_path, monkeypatch):
    """Retain the failing configured folder's coverage row on a read refusal."""
    from romarr import library_doctor

    svc, url = served
    denied = tmp_path / "unreadable"
    denied.mkdir()
    svc.store.settings["libraries"] = []
    svc.store.put_item("libraries", {"type": "folder", "path": str(denied), "enable": True})
    real_scandir = library_doctor._scoped_scandir

    def refuse_root(base, path, identity):
        if path == denied.resolve():
            raise PermissionError("denied")
        return real_scandir(base, path, identity)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", refuse_root)
    status, body, _headers = _call(url + "/api/v1/doctor/scan", key=KEY)
    report = json.loads(body)
    assert status == 200 and not report["ok"]
    assert report["coverage_complete"] is False
    assert report["roots"] == [{
        "path": str(denied.resolve()), "ok": False, "coverage_complete": False,
        "files_checked": None, "error": "Library folder could not be read.",
    }]


def test_http_library_doctor_does_not_fall_back_when_all_libraries_disabled(served):
    """No configuration uses the default; explicitly disabled roots do not."""
    svc, url = served
    (Path(svc.library) / "default.nes").write_bytes(b"default")
    svc.store.settings["libraries"] = []
    status, body, _headers = _call(url + "/api/v1/doctor/scan", key=KEY)
    assert status == 200 and json.loads(body)["total_files"] == 1
    svc.store.put_item("libraries", {"type": "folder", "path": str(svc.library), "enable": False})
    status, body, _headers = _call(url + "/api/v1/doctor/scan", key=KEY)
    report = json.loads(body)
    assert status == 200 and not report["ok"]
    assert report["roots"] == [] and report["coverage_complete"] is False


def test_http_library_doctor_enabled_empty_path_uses_default(served, tmp_path):
    """An enabled library with an empty configured path retains its default fallback."""
    svc, url = served
    (Path(svc.library) / "default.nes").write_bytes(b"default")
    other = tmp_path / "other"
    other.mkdir()
    (other / "other.nes").write_bytes(b"other")
    svc.store.settings["libraries"] = []
    svc.store.put_item("libraries", {"type": "folder", "path": "", "enable": True})
    svc.store.put_item("libraries", {"type": "folder", "path": str(other), "enable": True})
    status, body, _headers = _call(url + "/api/v1/doctor/scan", key=KEY)
    report = json.loads(body)
    assert status == 200 and report["coverage_complete"] and report["total_files"] == 2
    assert {row["path"] for row in report["roots"]} == {str(Path(svc.library).resolve()), str(other.resolve())}
