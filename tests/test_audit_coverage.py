
"""Regression evidence for honest full-platform DAT audit coverage."""
from __future__ import annotations

import http.client
import json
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


def wait_batch(svc, call):
    # Each joined worker starts at most one successor before exiting.
    for _ in range(21):
        thread = svc._audit_thread
        thread.join(timeout=10)
        assert not thread.is_alive()
        if svc._audit_thread is thread:
            return call("GET", "/api/v1/audit")
    raise AssertionError("unexpected extra batch worker")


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

    monkeypatch.setattr(dat, "file_hash_variants", record)
    try:
        started = call("POST", "/api/v1/audit", {"platforms": ["snes", "gba", "nes"]})
        assert [row["status"] for row in started["batch"]] == ["running", "queued", "queued"]
        assert first.wait(timeout=5) and reads == ["snes"]
        assert call("POST", "/api/v1/audit", {"platform": "gba"})["error"]
    finally:
        resume.set()
    completed = wait_batch(svc, call)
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
    final = wait_batch(svc, call)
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
    result = wait_batch(svc, call)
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
    final = wait_batch(svc, call)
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
