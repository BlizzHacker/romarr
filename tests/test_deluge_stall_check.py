"""The stall check must not call a live Deluge download dead.

Deluge had no list of unfinished torrents, so each one that took longer than
the stall timeout was blocklisted, even at full speed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from romarr.app import ROMarr
from romarr.downloaders import Deluge, DelugeConfig
from romarr.store import QueueItem

HASH = "ab" * 20


class _Deluge(Deluge):
    """A Deluge whose WebUI answers from memory."""

    def __init__(self, torrents, *, ready: bool = True):
        super().__init__(DelugeConfig(base_url="http://deluge", password="x"))
        self.romarr_id = "deluge-1"
        self._torrents = torrents
        self._is_ready = ready

    def _ready(self, **_limits) -> bool:
        return self._is_ready

    def _call(self, method, params, **_limits) -> dict:
        return {"result": self._torrents if method == "core.get_torrents_status" else True}


def _torrent(state="Downloading", *, progress=0.0, rate=0, seeds=0) -> dict:
    """One Deluge torrent status row."""
    return {"name": "Hitman.Absolution.XBOX360-SWAG", "state": state, "progress": progress,
            "download_payload_rate": rate, "num_seeds": seeds, "is_finished": False,
            "save_path": "/downloads", "label": "", "files": []}


def _sweep(tmp_path, client) -> QueueItem:
    """Run the stall sweep over one four-hour-old download and return its row."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    service.store.settings["stalled_timeout_minutes"] = 180
    stamp = (datetime.now(timezone.utc) - timedelta(minutes=240)).isoformat(timespec="seconds")
    row = QueueItem(game="Hitman: Absolution", platform="xbox360",
                    release="Hitman Absolution XBOX360 SWAG", indexer="1337x", size=1, seeders=1,
                    state="grabbed", at=stamp, release_id=f"btih:{HASH}", download_id=HASH,
                    download_client=client.romarr_id, manual=True)
    service.queue = [row]
    service.clients = [client]
    service.retire_dead_downloads()
    return row


@pytest.mark.parametrize("torrent", [
    _torrent(progress=87.9, rate=358288, seeds=1),
    _torrent(progress=40.0, seeds=2),
    _torrent("Queued"),
    _torrent("Paused", progress=12.0),
    _torrent("Checking", progress=50.0),
], ids=["downloading", "seeds connected", "queued", "paused", "checking"])
def test_a_live_deluge_torrent_is_not_stalled(tmp_path, torrent):
    """Slow, waiting and paused torrents are not dead ones."""
    row = _sweep(tmp_path, _Deluge({HASH: torrent}))
    assert row.state == "grabbed"
    assert not row.blocklisted


@pytest.mark.parametrize("torrents", [
    {HASH: _torrent()}, {HASH: _torrent("Error")}, {},
], ids=["no seeds", "error", "removed from Deluge"])
def test_a_dead_deluge_torrent_is_still_retired(tmp_path, torrents):
    """The stall timeout keeps working for torrents nobody seeds."""
    row = _sweep(tmp_path, _Deluge(torrents))
    assert row.state == "failed"
    assert row.blocklisted


@pytest.mark.parametrize("client", [_Deluge({}, ready=False), _Deluge(None)],
                         ids=["not signed in", "no answer"])
def test_an_unreadable_deluge_says_nothing(tmp_path, client):
    """A failed read is not proof that the torrent is gone."""
    assert _sweep(tmp_path, client).state == "grabbed"


def test_unblocking_finds_the_torrent_still_downloading(tmp_path):
    """Unblock goes back to the running torrent, not to another search."""
    client = _Deluge({HASH: _torrent(progress=40.0, rate=1000, seeds=1)})
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    service.clients = [client]
    service.block_id(f"btih:{HASH}", title="Hitman Absolution XBOX360 SWAG",
                     reason="stalled: no import after 184 minutes", game="Hitman: Absolution",
                     platform="xbox360", download_client=client.romarr_id, download_id=HASH)

    outcome = service.unblock_and_recover(f"btih:{HASH}")

    assert outcome["requeued"] and not outcome["wanted"]
    [row] = service.queue
    assert (row.state, row.download_id, row.download_client) == ("grabbed", HASH, "deluge-1")
