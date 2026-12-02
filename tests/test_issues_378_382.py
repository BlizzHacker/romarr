"""Regression tests for issues #378, #379, #380, #381, and #382."""
from __future__ import annotations

import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from romarr.app import ROMarr as Service
from romarr.downloaders import (
    DebridClient,
    RealDebrid,
    RealDebridConfig,
    hand_off_with_id,
    match_queue_item,
)
from romarr.library import (
    UnsupportedNestedArchive,
    _MixedNestedArchiveSource,
    _ZipSource,
)
from romarr.store import QueueItem


# --- #378: Prowlarr indexers cleared after deleting/disabling Prowlarr ------

def test_issue_378_deleting_prowlarr_clears_active_client_and_url(tmp_path):
    svc = Service(env={"ROMARR_DATA": str(tmp_path / "romarr.json")})
    item = svc.store.put_item("indexers", {
        "type": "prowlarr",
        "name": "Prowlarr",
        "enable": True,
        "url": "http://127.0.0.1:9696",
        "api_key": "test-key",
    })
    svc.reload_clients()
    assert svc.prowlarr._config.base_url == "http://127.0.0.1:9696"
    assert svc.store.settings.get("_prowlarr_url") == "http://127.0.0.1:9696"

    # Delete Prowlarr and reload -> active Prowlarr client must be cleared.
    svc.store.delete_item("indexers", item["id"])
    svc.reload_clients()
    assert svc.prowlarr._config.base_url == ""
    assert svc.prowlarr._config.api_key == ""
    assert svc.store.settings.get("_prowlarr_url") == ""


def test_issue_378_disabling_prowlarr_clears_active_client(tmp_path):
    svc = Service(env={"ROMARR_DATA": str(tmp_path / "romarr.json")})
    item = svc.store.put_item("indexers", {
        "type": "prowlarr",
        "name": "Prowlarr",
        "enable": True,
        "url": "http://127.0.0.1:9696",
        "api_key": "test-key",
    })
    svc.reload_clients()
    assert svc.prowlarr._config.base_url == "http://127.0.0.1:9696"

    svc.store.put_item("indexers", {**item, "enable": False})
    svc.reload_clients()
    assert svc.prowlarr._config.base_url == ""


# --- #380: Debrid automatic importer reconciles valid cached completions ----

def test_issue_380_debrid_completed_fetch_true_reconciles_cached_rows():
    cached = {
        "/synthetic/download": {
            "name": "Synthetic test download",
            "content_path": "/synthetic/download",
            "state": "downloaded",
        }
    }
    client = SimpleNamespace(
        configured=True,
        _config=SimpleNamespace(save_path="/synthetic"),
        _cached_completed_rows=lambda: cached,
        _finished=lambda: [],
        _get_probe_deadline=lambda: None,
        _set_probe_deadline=lambda value: None,
        _probe_timed_out=lambda: False,
    )
    preview = DebridClient.completed(client, fetch=False, timeout=0)
    automatic = DebridClient.completed(client, fetch=True)
    assert len(preview) == 1
    assert len(automatic) == 1
    assert automatic[0]["content_path"] == "/synthetic/download"


def test_issue_380_fetch_links_reuses_existing_local_file_when_link_expired(tmp_path):
    rd = RealDebrid(RealDebridConfig(api_token="tok", save_path=str(tmp_path)))
    target = tmp_path / "MyGame"
    target.mkdir()
    (target / "game.rar").write_bytes(b"ARCHIVE-DATA")
    rd._update_fetched_cache(
        target,
        resolved={rd._link_key("https://real-debrid.com/d/EXPIRED"): "game.rar"},
    )
    # Simulate expired remote link: _resolve returns ("", "").
    rd._resolve = lambda link: ("", "")  # type: ignore[method-assign]
    assert rd._fetch_links(["https://real-debrid.com/d/EXPIRED"], target, fetch=True) is True


# --- #379: Real-Debrid preserves torrent ID for non-BTIH queue matching -----

def test_issue_379_realdebrid_preserves_torrent_id_and_matches_non_btih_queue(tmp_path):
    rd = RealDebrid(RealDebridConfig(api_token="tok", save_path=str(tmp_path)))
    rd.romarr_id = "rd-1"
    rd._post = MagicMock(side_effect=[{"id": "RD_TORRENT_99"}, {}])
    rd._get = MagicMock(return_value={
        "status": "downloaded",
        "filename": "DifferentArchiveName.rar",
        "links": ["https://real-debrid.com/d/LINK1"],
        "hash": "a" * 40,
    })

    ok, download_id = hand_off_with_id(
        rd, "magnet:?xt=urn:btih:" + ("b" * 40), name="Indexer Release Title"
    )
    assert ok is True
    assert download_id == "RD_TORRENT_99"

    jobs = rd._finished()
    assert len(jobs) == 1
    assert jobs[0].job_id == "RD_TORRENT_99"

    # Queue item has non-BTIH release_id and a different title, but has download_id.
    q = QueueItem(
        game="Zelda",
        platform="switch",
        release="Indexer Release Title",
        seeders=10,
        indexer="prowlarr",
        state="grabbed",
        release_id="indexer:custom-non-btih-12345",
        download_client="rd-1",
        download_id=download_id,
    )
    completed_row = {
        "name": "DifferentArchiveName.rar",
        "content_path": str(tmp_path / "DifferentArchiveName.rar"),
        "hash": "a" * 40,
        "id": "RD_TORRENT_99",
    }
    matched = match_queue_item([q], completed_row, client_id="rd-1", client_protocol="torrent")
    assert matched is q


# --- #381: Unknown download liveness never retires or blocklists ------------

def test_issue_381_unknown_liveness_does_not_retire_or_blocklist(tmp_path):
    svc = Service(env={"ROMARR_DATA": str(tmp_path / "romarr.json")})
    svc.store.settings["blocklist_failed_downloads"] = True
    svc.store.settings["stalled_timeout_minutes"] = 60

    old_time = (datetime.now(timezone.utc) - timedelta(minutes=200)).isoformat(timespec="seconds")
    row = QueueItem(
        game="Metroid",
        platform="switch",
        release="Metroid.nsp",
        seeders=5,
        indexer="prowlarr",
        state="grabbed",
        release_id="btih:" + ("c" * 40),
        download_client="rd-1",
        download_id="RD_123",
        at=old_time,
    )
    svc.queue.append(row)

    # Simulate transient API error -> _download_liveness returns None.
    svc._download_liveness = lambda r: None  # type: ignore[method-assign]
    result = svc.retire_dead_downloads()
    assert result["blocklisted"] == 0
    assert row.state == "grabbed"
    assert row.blocklisted is False

    # Confirmed inactivity (False) DOES retire and blocklist.
    svc._download_liveness = lambda r: False  # type: ignore[method-assign]
    result2 = svc.retire_dead_downloads()
    assert result2["blocklisted"] == 1
    assert row.blocklisted is True


# --- #382: Mixed nested archives & UnsupportedNestedArchive -----------------

def test_issue_382_mixed_nested_archive_reads_inner_and_standalone_files(tmp_path):
    inner_zip = tmp_path / "base-game.zip"
    with zipfile.ZipFile(inner_zip, "w") as zf:
        zf.writestr("SuperGame.nsp", b"NSP-BASE-BYTES")

    outer_zip = tmp_path / "release.zip"
    with zipfile.ZipFile(outer_zip, "w") as zf:
        zf.write(inner_zip, arcname="base-game.zip")
        zf.writestr("update.nsp", b"NSP-UPDATE-BYTES")
        zf.writestr("metadata.json", b'{"id": 1}')

    src = _MixedNestedArchiveSource(_ZipSource(outer_zip))
    try:
        names = src.names()
        assert "update.nsp" in names
        assert "base-game/SuperGame.nsp" in names

        out_base = tmp_path / "out_base.nsp"
        out_upd = tmp_path / "out_upd.nsp"
        src.copy("base-game/SuperGame.nsp", out_base)
        src.copy("update.nsp", out_upd)
        assert out_base.read_bytes() == b"NSP-BASE-BYTES"
        assert out_upd.read_bytes() == b"NSP-UPDATE-BYTES"
        tmpdir = src._tmpdir
    finally:
        src.close()

    # Original archive preserved and temp staging dir cleaned up.
    assert outer_zip.is_file()
    assert tmpdir is None or not tmpdir.exists()


def test_issue_382_depth_gt_2_raises_unsupported_nested_archive(tmp_path):
    level3 = tmp_path / "deep.zip"
    with zipfile.ZipFile(level3, "w") as zf:
        zf.writestr("game.nsp", b"DATA")

    level2 = tmp_path / "mid.zip"
    with zipfile.ZipFile(level2, "w") as zf:
        zf.write(level3, arcname="deep.zip")

    level1 = tmp_path / "outer.zip"
    with zipfile.ZipFile(level1, "w") as zf:
        zf.write(level2, arcname="mid.zip")

    src = _MixedNestedArchiveSource(_ZipSource(level1))
    with pytest.raises(UnsupportedNestedArchive, match="depth > 2"):
        src.names()
