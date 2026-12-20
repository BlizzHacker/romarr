"""An indexer that answers the NZB download with an HTTP error has refused it.

`SABnzbd.add` fetches the NZB itself and falls back to `mode=addurl` when it
cannot (#391). That fallback also ran when the indexer did answer, with HTTP 429
for an exhausted grab quota for example. SABnzbd then got the same answer and
kept the job at "Grabbing", going back to the exhausted indexer, until the
stall timeout retired the row and blocklisted the release for the indexer's
limit.

The grab now fails at once, classified the way Sonarr and Radarr classify it in
UsenetClientBase: 404/410 (or Newznab error 300) means the NZB is gone, which
is the release's fault; anything else means the indexer refused, which is not.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest
import requests

from romarr.app import ROMarr
from romarr.downloaders import SabConfig, SABnzbd, retry_after_seconds
from romarr.selection import Release
from tests._dl_fakes import Reply

URL = "http://prowlarr:9696/8/download?apikey=SECRET"


class _Session:
    """The indexer answers every NZB request with `status`; SABnzbd accepts anything."""

    def __init__(self, status, headers=None, body=b"<html>Too Many Requests</html>"):
        self.status = status
        self.headers = headers or {}
        self.body = body
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        if url.startswith("http://sab"):
            return Reply({"status": True, "nzo_ids": ["SAB_url"]})
        if self.status == 200:
            return Reply(content=b'<?xml version="1.0"?><nzb xmlns="x"></nzb>')
        if self.status == "body":
            return Reply(content=self.body, headers=self.headers)
        return Reply(content=self.body, status=self.status, headers=self.headers)

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return Reply({"status": True, "nzo_ids": ["SAB_file"]})


def _sab(session):
    """A SABnzbd client whose HTTP goes through `session`."""
    return SABnzbd(SabConfig(base_url="http://sab:8080", api_key="k", category="roms"), session)


def _sab_calls(session):
    """The calls that reached SABnzbd, as opposed to the indexer."""
    return [c for c in session.calls if c[1].startswith("http://sab")]


@pytest.mark.parametrize("status", [429, 403, 500, 503])
def test_an_indexer_refusal_is_not_handed_to_sabnzbd(status):
    session = _Session(status)
    client = _sab(session)

    assert client.add(URL, name="Example Game Update v1.0.1") is False

    assert _sab_calls(session) == []
    refusal = client.last_refusal
    assert f"HTTP {status}" in refusal.detail
    assert refusal.unavailable is False


@pytest.mark.parametrize("status", [404, 410])
def test_a_gone_nzb_is_reported_unavailable(status):
    session = _Session(status)
    client = _sab(session)

    assert client.add(URL) is False

    assert _sab_calls(session) == []
    assert client.last_refusal.unavailable is True


def test_retry_after_is_kept():
    client = _sab(_Session(429, headers={"Retry-After": "120"}))
    client.add(URL)
    assert client.last_refusal.retry_after == 120.0


@pytest.mark.parametrize("header", ["", "soon", "-5", "9" * 200])
def test_an_unusable_retry_after_is_ignored(header):
    assert retry_after_seconds(Reply(headers={"Retry-After": header})) is None


def test_retry_after_as_an_http_date():
    soon = format_datetime(datetime.now(UTC) + timedelta(seconds=600), usegmt=True)
    assert 590 < retry_after_seconds(Reply(headers={"Retry-After": soon})) <= 600


def test_an_http_date_without_a_zone_is_gmt():
    soon = (datetime.now(UTC) + timedelta(seconds=600)).strftime("%a, %d %b %Y %H:%M:%S")
    assert 590 < retry_after_seconds(Reply(headers={"Retry-After": soon})) <= 600


def test_retry_after_is_bounded_to_a_day():
    assert retry_after_seconds(Reply(headers={"Retry-After": "9999999"})) == 86400.0


def test_a_refusal_never_names_the_keyed_url(caplog):
    client = _sab(_Session(429))
    client.add(URL)
    assert "SECRET" not in caplog.text
    assert "SECRET" not in client.last_refusal.detail


def test_a_later_successful_add_clears_the_refusal():
    session = _Session(429)
    client = _sab(session)
    client.add(URL)
    session.status = 200
    assert client.add(URL) is True
    assert client.last_refusal is None


@pytest.mark.parametrize(("code", "unavailable"), [(501, False), (500, False), (100, False),
                                                    (300, True)])
def test_a_newznab_error_document_is_a_refusal(code, unavailable):
    """Some indexers answer HTTP 200 with a Newznab error instead of an NZB."""
    session = _Session("body", body=(f'<?xml version="1.0" encoding="UTF-8"?>\n'
                                     f'<error code="{code}" description="limit"/>').encode())
    client = _sab(session)

    assert client.add(URL) is False

    assert _sab_calls(session) == []
    assert f"newznab error {code}" in client.last_refusal.detail
    assert client.last_refusal.unavailable is unavailable


def test_a_newznab_error_document_keeps_its_retry_after():
    """A limit reported with HTTP 200 still says how long to wait."""
    session = _Session("body", headers={"Retry-After": "3600"},
                       body=b'<?xml version="1.0"?><error code="501" description="limit"/>')
    client = _sab(session)

    assert client.add(URL) is False

    assert client.last_refusal.retry_after == 3600.0


def test_a_non_nzb_page_is_still_handed_over():
    """Only a Newznab error is a refusal; any other page keeps the old fallback."""
    session = _Session("body", body=b"<html><body>Please log in</body></html>")
    client = _sab(session)
    assert client.add(URL) is True
    assert _sab_calls(session)[0][2]["params"]["mode"] == "addurl"


def test_unreachable_indexer_still_falls_back_to_addurl():
    """#391's case is unchanged: ROMarr has no route, SABnzbd may have one."""
    class _Unreachable(_Session):
        def get(self, url, **kw):
            if url.startswith("http://sab"):
                return super().get(url, **kw)
            self.calls.append(("GET", url, kw))
            raise requests.ConnectionError()

    session = _Unreachable(0)
    client = _sab(session)
    assert client.add(URL) is True
    assert _sab_calls(session)[0][2]["params"]["mode"] == "addurl"
    assert client.last_refusal is None


# --- what the grab records ---------------------------------------------------

class _FakeProwlarr:
    """Prowlarr returning a fixed list of releases for any search."""

    def __init__(self, releases):
        self._releases = releases
        self._config = type("C", (), {"base_url": "http://prowlarr", "api_key": "k"})()

    def search(self, *a, **kw):
        return list(self._releases)


def _nzb_release(title, indexer="Usenet Indexer"):
    """A usenet release whose NZB is behind the keyed Prowlarr URL."""
    return Release(title=title, size=3_000_000, seeders=0, categories=(1030,),
                   download_url=URL, protocol="usenet", indexer=indexer)


@pytest.mark.parametrize(("status", "blocklisted"), [(429, 0), (503, 0), (404, 1), (410, 1)])
def test_only_a_gone_nzb_blocklists_the_release(tmp_path, status, blocklisted):
    """A rate limit says nothing about the release; a removed NZB does."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.prowlarr = _FakeProwlarr([_nzb_release("Super Metroid (USA).smc")])
    service.clients = [_sab(_Session(status))]

    result = service.request("Super Metroid", "snes")

    assert result["ok"] is False
    assert f"HTTP {status}" in result["error"]
    row = service.queue[-1]
    assert row.state == "failed" and row.release_fault is bool(blocklisted)
    # A gone NZB is blocklisted at once, so the dead-download sweep neither
    # blocks it again nor starts a replacement search for it.
    assert len(service.blocklist) == blocklisted
    assert row.blocklisted is bool(blocklisted)
    swept = service.retire_dead_downloads()
    assert swept["blocklisted"] == 0 and swept["regrabbed"] == 0
