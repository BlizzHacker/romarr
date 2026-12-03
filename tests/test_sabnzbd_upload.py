"""SABnzbd receives uploaded NZB bytes so it never needs a route to Prowlarr/indexers (#391)."""

from __future__ import annotations

import requests

from romarr.downloaders import SABnzbd, SabConfig

NZB = b'<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"></nzb>'
URL = "http://prowlarr:9696/8/download?apikey=SECRET"


class _Resp:
    """Minimal requests.Response stand-in."""

    def __init__(self, content=b"", body=None, error=None):
        self.content = content
        self._body = body
        self._error = error

    def raise_for_status(self):
        if self._error:
            raise self._error

    def iter_content(self, chunk_size=1):
        yield self.content

    def json(self):
        return self._body


class _SabSession:
    """Serves indexer GET and SABnzbd API, recording every call."""

    def __init__(self, nzb=None, get_error=None):
        self.nzb = nzb
        self.get_error = get_error
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        if url.startswith("http://sab"):
            return _Resp(body={"status": True, "nzo_ids": ["SAB_url"]})
        if self.get_error:
            raise self.get_error
        return _Resp(content=self.nzb)

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return _Resp(body={"status": True, "nzo_ids": ["SAB_file"]})


def _sab(sess):
    return SABnzbd(SabConfig(base_url="http://sab:8080", api_key="k", category="roms"), sess)


def test_sabnzbd_add_fetches_nzb_and_uploads_via_addfile():
    sess = _SabSession(nzb=NZB)
    client = _sab(sess)
    assert client.add(URL, name="Example Game USA")
    assert client.last_job_id == "SAB_file"
    post = [c for c in sess.calls if c[0] == "POST"][0][2]
    assert post["params"]["mode"] == "addfile"
    assert post["params"]["cat"] == "roms"
    assert post["files"]["name"][:2] == ("Example Game USA.nzb", NZB)
    assert not any(c[2].get("params", {}).get("mode") == "addurl" for c in sess.calls)


def test_sabnzbd_add_falls_back_to_addurl_when_romarr_cannot_fetch():
    sess = _SabSession(get_error=requests.ConnectionError())
    client = _sab(sess)
    assert client.add(URL, name="X")
    assert client.last_job_id == "SAB_url"
    sab = [c for c in sess.calls if c[1].startswith("http://sab")][0][2]
    assert sab["params"]["mode"] == "addurl"
    assert sab["params"]["name"] == URL


def test_sabnzbd_add_falls_back_when_response_is_not_an_nzb():
    sess = _SabSession(nzb=b"<html>login</html>")
    assert _sab(sess).add(URL)
    assert not any(c[0] == "POST" for c in sess.calls)


def test_sabnzbd_add_falls_back_when_nzb_exceeds_size_limit():
    sess = _SabSession(nzb=NZB + b"x" * 200)
    client = _sab(sess)
    client.MAX_NZB_BYTES = 100
    assert client.add(URL)
    assert not any(c[0] == "POST" for c in sess.calls)


def test_sabnzbd_fetch_failure_never_logs_keyed_url(caplog):
    _sab(_SabSession(get_error=requests.Timeout())).add(URL)
    assert "SECRET" not in caplog.text
