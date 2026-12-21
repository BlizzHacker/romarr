"""A torrent download the indexer refuses backs it off, as a refused NZB does.

ROMarr fetches a .torrent through Prowlarr itself (issue #90). Prowlarr
passes on the indexer's HTTP error, and answers 429 with a Retry-After while
it has the indexer disabled. Either is the indexer refusing the grab, so it
backs off (romarr/indexer_status.py) and a request moves on to its next
release. A gone torrent (404/410) is the release's problem.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
import requests

from romarr.app import ROMarr
from romarr.downloaders import Transmission, TransmissionConfig
from romarr.indexer_status import PERIODS
from romarr.indexers import Prowlarr, ProwlarrConfig
from romarr.selection import Release

TORRENT = b"d4:infod4:name1:xee"


class _Answer:
    """A streamed Prowlarr answer."""

    def __init__(self, status=200, *, body=b"", headers=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self.headers = headers or {}
        self._body = body

    def close(self):
        pass

    def iter_content(self, chunk_size=65536):
        yield self._body


class _Downloads:
    """Prowlarr's download endpoint: each indexer number answers as told."""

    def __init__(self, answers):
        self.answers = answers
        self.fetched: list[int] = []

    def get(self, url, **kw):
        indexer = int(url.split("/")[3])
        self.fetched.append(indexer)
        answer = self.answers[indexer]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _release(indexer, n):
    """A torrent from `indexer` behind Prowlarr download link `n`."""
    return Release("Super Metroid (USA).smc", 3_000_000, 20, (1030,),
                   f"http://prowlarr:9696/{n}/download?apikey=SECRET", "torrent",
                   indexer=indexer)


def _service(tmp_path, answers):
    """ROMarr with Prowlarr and Transmission, two indexers holding the release."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.indexer_status._clock = lambda: 1000.0
    downloads = _Downloads(answers)
    service.prowlarr = Prowlarr(ProwlarrConfig("http://prowlarr:9696", "SECRET"), downloads)
    service.prowlarr.indexer_status = service.indexer_status
    releases = [_release("Busy Indexer", 1), _release("Other Indexer", 2)]
    service.prowlarr.search = lambda *a, **kw: list(releases)
    service.prowlarr._private_ids = dict
    client = Transmission(TransmissionConfig("http://transmission:9091"))
    client._rpc_version = 17
    client._call = Mock(return_value={"result": "success",
                                      "arguments": {"torrent-added": {"hashString": "a" * 40}}})
    service.clients = [client]
    return service, downloads, client


def test_a_rate_limited_torrent_backs_the_indexer_off_for_its_retry_after(tmp_path):
    service, _, client = _service(tmp_path, {1: _Answer(429, headers={"Retry-After": "900"})})

    result = service.grab(_release("Busy Indexer", 1), "Super Metroid", "snes")

    assert result["ok"] is False and result["indexer_refused"] is True
    assert service.indexer_status.blocked_for("Busy Indexer") == 900
    client._call.assert_not_called()


@pytest.mark.parametrize("status", [500, 503])
def test_an_indexer_failure_climbs_the_ladder(tmp_path, status):
    """Prowlarr answers 500 for any failure of the indexer behind it."""
    service, _, _ = _service(tmp_path, {1: _Answer(status)})

    service.grab(_release("Busy Indexer", 1), "Super Metroid", "snes")

    assert service.indexer_status.blocked_for("Busy Indexer") == PERIODS[1]


@pytest.mark.parametrize("answer", [_Answer(404), _Answer(410),
                                    requests.ConnectionError(), _Answer(200, body=b"<html>")])
def test_a_gone_torrent_or_a_fault_on_this_side_is_not_held_against_the_indexer(tmp_path, answer):
    service, _, _ = _service(tmp_path, {1: answer})

    service.grab(_release("Busy Indexer", 1), "Super Metroid", "snes")

    assert service.indexer_status.blocked() == {}


@pytest.mark.parametrize("status", [400, 401, 403])
def test_prowlarrs_answer_about_romarrs_own_request_is_not_the_indexers(tmp_path, status):
    """A bad link or a wrong API key is ROMarr's problem: no backoff, no next release."""
    service, downloads, _ = _service(tmp_path, {1: _Answer(status), 2: _Answer(body=TORRENT)})

    assert service.request("Super Metroid", "snes")["ok"] is False

    assert service.indexer_status.blocked() == {}
    assert downloads.fetched == [1]


def test_a_request_moves_on_to_the_next_torrent_after_a_refusal(tmp_path):
    service, downloads, _ = _service(tmp_path, {1: _Answer(429), 2: _Answer(body=TORRENT)})

    result = service.request("Super Metroid", "snes")

    assert result["ok"] is True
    assert downloads.fetched == [1, 2]
    assert service.queue[-1].indexer == "Other Indexer"


def test_a_request_moves_on_after_a_gone_torrent_too(tmp_path):
    service, downloads, _ = _service(tmp_path, {1: _Answer(404), 2: _Answer(body=TORRENT)})

    assert service.request("Super Metroid", "snes")["ok"] is True
    assert downloads.fetched == [1, 2]


@pytest.mark.parametrize(("status", "blocklisted"), [(429, 0), (500, 0), (401, 0), (404, 1), (410, 1)])
def test_only_a_gone_torrent_blocklists_the_release(tmp_path, status, blocklisted):
    """As for a gone NZB: otherwise every search picks the dead torrent first again."""
    service, _, _ = _service(tmp_path, {1: _Answer(status)})

    service.grab(_release("Busy Indexer", 1), "Super Metroid", "snes")

    row = service.queue[-1]
    assert row.state == "failed" and row.release_fault is bool(blocklisted)
    assert len(service.blocklist) == blocklisted
    assert row.blocklisted is bool(blocklisted)
    swept = service.retire_dead_downloads()
    assert swept["blocklisted"] == 0 and swept["regrabbed"] == 0


def test_a_fetched_torrent_steps_the_indexer_down(tmp_path):
    service, _, _ = _service(tmp_path, {1: _Answer(body=TORRENT)})
    status = service.indexer_status
    status.record_failure("Busy Indexer")
    status.record_failure("Busy Indexer")          # level 2
    status._status["busy indexer"] = (2, 0.0)       # the wait is over
    status._clock = lambda: 1001.0                  # and the fetch begins after it

    assert service.grab(_release("Busy Indexer", 1), "Super Metroid", "snes")["ok"] is True

    assert status.record_failure("Busy Indexer") == PERIODS[2]


def test_the_refusal_check_reads_only_an_http_error():
    service = ROMarr.__new__(ROMarr)
    service.indexer_status = Mock()
    pick = _release("Busy Indexer", 1)

    for err in (ValueError("bad file"), type("E", (Exception,), {"status": 302})()):
        assert service._note_torrent_fetch(pick, 0.0, err) == 0.0
    service.indexer_status.record_failure.assert_not_called()
