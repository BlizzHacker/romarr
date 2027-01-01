"""A hub download the server cuts off is resumed where it broke off.

archive.org closes long transfers partway now and then ("peer closed
connection without sending complete message body", 2.08 of 2.90 GB into one
PS2 disc). The hub lane failed the whole job on the first drop, so the
download started again from nothing on the next grab, if the release was
grabbed again at all.

`hub.download_resuming` asks rom_hub's downloader for the same file again,
which resumes from the bytes on disk with a Range request. A source that
still drops after every resume fails the job with how far it got; the
import sweep fails its queue row with that reason, the game stays on Wanted,
and the partial stays for the next grab of the release to resume from.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from romarr import hub
from romarr.app import QueueItem, ROMarr
from romarr.downloaders import HubConfig, HubDownloader

httpx = pytest.importorskip("httpx")
importer = pytest.importorskip("rom_hub.importer")

ROW = {"source_id": "ia:thaw", "title": "Tony Hawk's American Wasteland (USA) (Collector's Edition)",
       "platform": "ps2", "size_bytes": 4096, "url": "https://archive.org/details/ps2",
       "extra": {}, "plugin": "archive-org"}
URL = "https://archive.org/download/ps2/game.zip"
#: rom_hub writes whole chunks, so a cut keeps what came before the chunk it broke in.
CHUNK = importer.STREAM_CHUNK_BYTES
BODY = bytes(range(256)) * (CHUNK * 3 // 256 + 16)  # three chunks and a little more


class _Cut(httpx.SyncByteStream):
    """A body that stops after `keep` bytes the way a dropped connection does."""

    def __init__(self, data, keep):
        self.data, self.keep = data, keep

    def __iter__(self):
        yield self.data[:self.keep]
        raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")


def _server(drops, requests, body=BODY):
    """A mirror that drops the first `drops` transfers one chunk and a half in, and honours Range."""
    def handle(request):
        requests.append(request.headers.get("range", ""))
        start = int(request.headers["range"][6:-1]) if "range" in request.headers else 0
        rest = body[start:]
        status = 206 if start else 200
        headers = {"content-length": str(len(rest))}
        if len(requests) <= drops:
            return httpx.Response(status, headers=headers, stream=_Cut(rest, CHUNK + CHUNK // 2))
        return httpx.Response(status, headers=headers, content=rest)
    return httpx.MockTransport(handle)


def _downloader(transport):
    return importer.HttpDownloader(allowlist=["archive.org"], transport=transport)


def test_a_dropped_download_resumes_where_it_broke_off(tmp_path):
    requests, waits = [], []
    with _downloader(_server(2, requests)) as downloader:
        saved = hub.download_resuming(downloader, URL, tmp_path / "game.zip", len(BODY),
                                      sleep=waits.append)
    assert Path(saved).read_bytes() == BODY
    assert requests == ["", f"bytes={CHUNK}-", f"bytes={2 * CHUNK}-"]
    assert waits == list(hub.RESUME_WAITS[:2])


def test_a_source_that_keeps_dropping_is_given_up_on_and_its_bytes_kept(tmp_path):
    requests, waits = [], []
    dest = tmp_path / "game.zip"
    big = len(hub.RESUME_WAITS) + 1
    large = bytes(range(256)) * (CHUNK * 8 // 256)  # more chunks than the drops keep
    with _downloader(_server(big + 1, requests, large)) as downloader:
        with pytest.raises(hub.DroppedDownload) as caught:
            hub.download_resuming(downloader, URL, dest, len(large), sleep=waits.append)
    assert len(requests) == big and waits == list(hub.RESUME_WAITS)
    kept = dest.stat().st_size
    assert kept == CHUNK * big, "the partial stays for a later attempt"
    assert f"archive.org dropped the connection {big} times" in str(caught.value)
    assert f"{kept} of {len(large)} bytes are kept" in str(caught.value)


def test_a_drop_is_logged_and_reported_without_the_url(tmp_path, caplog):
    """A plugin's download link may carry a token; a drop names only its error type."""
    requests = []
    signed = URL + "?token=s3cret"
    with _downloader(_server(len(hub.RESUME_WAITS) + 1, requests)) as downloader:
        with pytest.raises(hub.DroppedDownload) as caught:
            hub.download_resuming(downloader, signed, tmp_path / "game.zip", len(BODY), sleep=lambda _: None)
    assert "(RemoteProtocolError)" in str(caught.value) and caught.value.__cause__ is None
    assert "s3cret" not in str(caught.value) and "s3cret" not in caplog.text
    assert "broke off (RemoteProtocolError)" in caplog.text


def test_a_refusal_is_not_retried():
    calls = []

    class Refusing:
        def download(self, url, dest, size=None, **kwargs):
            calls.append(url)
            raise importer.DownloadError(f"downloading {url!r} failed with HTTP 404")

    with pytest.raises(importer.DownloadError):
        hub.download_resuming(Refusing(), URL, Path("/nonexistent/game.zip"), 10, sleep=calls.append)
    assert calls == [URL], "an answer is not asked for again"


# -- the queue ------------------------------------------------------------------

def test_a_download_that_kept_dropping_fails_its_row_with_the_reason_and_stays_wanted(tmp_path):
    reason = ("DroppedDownload: archive.org dropped the connection 6 times; "
              "2084501539 of 2904219339 bytes are kept and a later attempt resumes from them")
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    client = HubDownloader(HubConfig(save_path=str(tmp_path / "hub")),
                           fetch=lambda row, dest: {"ok": False, "error": reason, "files": []})
    client.romarr_id = "hub-1"
    service.clients = [client]
    client.add(hub.encode_result(ROW), name=ROW["title"])
    row = service.store.enqueue(QueueItem(
        "Tony Hawk's American Wasteland", "ps2", ROW["title"], 0, "grabbed",
        at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        release_id=f"hub:archive-org|{ROW['title'].lower()}|4096", indexer="hub:archive-org",
        size=4096, download_client="hub-1"))
    client.completed()

    assert service._fail_dead_ledger_rows() == 1
    assert row.state == "failed" and not row.release_fault
    assert "dropped the connection 6 times" in row.detail and "stalled" not in row.detail
    assert service.retire_dead_downloads()["blocklisted"] == 0
    assert any(w.game == "Tony Hawk's American Wasteland" for w in service.store.wanted)
