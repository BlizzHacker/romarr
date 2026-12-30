"""Regression tests for #367 (Manual Import diagnostics) and #369 (Unblock recovery)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from romarr.app import QueueItem, ROMarr


def _svc(tmp_path: Path) -> ROMarr:
    return ROMarr({
        "ROMARR_DATA": str(tmp_path / "romarr.json"),
        "LIBRARY_PATH": str(tmp_path / "roms"),
    })


def test_manual_import_empty_path_returns_clear_error(tmp_path):
    service = _svc(tmp_path)
    out = service.scan("")
    assert out["candidates"] == []
    assert "directory" in out["error"].lower()


def test_manual_import_handles_unreadable_file_with_warning(tmp_path, monkeypatch):
    roms = tmp_path / "incoming" / "snes"
    roms.mkdir(parents=True)
    good = roms / "Super Mario World (USA).sfc"
    good.write_bytes(b"\x01" * 1024)
    bad = roms / "Unreadable.sfc"
    bad.write_bytes(b"\x02" * 1024)

    orig_stat = Path.stat

    def fake_stat(self, *args, **kwargs):
        if self.name == "Unreadable.sfc":
            raise PermissionError(13, "Permission denied", str(self))
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fake_stat)
    service = _svc(tmp_path)
    out = service.scan(str(tmp_path / "incoming"))
    assert out["error"] == ""
    assert [c["filename"] for c in out["candidates"]] == ["Super Mario World (USA).sfc"]
    assert out["skipped"] >= 1
    assert any("Unreadable.sfc" in w for w in out["warnings"])


def test_manual_import_catches_unexpected_scan_exception(tmp_path, monkeypatch):
    import romarr.app as app_mod

    monkeypatch.setattr(app_mod, "scan_directory", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom disk")))
    service = _svc(tmp_path)
    out = service.scan("/roms")
    assert out["candidates"] == []
    assert "RuntimeError" in out["error"] and "boom disk" in out["error"]


class _FakeClient:
    name = "Deluge"
    client_id = "deluge-1"

    def __init__(self, *, completed=None, active=None):
        self._completed = list(completed or [])
        self._active = list(active or [])

    def completed(self):
        return list(self._completed)

    def torrents(self):
        return list(self._active)

    def remove_download(self, dl_id):
        return False


def test_unblock_requeues_active_download_still_in_client(tmp_path):
    service = _svc(tmp_path)
    dl_hash = "a" * 40
    client = _FakeClient(active=[{"id": dl_hash, "name": "Octopath Traveler + Update [NSP]"}])
    service.clients = [client]

    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    service.store.enqueue(QueueItem(
        game="Octopath Traveler",
        platform="switch",
        release="Octopath Traveler + Update [NSP]",
        seeders=5,
        state="grabbed",
        at=old,
        release_id=f"btih:{dl_hash}",
        download_client="deluge-1",
        download_id=dl_hash,
        manual=True,
    ))
    assert service.retire_dead_downloads()["blocklisted"] == 1
    assert service.queue == []

    outcome = service.unblock_and_recover(f"btih:{dl_hash}")
    assert outcome["deleted"] is True
    assert outcome["requeued"] is True
    assert len(service.queue) == 1
    assert service.queue[0].game == "Octopath Traveler"
    assert service.queue[0].platform == "switch"
    assert service.queue[0].download_id == dl_hash
    assert service.queue[0].state == "grabbed"


def test_unblock_requeues_and_triggers_import_for_completed_download(tmp_path, monkeypatch):
    service = _svc(tmp_path)
    dl_hash = "b" * 40
    client = _FakeClient(completed=[{"id": dl_hash, "name": "Kingdom Come Deliverance [NSP]"}])
    service.clients = [client]
    service.block_id(
        f"btih:{dl_hash}",
        title="Kingdom Come Deliverance [NSP]",
        reason="stalled: no import after 186 minutes",
        game="Kingdom Come Deliverance",
        platform="switch",
        download_client="deluge-1",
        download_id=dl_hash,
        manual=True,
    )

    called = []
    monkeypatch.setattr(service, "import_finished", lambda: (called.append(True) or [{"game": "Kingdom Come Deliverance"}]))
    outcome = service.unblock_and_recover(f"btih:{dl_hash}")
    assert outcome["deleted"] is True
    assert outcome["requeued"] is True
    assert outcome["imported"] == 1
    assert called == [True]


def test_unblock_returns_to_wanted_when_download_not_in_client(tmp_path):
    service = _svc(tmp_path)
    service.clients = [_FakeClient()]
    dl_hash = "c" * 40
    service.block_id(
        f"btih:{dl_hash}",
        title="Metroid Prime (USA)",
        reason="stalled",
        game="Metroid Prime",
        platform="ngc",
    )
    outcome = service.unblock_and_recover(f"btih:{dl_hash}")
    assert outcome["deleted"] is True
    assert outcome["requeued"] is False
    assert outcome["wanted"] is True
    assert any(w.game == "Metroid Prime" and w.platform == "ngc" for w in service.store.wanted)


def test_unblocking_a_release_refused_for_its_hash_recovers_nothing(tmp_path):
    """A repair refused it for its RetroAchievements hash: neither re-imported nor wanted again."""
    service = _svc(tmp_path)
    dl_hash = "d" * 40
    active = {"hash": dl_hash, "name": "Final Fantasy VI Advance (USA)", "progress": 1.0}
    service.clients = [_FakeClient(completed=[active], active=[active])]
    service.block_id(
        f"btih:{dl_hash}",
        title="Final Fantasy VI Advance (USA)",
        reason="RetroAchievements hash 65c1ce92 is not one this request requires",
        game="Final Fantasy VI: Advance",
        platform="gba",
        refused_hash="65c1ce9257960895ab5f81d4e9699fe7",
    )
    outcome = service.unblock_and_recover(f"btih:{dl_hash}")
    assert outcome["deleted"] is True
    assert outcome["requeued"] is False and outcome["wanted"] is False, outcome
    assert "refused for its RetroAchievements hash" in outcome["message"]
    assert not service.queue and not service.store.wanted
