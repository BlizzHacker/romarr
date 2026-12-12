"""Synthetic browser uploads through the real authenticated ROMarr handler."""

import hashlib
import io
import os
from pathlib import Path
import socket
import threading
import time
import zipfile

import pytest
import requests

from http.server import ThreadingHTTPServer
from romarr import manual_upload
from romarr.app import ROMarr, make_handler
from test_manual_adopt import NES_ROM, dat_for

PREFIX = "/api/v1/manualimport/upload/"
KEY = {"X-Api-Key": "upload-fixture-only"}
RAW = {"Content-Type": "application/octet-stream", **KEY}


@pytest.fixture
def upload_server(tmp_path):
    """Serve isolated uploads and a folder library with one synthetic DAT."""
    library = tmp_path / "library"
    library.mkdir()
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                  "ROMARR_API_KEY": KEY["X-Api-Key"],
                  "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(library)})
    svc.store.put_item("libraries", {"type": "folder", "name": "Shelf",
                                    "enable": True, "path": str(library), "is_default": True})
    svc.reload_libraries()
    svc.dats = dat_for("Sample Game", NES_ROM)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with requests.Session() as http:
            http.trust_env = False
            yield f"http://127.0.0.1:{server.server_port}", http, svc, library
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def start(base, http, files):
    """Start with browser metadata only."""
    return http.post(base + PREFIX + "start", json={"files": files}, headers=KEY, timeout=3)


def file(name="Sample Game.nes", size=len(NES_ROM)):
    """Describe a fixture by declared byte length."""
    return {"name": name, "size": size}


def chunk(base, http, identifier, offset, bytes_, index=0):
    """Send an ordinary fixed-length binary chunk."""
    return http.put(base + PREFIX + "chunk",
                    params={"id": identifier, "index": index, "offset": offset},
                    data=bytes_, headers=RAW, timeout=25)


def control(base, http, action, identifier):
    """Finish or discard one known fixture batch."""
    return http.post(base + PREFIX + action, json={"id": identifier}, headers=KEY, timeout=5)


def state(base, http, identifier):
    """Read the persisted server offset after a client loses its response."""
    return http.get(base + PREFIX + "status", params={"id": identifier}, headers=KEY, timeout=3)


def break_chunk(base, identifier, offset, declared, actual):
    """Simulate a browser disconnect after sending only part of a valid chunk."""
    port = int(base.rsplit(":", 1)[1])
    with socket.create_connection(("127.0.0.1", port), timeout=3) as conn:
        conn.sendall((f"PUT {PREFIX}chunk?id={identifier}&index=0&offset={offset} HTTP/1.1\r\n"
                      "Host: 127.0.0.1\r\n"
                      f"X-Api-Key: {KEY['X-Api-Key']}\r\n"
                      "Content-Type: application/octet-stream\r\n"
                      f"Content-Length: {declared}\r\nConnection: close\r\n\r\n").encode() + actual)
        conn.shutdown(socket.SHUT_WR)
        response = conn.recv(1024)
        assert b"408" in response


def test_authenticated_resume_preview_and_review_use_normal_import(upload_server):
    base, http, svc, library = upload_server
    # These gates respond without consuming a body. Use bodyless probes so
    # Windows can deliver the response instead of resetting with unread data.
    assert http.post(base + PREFIX + "start", timeout=3).status_code == 401
    assert http.put(base + PREFIX + "start", headers=RAW, timeout=3).status_code == 405
    receipt = start(base, http, [file()])
    assert receipt.status_code == 201
    data = receipt.json()
    identifier = data["id"]
    incoming = svc.manual_uploads.batches[identifier].folder / "incoming"
    assert "directory" not in data
    assert chunk(base, http, identifier, 0, NES_ROM[:40]).json() == {"offset": 40}
    assert svc.scan(str(incoming))["error"]
    assert not svc.adopt(str(incoming / file()["name"]), "nes")["ok"]
    assert not svc.scan(str(svc.store.path.parent))["candidates"]
    assert control(base, http, "finish", identifier).status_code == 409
    break_chunk(base, identifier, 40, 50, NES_ROM[40:61])
    assert state(base, http, identifier).json()["files"][0]["offset"] == 40
    assert (incoming / file()["name"]).read_bytes() == NES_ROM[:40]
    assert chunk(base, http, identifier, 0, b"no").status_code == 409
    assert chunk(base, http, identifier, 40, NES_ROM[40:]).status_code == 200
    done = control(base, http, "finish", identifier).json()
    assert done["directory"] == control(base, http, "finish", identifier).json()["directory"]
    assert not list(library.rglob("*.nes"))
    preview = http.get(base + "/api/v1/manualimport", params={"path": done["directory"]},
                       headers=KEY, timeout=3).json()
    assert len(preview["candidates"]) == 1
    assert preview["candidates"][0]["verdict"] == "verified"
    assert not list(library.rglob("*.nes"))
    adopted = http.post(base + "/api/v1/manualimport", headers=KEY, timeout=3,
                        json={"path": preview["candidates"][0]["path"], "platform": "nes"})
    assert adopted.json()["imported"][0]["verdict"] == "verified"
    assert control(base, http, "discard", identifier).status_code == 200
    assert not Path(done["directory"]).exists()
    assert (library / "nes" / file()["name"]).read_bytes() == NES_ROM


@pytest.mark.parametrize("name", ["../bad.nes", "a\\bad.nes", "C:bad.nes", ".cache",
                                  "NUL.nes", "game.nes. ", "bad\x00.nes"])
def test_nonportable_upload_names_are_refused(upload_server, name):
    base, http, _, _ = upload_server
    assert start(base, http, [file(name=name)]).status_code == 400


def test_limits_expiration_auth_and_existing_file_dont_overwrite(upload_server, monkeypatch):
    base, http, svc, _ = upload_server
    assert start(base, http, [file("Same.nes"), file("same.NES")]).status_code == 400
    assert start(base, http, [file(size=manual_upload.LIMIT_BYTES + 1)]).status_code == 413
    batch = start(base, http, [file()]).json()["id"]
    folder = svc.manual_uploads.batches[batch].folder
    manual = folder / "incoming" / file()["name"]
    manual.write_bytes(b"already here")
    assert chunk(base, http, batch, 0, b"new").status_code == 409
    assert manual.read_bytes() == b"already here"
    monkeypatch.setattr(svc.auth, "enabled", False)
    assert state(base, http, batch).status_code == 403
    svc.manual_uploads.batches[batch].touched = time.time() - manual_upload.TTL_SECONDS - 1
    orphan = folder.parent / ("0" * 32)
    orphan.mkdir()
    old = time.time() - manual_upload.TTL_SECONDS - 1
    os.utime(orphan, (old, old))
    svc.manual_uploads.prune()
    assert not folder.exists() and not orphan.exists()


def test_insufficient_disk_space_before_start_and_mid_batch(upload_server, monkeypatch):
    base, http, _, _ = upload_server
    batch = start(base, http, [file()]).json()["id"]
    monkeypatch.setattr(manual_upload.shutil, "disk_usage", lambda _path: type("Disk", (), {"free": 0})())
    assert start(base, http, [file()]).status_code == 507
    assert chunk(base, http, batch, 0, b"some").status_code == 507
    assert state(base, http, batch).json()["files"][0]["offset"] == 0


def test_staged_archive_adoption_keeps_scanner_and_dat_checks(upload_server, monkeypatch):
    """A staged archive uses the same enabled malware scanner and ROM verifier."""
    base, http, svc, library = upload_server
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Sample Game.nes", NES_ROM)
    data = buffer.getvalue()
    identifier = start(base, http, [file("Sample Game.zip", len(data))]).json()["id"]
    assert chunk(base, http, identifier, 0, data).status_code == 200
    directory = control(base, http, "finish", identifier).json()["directory"]
    preview = http.get(base + "/api/v1/manualimport", params={"path": directory},
                       headers=KEY, timeout=3).json()
    candidate = preview["candidates"][0]
    request = {"path": candidate["path"], "platform": "nes"}
    calls = []

    def reject(staged_path, name, _platform, _queue):
        with zipfile.ZipFile(staged_path) as staged:
            assert staged.read("Sample Game.nes") == NES_ROM
        calls.append(name)
        return {"ok": False, "reason": "synthetic scanner refusal"}

    svc.store.settings["clamav_enabled"] = True
    monkeypatch.setattr(svc, "_virus_check", reject)
    refused = http.post(base + "/api/v1/manualimport", headers=KEY, timeout=3, json=request)
    assert refused.json()["refused"][0]["reason"] == "synthetic scanner refusal"
    assert calls == ["Sample Game.zip"] and not list(library.rglob("*.nes"))
    svc.store.settings["clamav_enabled"] = False
    adopted = http.post(base + "/api/v1/manualimport", headers=KEY, timeout=3, json=request)
    assert adopted.json()["imported"][0]["verdict"] == "verified"
    assert (library / "nes" / "Sample Game.nes").read_bytes() == NES_ROM


def test_browser_resumes_after_committed_response_is_lost(upload_server, monkeypatch):
    """Chrome retries from the server's real acknowledged offset, then reviews."""
    pw_api = pytest.importorskip("playwright.sync_api")
    base, _, _, library = upload_server
    monkeypatch.setattr(manual_upload, "CHUNK_BYTES", 1024)
    with pw_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except pw_api.Error as exc:
            if "Executable doesn't exist" not in str(exc):
                raise
            pytest.skip("Chromium is unavailable for the browser upload test")
        try:
            ctx = browser.new_context()
            assert ctx.request.post(base + "/api/v1/login", data={"apikey": KEY["X-Api-Key"]}).ok
            offsets = []

            def route_chunk(route):
                """Lose the first committed response but retain its server write."""
                offset = int(route.request.url.split("offset=")[-1])
                offsets.append(offset)
                if len(offsets) == 1:
                    assert route.fetch().ok
                    route.abort("internetdisconnected")
                else:
                    route.continue_()

            ctx.route("**/*", lambda route: route.continue_()
                      if route.request.url.startswith(base + "/") else route.abort())
            ctx.route("**/api/v1/manualimport/upload/chunk?*", route_chunk)
            page = ctx.new_page()
            page.set_default_timeout(8000)
            page.goto(base + "/#manualimport")
            page.locator("#mi-upload-input").set_input_files(
                {"name": "Sample Game.nes", "mimeType": "application/octet-stream", "buffer": NES_ROM})
            page.get_by_role("button", name="Stage selected files").click()
            pw_api.expect(page.get_by_role("button", name="Resume upload")).to_be_enabled()
            assert offsets == [0]
            page.get_by_role("button", name="Resume upload").click()
            pw_api.expect(page.get_by_role("button", name="Preview uploaded files")).to_be_visible()
            assert offsets[:2] == [0, 1024]
            assert not list(library.rglob("*.nes"))
            page.get_by_role("button", name="Preview uploaded files").click()
            row = page.get_by_role("row", name="Sample Game.nes", exact=False)
            pw_api.expect(row.get_by_text("verified", exact=True)).to_be_visible()
            page.once("dialog", lambda d: d.dismiss())
            row.get_by_role("button", name="Import", exact=True).click()
            assert not list(library.rglob("*.nes"))
            page.once("dialog", lambda d: d.accept())
            row.get_by_role("button", name="Import", exact=True).click()
            pw_api.expect(row.get_by_text("imported", exact=True)).to_be_visible()
            assert (library / "nes" / file()["name"]).read_bytes() == NES_ROM
        finally:
            browser.close()


def _checked_resumable_chunk(base, http, identifier, offset, data, *, pause=time.sleep):
    """Retry transport interruption only after authenticated offset reconciliation."""
    end = offset + len(data)
    for attempt in range(3):
        try:
            response = chunk(base, http, identifier, offset, data)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            if attempt == 2:
                raise
            pause(0.25 * (attempt + 1))
            receipt = state(base, http, identifier)
            receipt.raise_for_status()
            saved = receipt.json()["files"][0]["offset"]
            if saved == end:
                return end
            assert saved == offset, "Unexpected durable offset after reconnect"
        else:
            assert response.status_code == 200, response.text
            assert response.json()["offset"] == end
            return end
    raise AssertionError("Upload retry loop exhausted")


@pytest.mark.parametrize("committed", [False, True])
def test_chunk_reconciles_transport_failure_without_duplicate_writes(upload_server, monkeypatch, committed):
    base, http, _, _ = upload_server
    payload = b"small synthetic reconnect test"
    identifier = start(base, http, [file("Test.iso", len(payload))]).json()["id"]
    original = chunk
    attempts = []

    def transport(*args):
        attempts.append(1)
        if len(attempts) == 1:
            if committed:
                assert original(*args).status_code == 200
            raise requests.exceptions.ConnectionError("synthetic lost connection")
        return original(*args)

    monkeypatch.setitem(globals(), "chunk", transport)
    assert _checked_resumable_chunk(base, http, identifier, 0, payload, pause=lambda _: None) == len(payload)
    assert len(attempts) == (1 if committed else 2)
    directory = control(base, http, "finish", identifier).json()["directory"]
    assert (Path(directory) / "Test.iso").read_bytes() == payload
    assert control(base, http, "discard", identifier).status_code == 200


@pytest.mark.skipif(os.environ.get("ROMARR_TEST_LARGE_UPLOAD") != "1",
                    reason="optional 4 GiB loopback payload")
def test_four_gib_upload_resumes_and_preserves_exact_bytes(upload_server):
    base, http, _, _ = upload_server
    total = 4 * 1024**3
    response = start(base, http, [file("Synthetic Disc.iso", total)])
    assert response.status_code == 201, response.text
    identifier = response.json()["id"]
    size = manual_upload.CHUNK_BYTES
    checksum = hashlib.sha256()
    for index in range(total // size):
        offset = index * size
        data = bytes([index % 251]) * size
        if index == 12:
            break_chunk(base, identifier, offset, size, data[:32768])
            assert state(base, http, identifier).json()["files"][0]["offset"] == offset
        assert _checked_resumable_chunk(base, http, identifier, offset, data) == offset + size
        checksum.update(data)
    directory = control(base, http, "finish", identifier).json()["directory"]
    staged = Path(directory) / "Synthetic Disc.iso"
    assert staged.stat().st_size == total
    with staged.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").digest() == checksum.digest()
    assert control(base, http, "discard", identifier).status_code == 200
    assert not staged.exists()
