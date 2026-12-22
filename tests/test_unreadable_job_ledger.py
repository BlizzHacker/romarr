"""A job list that cannot be read is not an empty one.

ROMarr's own download lanes keep their jobs in a small JSON file beside the
downloads. A failed read used to look like a list with no jobs, so the next
grab saved a list with only itself in it, and the stall check took downloads
that were waiting for dead ones and blocklisted their releases.
"""

from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest

from romarr import hub, mdm
from romarr.app import QueueItem, ROMarr
from romarr.downloaders import HubConfig, HubDownloader, SiteConfig, SiteDownloader
from romarr.nntp import BuiltinNzbClient, BuiltinNzbConfig
from romarr.selection import Release

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40
NZB = ('<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"><file subject="&quot;a.sfc&quot;"><segments>'
       '<segment bytes="5" number="1">a@example</segment></segments></file></nzb>')
HUB_ROW = {"id": "1", "source_id": "1", "title": "Mega Man X", "plugin": "p", "plugin_slug": "p"}


def idle(args, *, job_id="", cancel_event=None):
    """The MDM command line, which has nothing to say."""
    return {}


#: Each lane: how to make it, a link it takes, and whether its list is a dict.
LANES = {
    "direct": (lambda d: SiteDownloader(SiteConfig(save_path=d)), "https://files.example/new.zip", False),
    "hub": (lambda d: HubDownloader(HubConfig(save_path=d)), hub.encode_result(HUB_ROW), False),
    "mdm-direct": (lambda d: mdm.MdmDirectClient(mdm.MdmDirectConfig(mode="cli", save_path=d),
                                                 cli_runner=idle), "https://files.example/new.zip", True),
    "mdm-torrent": (lambda d: mdm.MdmTorrentClient(mdm.MdmTorrentConfig(mode="cli", save_path=d),
                                                   cli_runner=idle), MAGNET, True),
    "nzb": (lambda d: BuiltinNzbClient(BuiltinNzbConfig(host="127.0.0.1", port=9, save_path=d)), NZB, True),
}


class Lane:
    """One client with 50 jobs that wait in its list."""

    def __init__(self, name, folder, monkeypatch):
        make, self.link, by_id = LANES[name]
        # Jobs are only recorded here, never run.
        monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor.submit", lambda *_a, **_k: None)
        self.client = make(str(folder))
        ledger = getattr(self.client, "_ledger", None)
        self.path = ledger.path if ledger else self.client._ledger_path()
        jobs = [{"id": f"j{n}", "url": f"https://files.example/{n}", "name": f"Game {n}",
                 "state": "pending", "status": "queued"} for n in range(50)]
        self.path.write_text(json.dumps({job["id"]: job for job in jobs} if by_id else jobs),
                             encoding="utf-8")

    def jobs(self) -> int:
        return len(json.loads(self.path.read_text(encoding="utf-8")))


@pytest.fixture(params=LANES)
def lane(request, tmp_path, monkeypatch):
    return Lane(request.param, tmp_path, monkeypatch)


def test_one_failed_read_does_not_cost_the_other_jobs(lane, monkeypatch):
    """The file is fine; the share it is on was not, for a moment."""
    read, failed = Path.read_text, []

    def flaky(self, *args, **kwargs):
        if self == lane.path and not failed:
            failed.append(1)
            raise OSError(errno.EIO, "Input/output error")
        return read(self, *args, **kwargs)

    folders = sorted(lane.path.parent.iterdir())
    monkeypatch.setattr(Path, "read_text", flaky)
    assert lane.client.add(lane.link, name="Mega Man X") is False
    assert failed and "could not be read (OSError)" in lane.client.unrecorded
    assert lane.jobs() == 50
    assert sorted(lane.path.parent.iterdir()) == folders, "nothing of the refused job is left"
    assert lane.client.add(lane.link, name="Mega Man X") is True, "the next grab works"
    assert lane.jobs() == 51 and lane.client.unrecorded == ""


@pytest.mark.parametrize("damage", [b'[{"id": "j1", "na', b"", b"null", b"\xff\xfe\x00", b'"text"'])
def test_a_damaged_list_is_left_for_somebody_to_repair(lane, damage, caplog):
    lane.path.write_bytes(damage)
    assert lane.client.add(lane.link, name="Mega Man X") is False
    assert lane.path.read_bytes() == damage
    assert "is damaged; restore it" in lane.client.unrecorded
    assert lane.client.unrecorded in caplog.text and lane.link not in caplog.text


def test_no_file_yet_is_an_empty_list(lane):
    lane.path.unlink()
    assert lane.client.active_downloads() == []
    assert lane.client.add(lane.link, name="Mega Man X") is True
    assert lane.jobs() == 1


def service_with(lane, tmp_path) -> tuple[ROMarr, QueueItem]:
    """A ROMarr whose grab from long ago still waits in the lane."""
    service = ROMarr(env={"ROMARR_DATA": str(tmp_path / "data" / "s.json")})
    service.scheduler.stop()
    lane.client.romarr_id = "c1"
    service.clients = [lane.client]
    service.store.settings["stalled_timeout_minutes"] = 180
    row = QueueItem("Super Metroid", "snes", "Game 7", 1, "grabbed", release_id="r7", download_id="j7",
                    download_client="c1", at="2026-01-01T00:00:00+00:00")
    service.store.enqueue(row)
    return service, row


def test_a_waiting_download_is_not_called_stalled_while_the_list_cannot_be_read(lane, tmp_path):
    service, row = service_with(lane, tmp_path)
    assert service._download_liveness(row) is True
    lane.path.write_bytes(b"{")
    assert service._download_liveness(row) is None, "it cannot be known"
    service.retire_dead_downloads()
    assert row.state == "grabbed"
    assert service.store.list_items("blocklist") == []


def test_a_grab_that_cannot_be_recorded_is_not_the_releases_fault(tmp_path, monkeypatch):
    lane = Lane("direct", tmp_path, monkeypatch)
    service, _ = service_with(lane, tmp_path)
    monkeypatch.setattr(service, "downloads_allowed", lambda: True)
    lane.path.write_bytes(b"{")
    pick = Release(title="Mega Man X (USA)", size=3_000_000, seeders=1, categories=(1030,),
                   download_url=lane.link, protocol="direct", indexer="Busy Indexer")
    result = service.grab(pick, "Mega Man X", "snes", manual=True)
    assert not result["ok"] and "is damaged" in result["error"]
    failed = service.queue[-1]
    assert failed.state == "failed" and failed.release_fault is False
    service.retire_dead_downloads()
    assert service.store.list_items("blocklist") == []


def test_a_list_that_cannot_be_written_is_not_the_releases_fault_either(tmp_path, monkeypatch):
    lane = Lane("direct", tmp_path, monkeypatch)
    monkeypatch.setattr(lane.client, "_write", lambda rows: False)
    assert lane.client.add(lane.link) is False
    assert "could not be written" in lane.client.unrecorded
    assert lane.client.add("ftp://files.example/x") is False
    assert lane.client.unrecorded == "", "a link it does not take is another matter"


def test_a_running_download_goes_on_when_its_progress_cannot_be_noted(tmp_path):
    ledger = mdm._MdmLedger(tmp_path / "jobs.json")
    ledger.path.write_bytes(b"{")
    assert ledger.update("j1", {"downloaded": 5}) is None
    assert ledger.get("j1") is None and ledger.remove("j1") is None
    assert ledger.path.read_bytes() == b"{"
    with pytest.raises(mdm.LedgerUnreadable):
        ledger.rows()
