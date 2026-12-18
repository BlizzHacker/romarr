
"""Regression evidence for honest full-platform DAT audit coverage."""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import time
import threading
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from romarr import dat
from romarr.app import ROMarr, make_handler


@pytest.fixture
def audit_http(tmp_path):
    svc = ROMarr({
        "ROMARR_DATA": str(tmp_path / "state.json"),
        "LIBRARY_PATH": str(tmp_path / "library"),
        "ROMARR_API_KEY": "local-audit-fixture",
    })
    svc.dats = dat.DatIndex()
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def call(method, path, body=None):
            headers = {"X-Api-Key": "local-audit-fixture", "X-ROMarr-Request": "1"}
            request_body = None
            if body is not None:
                headers["Content-Type"] = "application/json"
                request_body = json.dumps(body)
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            try:
                conn.request(method, path, request_body, headers)
                response = conn.getresponse()
                payload = json.loads(response.read())
                assert response.status == 200, payload
                return payload
            finally:
                conn.close()

        try:
            yield svc, call, f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _changed_state(svc, call, seconds=25):
    svc._audit_thread.join(timeout=seconds)
    assert not svc._audit_thread.is_alive()
    return call("GET", "/api/v1/audit")


def test_audit_http_covers_the_file_past_the_old_fifty_thousand_cap(audit_http, monkeypatch):
    """A past-cap duplicate is processed in the same deterministic comparison."""
    svc, call, _ = audit_http
    shelf = svc.library / "snes"
    shelf.mkdir(parents=True)
    sample = shelf / "sample.sfc"
    sample.write_bytes(b"synthetic file")
    stamp = sample.lstat()
    ready, resume = threading.Event(), threading.Event()

    @dataclass(frozen=True, order=True)
    class Candidate:
        number: int

        @property
        def name(self):
            return f"{self.number:05d}.sfc"

        @property
        def stem(self):
            return self.name[:-4]

        suffix = ".sfc"
        parent = shelf

        def lstat(self):
            return stamp

        def relative_to(self, _library):
            return Path("snes") / self.name

    def contents(path):
        if path.number == 0:
            ready.set()
            assert resume.wait(timeout=10)
        number = 0 if path.number == 50_000 else path.number
        return ({"sha1": f"{number:040x}"},)

    monkeypatch.setattr(svc, "_audit_files",
                        lambda *_: (Candidate(i) for i in range(50_000, -1, -1)))
    monkeypatch.setattr(dat, "file_hash_variants", contents)
    previous_sha = "b" * 40
    other_sha = "a" * 40
    svc.hashes.add(previous_sha, "Previously indexed", "snes", True, "snes/old.sfc")
    svc.hashes.add(other_sha, "Other platform", "gba", True, "gba/other.gba")
    svc.hashes.save(strict=True)
    saved = svc.hashes.path.read_bytes()

    try:
        response = call("POST", "/api/v1/audit", {"platform": "snes"})
        assert response["status"] == "running"
        assert ready.wait(timeout=10)
        progress = call("GET", "/api/v1/audit")
        assert progress["status"] == "running"
        assert (progress["scanned"], progress["attempted"], progress["total"]) == (0, 1, 50_001)
        assert svc.hashes.by_sha1(previous_sha) is not None
        assert svc.hashes.path.read_bytes() == saved
        # An unrelated import can add evidence during the audit without being
        # replaced by a snapshot that was taken before the worker started.
        concurrent_sha = "f" * 40
        svc.hashes.add(concurrent_sha, "Concurrent import", "gba", True, "gba/new.gba")
        svc.hashes.save(strict=True)
    finally:
        resume.set()

    final = _changed_state(svc, call)
    assert (final["status"], final["scanned"], final["total"], final["skipped"]) == (
        "done", 50_001, 50_001, 0)
    assert final["attempted"] == 50_001
    assert final["duplicates"] == [{
        "file": "snes/50000.sfc", "same_as": "snes/00000.sfc",
        "sha1": "0" * 40, "size": stamp.st_size,
    }]
    assert svc.hashes.by_sha1(previous_sha) is None
    assert svc.hashes.by_sha1(other_sha) is not None
    assert svc.hashes.by_sha1(concurrent_sha) is not None
    assert final["indexed"] == 50_002  # 50,000 audit hashes and two other-platform hashes
    persisted = type(svc.hashes)(svc.hashes.path)
    persisted.load()
    assert len(persisted) == final["indexed"]


@pytest.mark.parametrize("failure", ["read", "change"])
def test_partial_audit_http_keeps_index_and_has_no_quarantine(audit_http, monkeypatch, failure):
    svc, call, _ = audit_http
    shelf = svc.library / "snes"
    shelf.mkdir(parents=True)
    (shelf / "a.sfc").write_bytes(b"two identical files")
    (shelf / "b.sfc").write_bytes(b"two identical files")
    omitted = shelf / "c.sfc"
    omitted.write_bytes(b"unread/changed file")
    real_variants = dat.file_hash_variants

    def variants(path):
        if path != omitted:
            return real_variants(path)
        if failure == "read":
            raise OSError("fixture read error")
        result = real_variants(path)
        path.write_bytes(b"longer payload after verification")
        return result

    monkeypatch.setattr(dat, "file_hash_variants", variants)
    old_sha = "c" * 40
    svc.hashes.add(old_sha, "Previously indexed", "snes", True, "snes/previous.sfc")
    svc.hashes.save(strict=True)
    saved = svc.hashes.path.read_bytes()

    call("POST", "/api/v1/audit", {"platform": "snes"})
    final = _changed_state(svc, call)
    assert (final["status"], final["total"], final["attempted"], final["scanned"], final["skipped"]) == (
        "partial", 3, 3, 2, 1)
    assert final["unknown"] == 2 and len(final["duplicates"]) == 1
    assert svc.hashes.by_sha1(old_sha) is not None and svc.hashes.path.read_bytes() == saved
    assert call("GET", "/api/v1/audit/quarantine")["preview"]["groups"] == []
    response = call("POST", "/api/v1/audit/quarantine/move", {
        "platform": "snes", "files": [final["duplicates"][0]],
        "audit_id": final["audit_id"],
    })
    assert "completed audit" in response["error"]
    assert (shelf / "b.sfc").is_file()


def test_missing_platform_never_replaces_previously_saved_index(audit_http):
    svc, call, _ = audit_http
    old_sha = "d" * 40
    svc.hashes.add(old_sha, "Missing mount", "snes", True, "snes/previous.sfc")
    svc.hashes.save(strict=True)
    saved = svc.hashes.path.read_bytes()
    call("POST", "/api/v1/audit", {"platform": "snes"})
    final = _changed_state(svc, call)
    assert final["status"] == "partial" and "unavailable" in final["error"]
    assert svc.hashes.by_sha1(old_sha) is not None and svc.hashes.path.read_bytes() == saved


def test_unreadable_subtree_never_publishes_a_partial_inventory(audit_http, monkeypatch):
    svc, call, _ = audit_http
    shelf = svc.library / "snes"
    shelf.mkdir(parents=True)
    (shelf / "a.sfc").write_bytes(b"readable sibling")
    old_sha = "e" * 40
    svc.hashes.add(old_sha, "Last complete", "snes", True, "snes/previous.sfc")
    svc.hashes.save(strict=True)
    saved = svc.hashes.path.read_bytes()

    def broken_walk(path, *, onerror):
        yield str(path), ["private-subtree"], ["a.sfc"]
        onerror(PermissionError("fixture unreadable subtree"))

    monkeypatch.setattr("romarr.app.os.walk", broken_walk)
    call("POST", "/api/v1/audit", {"platform": "snes"})
    final = _changed_state(svc, call)
    assert final["status"] == "failed" and final["attempted"] == 0
    assert svc.hashes.by_sha1(old_sha) is not None and svc.hashes.path.read_bytes() == saved


def test_partial_audit_browser_does_not_claim_complete_or_show_quarantine(audit_http, managed_chromium):
    svc, _, base = audit_http
    pw, browser = managed_chromium
    svc._audit_state = {
        "status": "partial", "platform": "snes", "scanned": 50_000, "total": 50_001,
        "started": "fixture", "error": "Some files changed or could not be read.",
        "duplicates": [{"file": "snes/b.sfc", "same_as": "snes/a.sfc", "sha1": "a" * 40, "size": 8}],
    }
    page = browser.new_page(extra_http_headers={"X-Api-Key": "local-audit-fixture"})
    try:
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/")
                   else route.abort())
        page.goto(base + "/#stats")
        page.locator("#stats-advanced-toggle").click()
        panel = page.locator("#au-out")
        pw.expect(panel.get_by_role("status")).to_have_text("Incomplete · 50,000 of 50,001 files checked")
        pw.expect(panel.get_by_text("The previous hash index was kept.", exact=False)).to_be_visible()
        pw.expect(panel.get_by_text("Complete", exact=True)).to_have_count(0)
        pw.expect(panel.get_by_role("button", name="Quarantine Selected", exact=False)).to_have_count(0)
    finally:
        page.close()


def seed(svc):
    for platform, suffix in (("snes", "sfc"), ("gba", "gba"), ("nes", "nes")):
        folder = svc.library / platform
        folder.mkdir(parents=True)
        (folder / f"sample.{suffix}").write_bytes(platform.encode())


def wait_batch(call, seconds=25):
    # The worker reference is replaced before Thread.start() at each handoff.
    # Observe completion through the same batch status the UI polls instead.
    deadline = time.monotonic() + seconds
    while True:
        state = call("GET", "/api/v1/audit")
        rows = state["batch"]
        if rows and all(row["status"] not in {"queued", "running"} for row in rows):
            return state
        if time.monotonic() >= deadline:
            pytest.fail(f"audit batch did not finish: {rows}")
        time.sleep(0.25)  # Keep long-running tests below the API request budget.


def test_audit_batch_checks_platforms_serially_and_keeps_only_final_quarantine_review(audit_http, monkeypatch):
    svc, call, _ = audit_http
    seed(svc)
    first, resume = threading.Event(), threading.Event()
    real_hash = dat.file_hash_variants
    reads = []

    def record(path):
        reads.append(path.parent.name)
        if path.parent.name == "snes":
            first.set()
            assert resume.wait(timeout=10)
        return real_hash(path)

    original_start = threading.Thread.start
    successor_published, start_successor = threading.Event(), threading.Event()

    def pause_successor(thread):
        if thread.name == "romarr-audit" and reads == ["snes"]:
            successor_published.set()
            assert start_successor.wait(timeout=10)
        return original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", pause_successor)
    monkeypatch.setattr(dat, "file_hash_variants", record)
    try:
        started = call("POST", "/api/v1/audit", {"platforms": ["snes", "gba", "nes"]})
        assert [row["status"] for row in started["batch"]] == ["running", "queued", "queued"]
        assert first.wait(timeout=5) and reads == ["snes"]
        assert call("POST", "/api/v1/audit", {"platform": "gba"})["error"]
    finally:
        resume.set()
    try:
        assert successor_published.wait(timeout=5)
        # Pin the failure window instead of relying on hosted timing.
        assert svc._audit_thread.ident is None

        def poll_during_handoff(method, path):
            start_successor.set()
            return call(method, path)

        completed = wait_batch(poll_during_handoff)
    finally:
        start_successor.set()
    assert reads == ["snes", "gba", "nes"]
    assert [row["status"] for row in completed["batch"]] == ["done", "done", "done"]
    assert [row["scanned"] for row in completed["batch"]] == [1, 1, 1]
    assert completed["platform"] == "nes"
    assert set(svc.hashes.platforms()) == {"snes", "gba", "nes"}
    assert call("POST", "/api/v1/audit/quarantine/move",
                {"platform": "snes", "files": []})["error"]


def test_audit_batch_cancel_pending_leaves_current_and_existing_indexes(audit_http, monkeypatch):
    svc, call, _ = audit_http
    seed(svc)
    first, resume = threading.Event(), threading.Event()
    prior_sha = "b" * 40
    svc.hashes.add(prior_sha, "Keep me", "gba", True, "gba/old.gba")
    svc.hashes.save(strict=True)
    real_hash = dat.file_hash_variants

    def record(path):
        assert path.parent.name == "snes"
        first.set()
        assert resume.wait(timeout=10)
        return real_hash(path)

    monkeypatch.setattr(dat, "file_hash_variants", record)
    try:
        call("POST", "/api/v1/audit", {"platforms": ["snes", "gba"]})
        assert first.wait(timeout=5)
        stopped = call("POST", "/api/v1/audit", {"action": "clear_pending"})
        assert [row["status"] for row in stopped["batch"]] == ["running", "cancelled"]
    finally:
        resume.set()
    final = wait_batch(call)
    assert [row["status"] for row in final["batch"]] == ["done", "cancelled"]
    assert svc.hashes.by_sha1(prior_sha) is not None


def test_audit_batch_stops_on_partial_and_rejects_invalid_batches(audit_http, monkeypatch):
    svc, call, _ = audit_http
    seed(svc)
    for values in ([], ["snes", "snEs"], ["snes", "unrecognized slug"], ["snes"] * 21, "snes"):
        assert call("POST", "/api/v1/audit", {"platforms": values})["error"]
    assert svc._audit_thread is None
    prior_sha = "a" * 40
    svc.hashes.add(prior_sha, "Old index", "snes", True, "snes/old.sfc")
    svc.hashes.save(strict=True)
    old_bytes = svc.hashes.path.read_bytes()
    def broken(path):
        assert path.parent.name == "snes"
        raise OSError("fixture disk error")
    monkeypatch.setattr(dat, "file_hash_variants", broken)
    call("POST", "/api/v1/audit", {"platforms": ["snes", "gba"]})
    result = wait_batch(call)
    assert result["status"] == "partial"
    assert [row["status"] for row in result["batch"]] == ["partial", "cancelled"]
    assert svc.hashes.path.read_bytes() == old_bytes



def test_audit_batch_does_not_follow_a_changed_library_setting(audit_http, monkeypatch):
    svc, call, _ = audit_http
    seed(svc)
    ready, resume = threading.Event(), threading.Event()
    real_hash = dat.file_hash_variants

    def record(path):
        assert path.parent.name == "snes"
        ready.set()
        assert resume.wait(timeout=10)
        return real_hash(path)

    monkeypatch.setattr(dat, "file_hash_variants", record)
    try:
        call("POST", "/api/v1/audit", {"platforms": ["snes", "gba"]})
        assert ready.wait(timeout=5)
        svc.dats = dat.DatIndex()
    finally:
        resume.set()
    final = wait_batch(call)
    assert [row["status"] for row in final["batch"]] == ["done", "cancelled"]
    assert final["batch"][1]["reason"] == "The library location or DATs changed."


def test_audit_batch_browser_start_and_stop_pending(audit_http, managed_chromium, monkeypatch):
    svc, _, base = audit_http
    pw, browser = managed_chromium
    seed(svc)
    ready, resume = threading.Event(), threading.Event()
    real_hash = dat.file_hash_variants

    def record(path):
        assert path.parent.name == "snes"
        ready.set()
        assert resume.wait(timeout=15)
        return real_hash(path)

    monkeypatch.setattr(dat, "file_hash_variants", record)
    page = browser.new_page(extra_http_headers={"X-Api-Key": "local-audit-fixture"})
    try:
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/")
                   else route.abort())
        page.goto(base + "/#stats")
        page.locator("#stats-advanced-toggle").click()
        select = page.locator("#au-plat")
        pw.expect(select).to_be_enabled(timeout=10000)
        for slug in ("snes", "gba"):
            select.select_option(slug, force=True)
            page.get_by_role("button", name="Add to Batch").click()
        page.get_by_role("button", name="Start Batch").click()
        assert ready.wait(timeout=5)
        summary = page.get_by_role("list", name="Audit batch status")
        pw.expect(summary.get_by_text("Queued", exact=False)).to_have_count(1)
        page.get_by_role("button", name="Stop After Current").click()
        pw.expect(summary.get_by_text("Not started", exact=False)).to_have_count(1)
        resume.set()
        pw.expect(summary.get_by_text("Complete", exact=False)).to_have_count(1, timeout=10000)
    finally:
        resume.set()
        page.close()

def test_ps2_parallel_iso_http_is_opt_in_bounded_and_ordered(audit_http, monkeypatch):
    svc, call, _ = audit_http
    shelf = svc.library / "ps2"
    shelf.mkdir(parents=True)
    for name, contents in (("a.iso", b"same"), ("b.iso", b"same"), ("c.iso", b"different")):
        (shelf / name).write_bytes(contents)
    for invalid in ({"platform": "snes", "parallel_iso": True},
                    {"platforms": ["ps2"], "parallel_iso": True},
                    {"platform": "ps2", "parallel_iso": 2}):
        assert call("POST", "/api/v1/audit", invalid)["error"]
    assert svc._audit_thread is None

    call("POST", "/api/v1/audit", {"platform": "ps2"})
    serial = _changed_state(svc, call)
    assert serial["status"] == "done" and "parallel_iso" not in serial
    assert serial["scanned"] == 3

    started, release = threading.Event(), threading.Event()
    real_hash = dat.file_hash_variants
    reads = set()
    guard = threading.Lock()

    def prepare(path):
        with guard:
            reads.add(path.name)
            if reads == {"a.iso", "b.iso"}:
                started.set()
        if path.name in {"a.iso", "b.iso"}:
            assert release.wait(8)
        return real_hash(path)

    monkeypatch.setattr(dat, "file_hash_variants", prepare)
    try:
        result = call("POST", "/api/v1/audit", {"platform": "ps2", "parallel_iso": True})
        assert result["parallel_iso"] is True
        assert started.wait(5)
        assert reads == {"a.iso", "b.iso"}
        # Both workers can be inside prepare() before the coordinator
        # publishes the current file. Wait for that separate state transition.
        deadline = time.monotonic() + 5
        status = call("GET", "/api/v1/audit")
        while status["current"] != "a.iso" and time.monotonic() < deadline:
            time.sleep(0.01)
            status = call("GET", "/api/v1/audit")
        assert status["current"] == "a.iso"
        assert (status["scanned"], status["attempted"], status["total"]) == (0, 1, 3)
    finally:
        release.set()

    parallel = _changed_state(svc, call)
    compare = ("status", "scanned", "attempted", "skipped", "total", "verified",
               "bad", "unknown", "bytes_done", "indexed", "duplicates")
    assert {k: parallel[k] for k in compare} == {k: serial[k] for k in compare}
    assert parallel["duplicates"][0]["same_as"] == "ps2/a.iso"
    assert reads == {"a.iso", "b.iso", "c.iso"}


@pytest.mark.parametrize("failure", ["read", "change"])
def test_ps2_parallel_iso_partial_preserves_index_and_blocks_quarantine(audit_http, monkeypatch, failure):
    svc, call, _ = audit_http
    shelf = svc.library / "ps2"
    shelf.mkdir(parents=True)
    (shelf / "a.iso").write_bytes(b"two equal fixtures")
    (shelf / "b.iso").write_bytes(b"two equal fixtures")
    problem = shelf / "d.iso"
    (shelf / "c.iso").write_bytes(b"another fixture")
    problem.write_bytes(b"fixture to change")
    before_sha = "0" * 40
    svc.hashes.add(before_sha, "Keep", "ps2", True, "ps2/old.iso")
    svc.hashes.save(strict=True)
    old = svc.hashes.path.read_bytes()
    real_hash = dat.file_hash_variants

    def fail(path):
        if path == problem and failure == "read":
            raise OSError("synthetic read failure")
        variants = real_hash(path)
        if path == problem and failure == "change":
            path.write_bytes(b"different size than initial file")
        return variants

    monkeypatch.setattr(dat, "file_hash_variants", fail)
    call("POST", "/api/v1/audit", {"platform": "ps2", "parallel_iso": True})
    result = _changed_state(svc, call)
    assert (result["status"], result["scanned"], result["skipped"]) == ("partial", 3, 1)
    assert svc.hashes.by_sha1(before_sha) is not None
    assert svc.hashes.path.read_bytes() == old
    assert call("GET", "/api/v1/audit/quarantine")["preview"]["groups"] == []
    assert "completed audit" in call("POST", "/api/v1/audit/quarantine/move", {
        "platform": "ps2", "files": result["duplicates"], "audit_id": result["audit_id"],
    })["error"]
    assert (shelf / "b.iso").is_file()


def test_ps2_parallel_iso_browser_is_unchecked_and_excluded_from_batches(audit_http, managed_chromium):
    svc, call, base = audit_http
    pw, browser = managed_chromium
    seed(svc)
    folder = svc.library / "ps2"
    folder.mkdir(parents=True)
    (folder / "file-a.iso").write_bytes(b"fixture A")
    (folder / "file-b.iso").write_bytes(b"fixture B")
    page = browser.new_page(extra_http_headers={"X-Api-Key": "local-audit-fixture"})
    try:
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/")
                   else route.abort())
        page.goto(base + "/#stats")
        page.locator("#stats-advanced-toggle").click()
        select = page.locator("#au-plat")
        pw.expect(select).to_be_enabled(timeout=10000)
        select.select_option("snes", force=True)
        checkbox = page.locator("#au-parallel-iso")
        pw.expect(checkbox).to_be_hidden()
        select.select_option("ps2", force=True)
        pw.expect(checkbox).not_to_be_checked()
        checkbox.check()
        with page.expect_response(lambda resp: resp.request.method == "POST" and resp.url.endswith("/api/v1/audit")) as audit:
            page.get_by_role("button", name="Audit", exact=True).click()
        assert audit.value.request.post_data_json == {"platform": "ps2", "parallel_iso": True}
        assert _changed_state(svc, call)["parallel_iso"] is True
        page.get_by_role("button", name="Add to Batch").click(timeout=8000)
        with page.expect_response(lambda resp: resp.request.method == "POST" and resp.url.endswith("/api/v1/audit")) as batch:
            page.get_by_role("button", name="Start Batch").click()
        assert batch.value.request.post_data_json == {"platforms": ["ps2"]}
        assert "parallel_iso" not in _changed_state(svc, call)
    finally:
        page.close()


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX SIGTERM delivery")
@pytest.mark.parametrize("release_on_stop", [False, True])
def test_sigterm_cleans_up_romarr_while_opt_in_iso_readers_are_stuck(tmp_path, release_on_stop):
    # Start the real server and make only its two synthetic ISO reads block.
    # Markers avoid relying on timing to prove both readers reached the block.
    child = r"""
import atexit
import faulthandler
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

# A stuck bootstrap should leave a stack in the fixture's private log.
faulthandler.dump_traceback_later(105)
from romarr import app, dat

root = Path(sys.argv[1])
release_on_stop = sys.argv[2] == "True"
resume = threading.Event()
hash_file = dat.file_hash_variants

class FixtureService(app.ROMarr):
    def __init__(self, env, **kwargs):
        super().__init__(env, **kwargs)
        self.dats = dat.DatIndex()
        self.hashes.add("a" * 40, "Prior entry", "ps2", True, "ps2/prior.iso")
        self.hashes.save(strict=True)
        (root / "index-path").write_text(str(self.hashes.path), encoding="utf-8")
        self.cloud_jobs = SimpleNamespace(unmount_all=self.fixture_unmount)
        self.cloud = SimpleNamespace(close=(root / "cloud-closed").touch)

    def fixture_unmount(self):
        (root / "cloud-unmounted").touch()
        if release_on_stop:
            resume.set()
            self._audit_thread.join(timeout=5)
            if not self._audit_thread.is_alive():
                (root / "audit-stopped").touch()

    def load_dats_in_background(self):
        return False

class FixtureServer(app.ThreadingHTTPServer):
    def serve_forever(self):
        faulthandler.cancel_dump_traceback_later()
        port = root / "port.tmp"
        port.write_text(str(self.server_port), encoding="utf-8")
        port.rename(root / "port")
        super().serve_forever()

    def server_close(self):
        super().server_close()
        (root / "server-closed").touch()

def block(path):
    (root / (path.name + ".reading")).touch()
    if path.name in ("a.iso", "b.iso"):
        resume.wait()
    return hash_file(path)

app.ROMarr = FixtureService
app.ThreadingHTTPServer = FixtureServer
dat.file_hash_variants = block
atexit.register((root / "clean-exit").touch)
app.serve(0, env={"ROMARR_HOST": "127.0.0.1",
                  "ROMARR_DATA": str(root / "state.json"),
                  "LIBRARY_PATH": str(root / "library"),
                  "ROMARR_API_KEY": "local-audit-fixture"})
"""
    shelf = tmp_path / "library" / "ps2"
    shelf.mkdir(parents=True)
    for name in ("a.iso", "b.iso", "c.iso"):
        (shelf / name).write_bytes(b"synthetic disc")
    child_log = tmp_path / "server.stderr"
    with child_log.open("wb") as log:
        proc = subprocess.Popen([sys.executable, "-c", child, str(tmp_path), str(release_on_stop)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
                                cwd=Path(__file__).resolve().parents[1])

    def await_file(path, timeout=15):
        deadline = time.monotonic() + timeout
        while not path.exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.01)
        if not path.exists():
            with child_log.open("rb") as log:
                log.seek(max(0, child_log.stat().st_size - 4096))
                detail = log.read(4096).decode(errors="replace")
            pytest.fail(f"server did not create {path.name} within {timeout}s "
                        f"(exit={proc.poll()}): {detail}")

    try:
        port_file = tmp_path / "port"
        # Match scripts/prove_platform.py: hosted macOS can take ~40s to
        # bring up ROMarr. This does not extend the audit or SIGTERM wait.
        await_file(port_file, timeout=120)
        index = Path((tmp_path / "index-path").read_text(encoding="utf-8"))
        before = index.read_bytes()
        conn = http.client.HTTPConnection("127.0.0.1", int(port_file.read_text()), timeout=5)
        try:
            conn.request("POST", "/api/v1/audit",
                         json.dumps({"platform": "ps2", "parallel_iso": True}),
                         {"X-Api-Key": "local-audit-fixture", "X-ROMarr-Request": "1"})
            response = conn.getresponse()
            assert response.status == 200
            assert json.loads(response.read())["parallel_iso"] is True
        finally:
            conn.close()
        for name in ("a.iso", "b.iso"):
            await_file(tmp_path / (name + ".reading"))
        proc.terminate()
        assert proc.wait(timeout=8) == 0
        assert (tmp_path / "server-closed").exists()
        assert (tmp_path / "clean-exit").exists()
        assert (tmp_path / "cloud-unmounted").exists()
        assert (tmp_path / "cloud-closed").exists()
        if release_on_stop:
            assert (tmp_path / "audit-stopped").exists()
        assert not (tmp_path / "c.iso.reading").exists()
        assert index.read_bytes() == before
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
