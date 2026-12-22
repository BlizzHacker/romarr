"""NZBGet and NZBVortex see the indexer's refusal, as SABnzbd does.

Sonarr fetches the NZB itself for every usenet client, so an indexer's 429,
quota or Newznab error is seen whichever client takes the download. ROMarr
did that for SABnzbd only: NZBGet was handed the URL and fetched it itself,
and NZBVortex's own fetch failed without saying why. See
tests/test_sabnzbd_nzb_refused.py for the SABnzbd side.
"""

from __future__ import annotations

import base64
import itertools
import zlib
from unittest.mock import patch
from urllib.parse import urljoin

import pytest
import requests

from romarr.app import ROMarr
from romarr.downloaders import (
    Blackhole,
    BlackholeConfig,
    NZBGet,
    NzbgetConfig,
    NZBVortex,
    NzbVortexConfig,
)
from romarr.indexer_status import PERIODS
from romarr.nntp import BuiltinNzbClient, BuiltinNzbConfig
from romarr.selection import Release
from tests._dl_fakes import Reply

NZB = b'<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"></nzb>'


class _Indexer:
    """Indexer download links answering as told; NZBGet's RPC accepting appends."""

    def __init__(self, answers):
        self.answers = answers
        self.fetched: list[str] = []
        self.appends: list[list] = []

    def get(self, url, **kw):
        self.fetched.append(url)
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        # Redirects are followed unless asked not to, as requests does.
        if (kw.get("allow_redirects", True)
                and getattr(answer, "status_code", 200) in (301, 302, 303, 307, 308)):
            return self.get(urljoin(url, answer.headers["Location"]), **kw)
        return answer

    def post(self, url, **kw):
        self.appends.append(kw["json"]["params"])
        return Reply({"result": len(self.appends)})


def _nzbget(answers, origins=("https://indexer.example", "https://other.example")):
    """NZBGet on a session that is also the indexer, with these configured origins."""
    session = _Indexer(answers)
    client = NZBGet(NzbgetConfig(base_url="http://nzbget:6789"), session)
    client.allowed_origins_provider = lambda: origins
    return client, session


LINK = "https://indexer.example/getnzb/1?apikey=SECRET"


@pytest.mark.parametrize("link", [
    "https://elsewhere.example/getnzb/1?apikey=SECRET",   # not a configured origin
    "https://indexer.example:8443/getnzb/1",               # another port
    "http://indexer.example/getnzb/1",                     # another scheme
])
def test_nzbget_fetches_from_its_own_network_outside_the_configured_origins(link):
    """ROMarr fetches only from configured indexers; any other link goes to NZBGet as before."""
    client, session = _nzbget({})

    assert client.add(link, name="Super Metroid") is True

    assert session.fetched == []
    assert session.appends[0][1] == link
    assert client.last_fetched_nzb is False


def _redirect(location):
    """A redirect answer to `location`."""
    return Reply(status=302, headers={"Location": location})


@pytest.mark.parametrize("target", [
    "http://127.0.0.1:8080/api",            # loopback
    "http://10.0.0.5/admin",                # private network
    "http://169.254.169.254/latest",        # link-local (cloud metadata)
    "http://localhost/x.nzb",
])
def test_nzbget_does_not_follow_a_redirect_into_a_private_network(target):
    """A configured origin's redirect must not steer ROMarr into its own network."""
    client, session = _nzbget({LINK: _redirect(target), target: Reply(content=NZB)})

    assert client.add(LINK, name="Super Metroid") is True

    assert session.fetched == [LINK]
    assert session.appends[0][1] == LINK         # NZBGet fetches it, as before
    assert client.last_fetched_nzb is False


def test_nzbget_follows_a_redirect_to_a_public_upstream_indexer():
    """Issue #769: Prowlarr redirects to a public upstream indexer; ROMarr fetches and uploads bytes."""
    public = "https://93.184.215.14/getnzb/1?apikey=SECRET"
    client, session = _nzbget({LINK: _redirect(public), public: Reply(content=NZB)})

    assert client.add(LINK) is True

    assert session.fetched == [LINK, public]
    assert client.last_fetched_nzb is True


def test_nzbget_follows_a_redirect_to_another_configured_origin():
    other = "https://other.example/getnzb/2"
    client, _ = _nzbget({LINK: _redirect(other), other: Reply(content=NZB)})

    assert client.add(LINK) is True
    assert client.last_fetched_nzb is True


def test_nzbget_is_handed_the_url_after_too_many_redirects():
    hops = [f"https://other.example/{n}" for n in range(8)]
    answers = {LINK: _redirect(hops[0])}
    answers.update({hop: _redirect(nxt) for hop, nxt in itertools.pairwise(hops)})
    client, session = _nzbget(answers)

    assert client.add(LINK) is True
    assert session.appends[0][1] == LINK


def test_nzbget_without_a_list_of_origins_fetches_nothing_itself():
    client, session = _nzbget({}, origins=())
    client.allowed_origins_provider = None

    assert client.add(LINK) is True

    assert session.fetched == []
    assert session.appends[0][1] == LINK


def test_romarr_gives_nzbget_its_configured_origins(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.store.put_item("indexers", {"type": "prowlarr", "name": "Prowlarr",
                                        "url": "http://prowlarr:9696", "api_key": "k"})
    client = service._build_client({"type": "nzbget", "url": "http://nzbget:6789"})

    assert client.allowed_origins_provider == service._nzb_allowed_origins
    assert client._fetches("http://prowlarr:9696/1/download?apikey=k") is True
    assert client._fetches("http://192.0.2.1/x.nzb") is False


def test_nzbget_is_not_handed_a_url_the_indexer_refused():
    client, session = _nzbget({LINK: Reply(status=429, headers={"Retry-After": "900"})})

    assert client.add(LINK, name="Super Metroid") is False

    assert client.last_refusal.retry_after == 900
    assert client.last_refusal.unavailable is False
    assert session.appends == []


def test_nzbget_reports_a_gone_nzb():
    client, _ = _nzbget({LINK: Reply(status=404)})

    assert client.add(LINK) is False
    assert client.last_refusal.unavailable is True


def test_nzbget_reports_a_newznab_error_document():
    client, session = _nzbget({LINK: Reply(content=b'<error code="501" description="limit"/>')})

    assert client.add(LINK) is False
    assert "501" in client.last_refusal.detail
    assert session.appends == []


def test_nzbget_uploads_the_nzb_it_fetched():
    client, session = _nzbget({LINK: Reply(content=NZB)})

    assert client.add(LINK, name="Super Metroid") is True

    assert client.last_fetched_nzb is True
    assert base64.b64decode(session.appends[0][1]) == NZB
    assert "SECRET" not in repr(session.appends)


def test_nzbget_is_handed_the_url_when_romarr_cannot_reach_the_indexer():
    client, session = _nzbget({LINK: requests.ConnectionError()})

    assert client.add(LINK) is True

    assert client.last_fetched_nzb is False
    assert session.appends[0][1] == LINK


def test_a_refusal_through_nzbget_backs_the_indexer_off_and_falls_through(tmp_path):
    other = "https://other.example/getnzb/2?apikey=SECRET"
    client, session = _nzbget({LINK: Reply(status=429, headers={"Retry-After": "600"}),
                               other: Reply(content=NZB)})
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.indexer_status._clock = lambda: 1000.0
    releases = [Release("Super Metroid (USA).smc", 3_000_000, 0, (1030,), LINK, "usenet",
                        indexer="Busy Indexer"),
                Release("Super Metroid (USA).smc", 3_000_000, 0, (1030,), other, "usenet",
                        indexer="Other Indexer")]
    service.prowlarr.search = lambda *a, **kw: list(releases)
    service.clients = [client]

    assert service.request("Super Metroid", "snes")["ok"] is True

    assert session.fetched == [LINK, other]
    assert service.indexer_status.blocked_for("Busy Indexer") == 600
    assert service.indexer_status.blocked_for("Other Indexer") == 0
    assert service.indexer_status.record_failure("Other Indexer") == PERIODS[1]


# --- NZBVortex ------------------------------------------------------------------

def _nzbvortex(answers):
    """NZBVortex whose daemon calls are recorded; the session is the indexer."""
    session = _Indexer(answers)
    client = NZBVortex(NzbVortexConfig(base_url="https://vortex:4321", api_key="KEY"), session)
    uploads: list[dict] = []

    def call(path, *, params=None, files=None, **kw):
        uploads.append({"path": path, "files": files})
        return {"add_uuid": "u1"}

    client._call = call
    return client, uploads


def test_nzbvortex_reports_a_refusal():
    client, uploads = _nzbvortex({LINK: Reply(status=429, headers={"Retry-After": "300"})})

    assert client.add(LINK, name="Super Metroid") is False

    assert client.last_refusal.retry_after == 300
    assert client.last_refusal.unavailable is False
    assert uploads == []


def test_nzbvortex_reports_a_gone_nzb():
    client, _ = _nzbvortex({LINK: Reply(status=410)})

    assert client.add(LINK) is False
    assert client.last_refusal.unavailable is True


def test_nzbvortex_does_not_upload_a_page_that_is_not_an_nzb():
    client, uploads = _nzbvortex({LINK: Reply(content=b"<html>log in</html>")})

    assert client.add(LINK) is False
    assert client.last_refusal is None
    assert uploads == []


def test_nzbvortex_uploads_the_nzb_it_fetched():
    client, uploads = _nzbvortex({LINK: Reply(content=NZB)})

    assert client.add(LINK, name="Super Metroid") is True

    assert client.last_fetched_nzb is True
    assert uploads[0]["files"]["name"][1] == NZB


# --- a gzipped NZB ----------------------------------------------------------------

def test_a_gzipped_nzb_is_unpacked_and_uploaded():
    """NZBVortex uploaded whatever came back; a .nzb.gz must still reach it."""
    import gzip

    client, uploads = _nzbvortex({LINK: Reply(content=gzip.compress(NZB))})

    assert client.add(LINK) is True
    assert uploads[0]["files"]["name"][1] == NZB


def test_every_member_of_a_gzipped_nzb_is_unpacked():
    """Concatenated .gz members are one file: the NZB is uploaded whole."""
    import gzip

    half = len(NZB) // 2
    body = gzip.compress(NZB[:half]) + gzip.compress(NZB[half:])
    client, uploads = _nzbvortex({LINK: Reply(content=body)})

    assert client.add(LINK) is True
    assert uploads[0]["files"]["name"][1] == NZB


def test_a_gzipped_nzb_with_a_broken_member_is_not_uploaded_in_part():
    import gzip

    body = gzip.compress(NZB) + gzip.compress(NZB)[:-8]
    client, uploads = _nzbvortex({LINK: Reply(content=body)})

    assert client.add(LINK) is False
    assert uploads == []


def test_a_corrupt_gzip_holding_an_nzb_marker_is_not_uploaded():
    """Stored (uncompressed) gzip shows "<nzb" in its raw bytes; corrupt, it is not an NZB."""
    import gzip

    body = gzip.compress(NZB, compresslevel=0) + gzip.compress(NZB)[:-8]
    assert b"<nzb" in body[:4096]
    client, uploads = _nzbvortex({LINK: Reply(content=body)})

    assert client.add(LINK) is False
    assert uploads == []


def test_a_gzip_of_many_empty_members_is_not_unpacked_member_by_member():
    """Empty members add no output, so the size limit alone would not bound the work."""
    import gzip

    from romarr.downloaders import _MAX_GZIP_MEMBERS, _gunzip_bounded

    empty = gzip.compress(b"")
    assert _gunzip_bounded(empty * (_MAX_GZIP_MEMBERS - 1) + gzip.compress(NZB), 10**6) == NZB
    calls = []
    real = zlib.decompressobj
    with patch("romarr.downloaders.zlib.decompressobj",
               side_effect=lambda *a: calls.append(a) or real(*a)):
        assert _gunzip_bounded(empty * 80_000 + gzip.compress(NZB), 10**6) == b""
    assert len(calls) == _MAX_GZIP_MEMBERS


def test_a_malformed_link_fails_the_nzbvortex_add_instead_of_raising():
    client, uploads = _nzbvortex({})

    assert client.add("http://[unclosed/getnzb") is False
    assert uploads == []


def test_a_gzipped_newznab_error_is_a_refusal():
    import gzip

    error = b'<?xml version="1.0"?><error code="501" description="Download limit"/>'
    client, uploads = _nzbvortex({LINK: Reply(content=gzip.compress(error))})

    assert client.add(LINK) is False
    assert "501" in client.last_refusal.detail
    assert uploads == []


def test_a_gzipped_nzb_over_the_size_limit_is_not_unpacked():
    """A small download must not unpack past the limit (a gzip bomb)."""
    import gzip

    big = NZB + b" " * (33 * 1024 * 1024)
    client, uploads = _nzbvortex({LINK: Reply(content=gzip.compress(big))})

    assert client.add(LINK) is False
    assert uploads == []


# --- the standalone NNTP client ---------------------------------------------------

VALID_NZB = (b'<nzb><file subject=\'"OK.sfc" yEnc\'><segments>'
             b'<segment bytes="4" number="1">m1@t</segment></segments></file></nzb>')


def _nntp(tmp_path, answers):
    """The built-in client, allowed to fetch from the indexer; jobs never start."""
    session = _Indexer(answers)
    client = BuiltinNzbClient(
        BuiltinNzbConfig(host="news.local", port=119, use_ssl=False, save_path=str(tmp_path / "dl")),
        session=session, allowed_origins=("https://indexer.example",))
    client._pool.submit = lambda *a, **kw: None
    return client, session


def test_the_nntp_client_reports_a_refusal(tmp_path):
    client, _ = _nntp(tmp_path, {LINK: Reply(status=429, headers={"Retry-After": "120"})})

    assert client.add(LINK, name="Super Metroid") is False

    assert client.last_refusal.retry_after == 120
    assert client.last_refusal.unavailable is False
    assert "429" in client.last_error


def test_the_nntp_client_reports_a_gone_nzb(tmp_path):
    client, _ = _nntp(tmp_path, {LINK: Reply(status=404)})

    assert client.add(LINK) is False
    assert client.last_refusal.unavailable is True


def test_the_nntp_client_reports_a_newznab_error_document(tmp_path):
    client, _ = _nntp(tmp_path, {LINK: Reply(content=b'<error code="500" description="limit"/>')})

    assert client.add(LINK) is False
    assert "500" in client.last_refusal.detail


def test_the_nntp_client_says_it_fetched_the_nzb(tmp_path):
    client, _ = _nntp(tmp_path, {LINK: Reply(content=VALID_NZB)})

    assert client.add(LINK, name="Super Metroid") is True
    assert client.last_fetched_nzb is True
    assert client.last_refusal is None

    assert client.add_nzb(VALID_NZB, name="Super Metroid") is True
    assert client.last_fetched_nzb is False


def test_the_nntp_clients_own_faults_are_not_refusals(tmp_path):
    """A link outside the allowed origins never reached an indexer."""
    client, session = _nntp(tmp_path, {})

    assert client.add("https://elsewhere.example/x.nzb") is False

    assert client.last_refusal is None
    assert session.fetched == []


def test_a_refusal_through_the_nntp_client_backs_the_indexer_off(tmp_path):
    other = "https://indexer.example/getnzb/2?apikey=SECRET"
    client, session = _nntp(tmp_path, {LINK: Reply(status=503), other: Reply(content=VALID_NZB)})
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.indexer_status._clock = lambda: 1000.0
    releases = [Release("Super Metroid (USA).smc", 3_000_000, 0, (1030,), LINK, "usenet",
                        indexer="Busy Indexer"),
                Release("Super Metroid (USA).smc", 3_000_000, 0, (1030,), other, "usenet",
                        indexer="Other Indexer")]
    service.prowlarr.search = lambda *a, **kw: list(releases)
    service.clients = [client]

    assert service.request("Super Metroid", "snes")["ok"] is True

    assert session.fetched == [LINK, other]
    assert service.indexer_status.blocked_for("Busy Indexer") == PERIODS[1]


# --- the usenet blackhole ---------------------------------------------------------

def _blackhole(tmp_path, answers):
    """A usenet blackhole whose session is the indexer."""
    session = _Indexer(answers)
    client = Blackhole(BlackholeConfig(drop_path=str(tmp_path / "drop"),
                                       watch_path=str(tmp_path / "watch"), mode="usenet"),
                       session=session)
    return client, tmp_path / "drop"


def test_the_usenet_blackhole_reports_a_refusal_and_writes_nothing(tmp_path):
    client, drop = _blackhole(tmp_path, {LINK: Reply(status=429, headers={"Retry-After": "60"})})

    assert client.add(LINK, name="Super Metroid") is False

    assert client.last_refusal.retry_after == 60
    assert not drop.exists() or not list(drop.iterdir())


def test_the_usenet_blackhole_does_not_write_a_newznab_error_as_an_nzb(tmp_path):
    client, drop = _blackhole(tmp_path, {LINK: Reply(content=b'<error code="501" description="limit"/>')})

    assert client.add(LINK, name="Super Metroid") is False

    assert "501" in client.last_refusal.detail
    assert not (drop / "Super Metroid.nzb").exists()


def test_the_usenet_blackhole_does_not_write_a_page_that_is_not_an_nzb(tmp_path):
    client, drop = _blackhole(tmp_path, {LINK: Reply(content=b"<html>log in</html>")})

    assert client.add(LINK, name="Super Metroid") is False

    assert client.last_refusal is None
    assert not (drop / "Super Metroid.nzb").exists()


def test_the_usenet_blackhole_writes_the_nzb_it_fetched(tmp_path):
    client, drop = _blackhole(tmp_path, {LINK: Reply(content=NZB)})

    assert client.add(LINK, name="Super Metroid") is True

    assert client.last_fetched_nzb is True
    assert (drop / "Super Metroid.nzb").read_bytes() == NZB
