"""Scanning what an archive unpacks to, before it is published.

Competitor gap map N3 (Questarr #1510). The download scan judges the archive;
this second pass judges the extracted bytes in their private staging folder.
A fake scanner stands in for ClamAV so the test controls each verdict.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from romarr import app as app_module
from romarr.app import ROMarr
from romarr.clamav import Finding, ScanUnavailable
from romarr.store import QueueItem


class FakeClient:
    """A download client that reports one finished download."""
    name = "fake"
    protocol = "torrent"
    configured = True

    def __init__(self, rows):
        self._rows = rows

    def completed(self):
        return list(self._rows)


def _service(tmp_path, **settings):
    root = tmp_path / "roms"
    root.mkdir()
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(root)})
    service.store.settings.update(settings)
    return service, root


def _sweep(service, tmp_path, *, zipped=True):
    """Hand the service one finished Super Metroid download and import it."""
    download = tmp_path / "dl" / "Super Metroid (USA)"
    download.mkdir(parents=True)
    payload = b"\0" * 4096
    if zipped:
        with zipfile.ZipFile(download / "Super Metroid (USA).zip", "w") as archive:
            archive.writestr("Super Metroid (USA).sfc", payload)
    else:
        (download / "Super Metroid (USA).sfc").write_bytes(payload)
    row = QueueItem("Super Metroid", "snes", "Super Metroid (USA)", 5, "grabbed",
                    release_id="btih:" + "d" * 40)
    service.queue.append(row)
    service.clients = [FakeClient([{"name": "Super Metroid (USA)",
                                    "content_path": str(download)}])]
    results = service.import_finished(retry_failed=False)
    return row, results


def _staged(path: Path) -> bool:
    return any(part.startswith(".romarr-import-") for part in path.parts)


@pytest.fixture
def calls(monkeypatch):
    """Record every scan target; the test sets `verdict` for staged files."""
    seen = {"targets": [], "verdict": "clean"}

    def fake_scan(settings, env, target, session=None):
        target = Path(target)
        seen["targets"].append(target)
        if _staged(target):
            if seen["verdict"] == "infected":
                return [Finding(str(target), "Win.Trojan.Fixture")], []
            if seen["verdict"] == "unavailable":
                raise ScanUnavailable("scanner went away")
        return [], []

    monkeypatch.setattr(app_module.scanners, "scan", fake_scan)
    return seen


def test_infected_extracted_file_is_refused_and_blamed_on_the_release(tmp_path, calls):
    calls["verdict"] = "infected"
    service, root = _service(tmp_path, clamav_enabled=True, clamav_address="tcp://x:3310")
    row, results = _sweep(service, tmp_path)
    assert not (root / "snes" / "Super Metroid (USA).sfc").exists()
    assert (row.state, row.release_fault) == ("import-failed", True)
    assert any(_staged(t) for t in calls["targets"])
    assert "Malware scan after extraction" in str(results), results


def test_clean_extracted_file_is_imported(tmp_path, calls):
    service, root = _service(tmp_path, clamav_enabled=True, clamav_address="tcp://x:3310")
    row, results = _sweep(service, tmp_path)
    assert row.state == "imported"
    assert (root / "snes" / "Super Metroid (USA).sfc").exists()
    assert [t for t in calls["targets"] if _staged(t)], "extracted file was not scanned"


def test_no_verdict_on_extracted_files_refuses_them(tmp_path, calls):
    calls["verdict"] = "unavailable"
    service, root = _service(tmp_path, clamav_enabled=True, clamav_address="tcp://x:3310")
    row, results = _sweep(service, tmp_path)
    assert not (root / "snes" / "Super Metroid (USA).sfc").exists()
    assert row.state == "import-failed"
    assert row.release_fault is not True   # the scanner, not the release, failed


def test_the_setting_turns_the_second_pass_off(tmp_path, calls):
    calls["verdict"] = "infected"
    service, root = _service(tmp_path, clamav_enabled=True, clamav_address="tcp://x:3310",
                             scan_extracted_files=False)
    row, _ = _sweep(service, tmp_path)
    assert row.state == "imported"
    assert not [t for t in calls["targets"] if _staged(t)]


def test_loose_files_are_not_scanned_twice(tmp_path, calls):
    service, root = _service(tmp_path, clamav_enabled=True, clamav_address="tcp://x:3310")
    row, _ = _sweep(service, tmp_path, zipped=False)
    assert row.state == "imported"
    assert not [t for t in calls["targets"] if _staged(t)]


def test_no_scanner_enabled_means_no_hook(tmp_path):
    service, _root = _service(tmp_path)
    assert service._extracted_scanner("x", None, None) is None


def test_extracted_scan_is_on_by_default():
    from romarr.store import DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS["scan_extracted_files"] is True
