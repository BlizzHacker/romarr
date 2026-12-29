"""A download that arrives as a damaged archive: fetched again on a direct lane, blamed on a checked one."""

import io
import json
import zipfile

import pytest

from romarr.app import QueueItem, ROMarr, _damaged_archive
from romarr.downloaders import HubConfig, HubDownloader

ROM = bytes(range(256)) * 64


def _truncated_zip(path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("Star Ocean (Japan).sfc", ROM + bytes(reversed(ROM)))
    data = buffer.getvalue()
    path.write_bytes(data[: len(data) * 4 // 5])  # cut off before the central directory
    return path


def test_a_cut_off_zip_reads_as_damaged_and_a_format_problem_does_not():
    assert _damaged_archive(zipfile.BadZipFile("File is not a zip file"))
    assert _damaged_archive(ValueError("ZIP end-of-central-directory record missing"))
    assert not _damaged_archive(ValueError("nested archives are not supported"))


# -- the ledger lanes ------------------------------------------------------------

def _hub(tmp_path):
    hub = HubDownloader(HubConfig(save_path=str(tmp_path / "hub")))
    (tmp_path / "hub").mkdir()
    return hub


def test_fetch_again_requeues_the_job_and_removes_the_damaged_copy(tmp_path):
    hub = _hub(tmp_path)
    damaged = _truncated_zip(tmp_path / "hub" / "Star Ocean (Japan).zip")
    ledger = tmp_path / "hub" / hub.LEDGER
    ledger.write_text(json.dumps([{"id": "a", "url": "hub://x", "name": "Star Ocean (Japan)",
                                   "state": "done", "file": str(damaged), "detail": ""}]))
    assert hub.fetch_again(str(damaged), "arrived damaged") is True
    [row] = json.loads(ledger.read_text())
    assert row["state"] == "pending" and row["file"] == "" and row["detail"] == "arrived damaged"
    assert not damaged.exists(), "the next fetch starts over"
    assert hub.completed(fetch=False) == [], "nothing is reported until it is fetched again"


def test_fetch_again_touches_nothing_outside_its_own_folder(tmp_path):
    hub = _hub(tmp_path)
    outside = _truncated_zip(tmp_path / "Star Ocean (Japan).zip")
    (tmp_path / "hub" / hub.LEDGER).write_text(json.dumps([{"id": "a", "url": "hub://x", "state": "done",
                                                             "file": str(outside)}]))
    assert hub.fetch_again(str(outside), "x") is False and outside.exists()
    assert hub.fetch_again(str(tmp_path / "hub" / "unknown.zip"), "x") is False


# -- the import sweep ------------------------------------------------------------

class _Client:
    name = romarr_name = display_name = "fake"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path, protocol):
        self.protocol = protocol
        self.path = path
        self.again = []

    def completed(self):
        return [{"hash": "abc", "name": "Star Ocean (Japan)", "content_path": str(self.path)}]

    def fetch_again(self, content_path, why):
        self.again.append(content_path)
        return True


class _PlainClient(_Client):
    """A client that cannot fetch a finished job again."""

    fetch_again = None


@pytest.fixture
def sweep(tmp_path):
    lib = tmp_path / "roms"
    (lib / "snes").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    (tmp_path / "dl").mkdir()
    damaged = _truncated_zip(tmp_path / "dl" / "Star Ocean (Japan).zip")

    def run(protocol, item=None, kind=_Client):
        item = item or QueueItem(game="Star Ocean", platform="snes", release="Star Ocean (Japan)",
                                 indexer="hub:archive-org", seeders=1, state="grabbed",
                                 download_id="abc", download_client="fake-1")
        client = kind(damaged, protocol)
        svc.queue = [item]
        svc.clients = [client]
        svc._import_finished()
        return item, client
    return run


def test_a_damaged_direct_download_is_fetched_again_then_blamed(sweep):
    item, client = sweep("hub")
    assert client.again and item.state == "grabbed" and item.damaged_fetches == 1, item
    assert item.release_fault is False and "fetching it again (attempt 1 of 2)" in item.detail
    item, _ = sweep("hub", item)
    assert item.damaged_fetches == 2 and item.state == "grabbed"
    item, client = sweep("hub", item)
    assert client.again == [] and item.state == "import-failed" and item.release_fault is True, item
    assert "damaged again after 2 fresh download(s)" in item.detail


def test_a_damaged_torrent_is_the_upload_and_the_releases_fault(sweep):
    item, client = sweep("torrent")
    assert client.again == [] and item.state == "import-failed" and item.release_fault is True, item
    assert "could not preview import" in item.detail and "the upload itself is damaged" in item.detail


def test_a_damaged_download_from_any_other_client_stays_a_failed_import(sweep):
    item, _ = sweep("", kind=_PlainClient)
    assert item.state == "import-failed" and item.release_fault is False, item
