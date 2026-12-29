"""Health operation outcomes use the actual HTTP boundary and fixed log data."""

import json
import logging
import socketserver
import threading
from http.client import HTTPConnection, IncompleteRead
from http.server import ThreadingHTTPServer

import pytest

from romarr import app


@pytest.fixture
def server(tmp_path):
    """Serve the real handler over loopback with an explicit credential."""
    service = app.ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                          "LIBRARY_PATH": str(tmp_path / "library")})
    service.auth.api_key = f"health-diagnostic-{tmp_path.name}"
    done = threading.Event()

    class ObservedHandler(app.make_handler(service)):
        def _health_request(self, handler):
            """Wait for the request's final outcome rather than socket read timing."""
            try:
                return super()._health_request(handler)
            finally:
                done.set()

    service._test_health_done = done
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ObservedHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield service, httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(server, path, *, data=None, auth=True):
    """Return the real HTTP status and response bytes."""
    service, port = server
    headers = {"X-Api-Key": service.auth.api_key} if auth else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    service._test_health_done.clear()
    try:
        connection.request("POST" if data is not None else "GET", path,
                           body=json.dumps(data).encode() if data is not None else None,
                           headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()
        assert service._test_health_done.wait(5), "request outcome did not finish"


def outcomes(caplog, operation):
    """Extract only operation outcomes rather than unrelated service logs."""
    return [r for r in caplog.records if r.name == "romarr.app"
            and r.getMessage().startswith(f"Health {operation} ")]


def test_report_deduplicated_but_changed_health_recorded(server, monkeypatch, caplog):
    """Periodic identical outcomes are coalesced; changed health is not."""
    payload = {"status": "ok", "private": "unlogged-secret"}
    monkeypatch.setattr(app.health, "build_report", lambda _service: payload)
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        assert request(server, "/api/v1/health/report")[0] == 200
        assert request(server, "/api/v1/health/report")[0] == 200
        payload["status"] = "error"
        assert request(server, "/api/v1/health/report")[0] == 200
        payload["status"] = "ok"
        assert request(server, "/api/v1/health/report")[0] == 200
        payload["status"] = "error"
        assert request(server, "/api/v1/health/report")[0] == 200
    records = outcomes(caplog, "report")
    assert [r.levelname for r in records] == ["INFO", "ERROR", "INFO", "ERROR"]
    assert "unlogged-secret" not in caplog.text


def test_health_http_200_application_failure_and_repeated_manual_scan(server, monkeypatch, caplog):
    """A scan's application failure is not a successful HTTP operation."""
    monkeypatch.setattr(app, "scan_library_health", lambda *_a, **_k: {"ok": False, "error": "/private"})
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        for _ in range(2):
            assert request(server, "/api/v1/doctor/scan?max_files=3")[0] == 200
    records = outcomes(caplog, "Library Doctor scan")
    assert len(records) == 2
    assert all(r.levelname == "WARNING" and "unavailable" in r.getMessage() for r in records)
    assert "/private" not in caplog.text


def test_backup_and_denial_log_without_credentials(server, monkeypatch, caplog):
    """Backup success and refusal are explicit; repeated denied requests coalesce."""
    monkeypatch.setattr(app.health, "apply_fix", lambda *_a, **_k: {"ok": True, "backup": "/private"})
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        assert request(server, "/api/v1/health/fix", data={"id": "create-backup"})[0] == 200
        for _ in range(2):
            assert request(server, "/api/v1/health/report?extra=unlogged-secret", auth=False)[0] == 401
    assert len(outcomes(caplog, "backup")) == 1
    assert len(outcomes(caplog, "report")) == 1
    assert "unauthorised" in outcomes(caplog, "report")[0].getMessage()
    assert "unlogged-secret" not in caplog.text
    assert "/private" not in caplog.text


def test_unexpected_health_exception_does_not_log_raw_traceback(server, monkeypatch, caplog):
    """The response contract stays intact but private exception text is not logged."""
    def broken(_service):
        raise RuntimeError("private-credential")

    monkeypatch.setattr(app.health, "build_report", broken)
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        assert request(server, "/api/v1/health/report")[0] == 500
    records = outcomes(caplog, "report")
    assert len(records) == 1 and records[0].levelname == "ERROR"
    assert "private-credential" not in caplog.text
    assert records[0].exc_info is None


def test_bundle_partial_outcome_and_authentication(server, monkeypatch, caplog):
    """A real ZIP with unavailable sections is warning-level, not completed."""
    service, _url = server

    def broken():
        raise RuntimeError("bundle-private-credential")

    monkeypatch.setattr(service, "status", broken)
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        assert request(server, "/api/v1/health/support-bundle", auth=False)[0] == 401
        code, blob = request(server, "/api/v1/health/support-bundle")
    assert code == 200 and blob.startswith(b"PK")
    records = outcomes(caplog, "support bundle")
    assert len(records) == 2
    assert "unauthorised" in records[0].getMessage()
    assert "partial" in records[1].getMessage()
    assert records[1].levelname == "WARNING"
    assert "bundle-private-credential" not in caplog.text


def test_bundle_denial_after_success_is_recorded(server, monkeypatch, caplog):
    """Only consecutive identical denials coalesce; manual downloads still log."""
    monkeypatch.setattr(app.support_bundle, "build_bundle", lambda *_a, **_k: b"PK")
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        for authorised, expected in ((False, 401), (False, 401), (True, 200),
                                     (True, 200), (False, 401), (False, 401)):
            assert request(server, "/api/v1/health/support-bundle", auth=authorised)[0] == expected
    assert [record.getMessage().split()[3] for record in outcomes(caplog, "support bundle")] == [
        "unauthorised", "completed", "completed", "unauthorised",
    ]


def test_health_summary_emitted_under_coalescing_lock(server, monkeypatch):
    """The log ring sees outcome changes in the same order as cache updates."""
    service, _port = server
    emitted = []
    original_log = app.log.log

    def log(level, message, *args, **kwargs):
        if message.startswith("Health %s"):
            emitted.append((service._lock.locked(), args[1]))
        original_log(level, message, *args, **kwargs)

    monkeypatch.setattr(app.log, "log", log)
    payload = {"status": "ok"}
    monkeypatch.setattr(app.health, "build_report", lambda _service: payload)
    assert request(server, "/api/v1/health/report")[0] == 200
    payload["status"] = "error"
    assert request(server, "/api/v1/health/report")[0] == 200
    assert request(server, "/api/v1/health/report")[0] == 200
    assert emitted == [(True, "completed"), (True, "error")]


def test_bundle_incomplete_report_is_partial(server, monkeypatch, caplog):
    """A collected report is still partial if actual checks could not run."""
    monkeypatch.setattr(app.health, "build_report", lambda _service: {
        "status": "warning", "checks_run": 1, "checks_total": 2,
        "backup": {"exists": None},
    })
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        code, blob = request(server, "/api/v1/health/support-bundle")
    assert code == 200 and blob.startswith(b"PK")
    records = outcomes(caplog, "support bundle")
    assert len(records) == 1 and "partial" in records[0].getMessage()
    assert records[0].levelname == "WARNING"


@pytest.mark.parametrize(("failure", "outcome", "level"), [
    (TimeoutError, "failed", "ERROR"),
    (BrokenPipeError, "cancelled", "INFO"),
])
def test_bundle_write_failure_logs_actual_outcome(server, monkeypatch, caplog, failure, outcome, level):
    """A ZIP write failure must not emit success or append another HTTP response."""
    monkeypatch.setattr(app.support_bundle, "build_bundle", lambda *_a, **_k: b"PK" + b"z" * 1024)
    original_write = socketserver._SocketWriter.write

    def write(writer, data):
        if data.startswith(b"PK"):
            raise failure("private-transfer-credential")
        return original_write(writer, data)

    monkeypatch.setattr(socketserver._SocketWriter, "write", write)
    with caplog.at_level(logging.INFO, logger="romarr.app"), pytest.raises(IncompleteRead) as exc:
        request(server, "/api/v1/health/support-bundle")
    assert exc.value.partial == b""
    records = outcomes(caplog, "support bundle")
    assert len(records) == 1
    assert outcome in records[0].getMessage() and records[0].levelname == level
    assert "private-transfer-credential" not in caplog.text
    assert records[0].exc_info is None


def test_doctor_partial_ownership_reports_warning_without_walk_error(server, monkeypatch, caplog):
    """An incomplete ownership result is partial even without a directory exception."""
    monkeypatch.setattr(app, "scan_library_health", lambda *_a, **_k: {
        "ok": True, "coverage_complete": False, "total_files": 2,
    })
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        assert request(server, "/api/v1/doctor/scan")[0] == 200
    records = outcomes(caplog, "Library Doctor scan")
    assert len(records) == 1 and records[0].levelname == "WARNING"
    assert "partial" in records[0].getMessage()


def test_doctor_truncated_report_keeps_unknown_estimates_through_http(server, caplog):
    """An actual capped scan returns unknown estimates and logs partial coverage."""
    from pathlib import Path

    service, _port = server
    library = Path(service.library)
    library.mkdir(parents=True, exist_ok=True)
    for name in ("first.iso", "second.iso"):
        (library / name).write_bytes(b"example")
    with caplog.at_level(logging.INFO, logger="romarr.app"):
        code, body = request(server, "/api/v1/doctor/scan?max_files=1")
    result = json.loads(body)
    assert code == 200 and result["ok"] and result["truncated"] and not result["coverage_complete"]
    assert result["summary"]["duplicate_groups"] is None
    assert result["summary"]["compressible_disc_count"] is None
    assert result["summary"]["estimated_compression_savings_bytes"] is None
    assert result["duplicate_groups"] == result["compressible_discs"] == []
    records = outcomes(caplog, "Library Doctor scan")
    assert len(records) == 1 and records[0].levelname == "WARNING"
    assert "partial" in records[0].getMessage()
