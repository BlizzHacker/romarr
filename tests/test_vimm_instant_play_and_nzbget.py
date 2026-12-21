"""Tests for Vimm.net / StreamProvider instant-play URLs and NZBGet job_id tracking."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from romarr import hub, ui
from romarr.app import ROMarr
from romarr.downloaders import NZBGet, NzbgetConfig, hand_off_with_id


def test_hub_release_propagates_safe_https_play_url(tmp_path: Path, monkeypatch):
    lib = tmp_path / "library"
    dats = tmp_path / "dats"
    lib.mkdir()
    dats.mkdir()
    svc = ROMarr({
        "ROMARR_DATA": str(tmp_path / "romarr.json"),
        "LIBRARY_PATH": str(lib),
        "DAT_PATH": str(dats),
        "ROMARR_AUTH": "disabled",
    }, defer_dats=True)

    rows = [
        {
            "plugin": "vimm-net",
            "source_id": "3",
            "title": "10-Yard Fight",
            "platform": "nes",
            "size_bytes": 16384,
            "url": "https://vimm.net/vault/3",
            "extra": {
                "playable": "true",
                "downloadable": "true",
                "play_url": "https://vimm.net/vault/?p=play&mediaId=3",
            },
        },
        {
            "plugin": "vimm-net",
            "source_id": "99",
            "title": "Unsafe Play Scheme",
            "platform": "nes",
            "size_bytes": 16384,
            "url": "https://vimm.net/vault/99",
            "extra": {
                "playable": "true",
                "downloadable": "true",
                "play_url": "javascript:alert(1)",
            },
        },
    ]
    monkeypatch.setattr(svc, "_hub_enabled", lambda: True)
    monkeypatch.setattr(hub, "searchable_plugins", lambda: ["vimm-net"])
    monkeypatch.setattr(hub, "search", lambda *a, **k: (rows, ""))
    monkeypatch.setattr(hub, "resolve_torrents", lambda r: r)

    releases = svc._hub_releases("10-Yard Fight", None)
    assert len(releases) == 2
    assert releases[0].play_url == "https://vimm.net/vault/?p=play&mediaId=3"
    assert releases[1].play_url == ""
    assert "▶ Play Now" in ui.JS


def test_nzbget_records_last_job_id_for_queue_tracking():
    sess = MagicMock()
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"result": 42}
    sess.post.return_value = resp

    client = NZBGet(NzbgetConfig(base_url="http://127.0.0.1:6789"), session=sess)
    ok, job_id = hand_off_with_id(client, "https://indexer.example/get?id=1", name="Test Game")
    assert ok is True
    assert job_id == "42"
    assert client.last_job_id == "42"

    resp.json.return_value = {"result": [{"NZBID": 42, "NZBName": "Renamed", "Status": "SUCCESS/ALL", "DestDir": "/dl/42"}]}
    done = client.completed()
    assert len(done) == 1 and done[0]["id"] == "42"
