"""Tests for per-client Usenet 'Remove Completed' after successful import (#818)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from romarr.app import ROMarr
from romarr.downloaders import (
    CLIENT_TYPES,
    NZBGet,
    NzbgetConfig,
    SABnzbd,
    SabConfig,
    build_client,
)
from romarr.store import QueueItem


def test_usenet_client_schemas_expose_remove_completed_default_false():
    for kind in ("sabnzbd", "nzbget"):
        fields = {f["name"]: f for f in CLIENT_TYPES[kind]["fields"]}
        assert "remove_completed" in fields
        assert fields["remove_completed"]["type"] == "bool"
        assert fields["remove_completed"]["default"] is False
    # Torrent clients must remain unaffected.
    qbit_fields = {f["name"]: f for f in CLIENT_TYPES["qbittorrent"]["fields"]}
    assert "remove_completed" not in qbit_fields

    sab = build_client({"type": "sabnzbd", "host": "127.0.0.1", "port": 8080, "api_key": "k", "remove_completed": True})
    assert isinstance(sab, SABnzbd) and sab.remove_completed is True
    nzb = build_client({"type": "nzbget", "host": "127.0.0.1", "port": 6789, "remove_completed": True})
    assert isinstance(nzb, NZBGet) and nzb.remove_completed is True


def test_sabnzbd_and_nzbget_remove_download_api_calls():
    sab_calls = []

    class _FakeSab(SABnzbd):
        def _call(self, mode, _timeout=None, **params):
            sab_calls.append((mode, params))
            return {"status": True}

    sab = _FakeSab(SabConfig(base_url="http://sab.local:8080", api_key="secret", remove_completed=True))
    assert sab.remove_download("SABnzbd_nzo_abc123", delete_files=True) is True
    assert sab_calls == [("history", {"name": "delete", "value": "SABnzbd_nzo_abc123", "del_files": 1})]
    assert sab.remove_download("", delete_files=True) is False

    nzb_calls = []

    class _FakeNzb(NZBGet):
        def _rpc(self, method, params=None, _timeout=None):
            nzb_calls.append((method, params))
            return True

    nzb = _FakeNzb(NzbgetConfig(base_url="http://nzb.local:6789", remove_completed=True))
    assert nzb.remove_download("42", delete_files=True) is True
    assert nzb_calls == [("editqueue", ["HistoryFinalDelete", "", [42]])]
    assert nzb.remove_download("not-an-int", delete_files=True) is False


def test_import_removes_completed_sabnzbd_job_only_when_enabled_and_successful(tmp_path, monkeypatch):
    lib_dir = tmp_path / "roms"
    lib_dir.mkdir(parents=True)
    dl_dir = tmp_path / "downloads" / "Super Mario World (USA)"
    dl_dir.mkdir(parents=True)
    rom_file = dl_dir / "Super Mario World (USA).sfc"
    rom_file.write_bytes(b"\x00" * 512)

    removed_calls = []

    class _SpySab(SABnzbd):
        def completed(self, timeout=None):
            return [{
                "id": "SABnzbd_nzo_999",
                "name": "Super Mario World (USA)",
                "content_path": str(dl_dir),
                "save_path": str(dl_dir),
                "state": "Completed",
            }]

        def remove_download(self, download_id, *, delete_files=False):
            removed_calls.append((download_id, delete_files))
            return True

    sab = _SpySab(SabConfig(base_url="http://sab.local:8080", api_key="secret", remove_completed=True))
    sab.romarr_id = "sab-1"

    app = ROMarr({
        "ROMARR_DATA": str(tmp_path / "state.json"),
        "LIBRARY_PATH": str(lib_dir),
        "LIBRARY_KIND": "folder",
    })
    app.clients = [sab]
    qitem = QueueItem(
        id="q-1",
        game="Super Mario World",
        platform="snes",
        release="Super Mario World (USA)",
        release_id="rel-1",
        indexer="nzbgeek",
        seeders=0,
        state="grabbed",
        download_client="sab-1",
        download_id="SABnzbd_nzo_999",
    )
    app.queue.append(qitem)
    app.store.want("Super Mario World", "snes")

    app.import_finished()
    assert qitem.state == "imported"
    assert removed_calls == [("SABnzbd_nzo_999", True)]

    # When remove_completed=False, SABnzbd history and files must NOT be removed.
    removed_calls.clear()
    dl_dir2 = tmp_path / "downloads" / "Chrono Trigger (USA)"
    dl_dir2.mkdir(parents=True)
    (dl_dir2 / "Chrono Trigger (USA).sfc").write_bytes(b"\x01" * 512)

    class _SpySabKeep(SABnzbd):
        def completed(self, timeout=None):
            return [{
                "id": "SABnzbd_nzo_1000",
                "name": "Chrono Trigger (USA)",
                "content_path": str(dl_dir2),
                "save_path": str(dl_dir2),
                "state": "Completed",
            }]

        def remove_download(self, download_id, *, delete_files=False):
            removed_calls.append((download_id, delete_files))
            return True

    sab_keep = _SpySabKeep(SabConfig(base_url="http://sab.local:8080", api_key="secret", remove_completed=False))
    sab_keep.romarr_id = "sab-2"
    app.clients = [sab_keep]
    qitem2 = QueueItem(
        id="q-2",
        game="Chrono Trigger",
        platform="snes",
        release="Chrono Trigger (USA)",
        release_id="rel-2",
        indexer="nzbgeek",
        seeders=0,
        state="grabbed",
        download_client="sab-2",
        download_id="SABnzbd_nzo_1000",
    )
    app.queue.append(qitem2)
    app.import_finished()
    assert qitem2.state == "imported"
    assert removed_calls == []


def test_import_removes_completed_nzbget_folder_and_history_without_touching_library(tmp_path):
    lib_dir = tmp_path / "roms"
    lib_dir.mkdir(parents=True)
    dl_dir = tmp_path / "nzbget_done" / "Metroid Zero Mission (USA)"
    dl_dir.mkdir(parents=True)
    (dl_dir / "Metroid Zero Mission (USA).gba").write_bytes(b"\x02" * 512)

    removed_calls = []

    class _SpyNzb(NZBGet):
        def completed(self, timeout=None):
            return [{
                "id": "77",
                "name": "Metroid Zero Mission (USA)",
                "content_path": str(dl_dir),
                "save_path": str(dl_dir),
                "state": "SUCCESS/ALL",
            }]

        def remove_download(self, download_id, *, delete_files=False):
            removed_calls.append((download_id, delete_files))
            return True

    nzb = _SpyNzb(NzbgetConfig(base_url="http://nzb.local:6789", remove_completed=True))
    nzb.romarr_id = "nzb-1"

    app = ROMarr({
        "ROMARR_DATA": str(tmp_path / "state.json"),
        "LIBRARY_PATH": str(lib_dir),
        "LIBRARY_KIND": "folder",
    })
    app.clients = [nzb]
    qitem = QueueItem(
        id="q-3",
        game="Metroid Zero Mission",
        platform="gba",
        release="Metroid Zero Mission (USA)",
        release_id="rel-3",
        indexer="nzbgeek",
        seeders=0,
        state="grabbed",
        download_client="nzb-1",
        download_id="77",
    )
    app.queue.append(qitem)
    app.import_finished()
    assert qitem.state == "imported"
    assert removed_calls == [("77", True)]
    assert not dl_dir.exists()
    assert any(Path(p).exists() for p in qitem.imported_paths)
