"""Handheld Sync's RomM client: which token each call uses, and which errors stop a job."""

from types import SimpleNamespace

import pytest

from romarr import handheld_romm
from romarr.handheld_romm import READ_SCOPES, WRITE_SCOPES, RommApi, RommError, from_service


class Response:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._body = body if body is not None else {}
        self.content = b""

    def json(self):
        return self._body


class Session:
    """Answers by path; records the bearer token each request carried."""

    def __init__(self, answers):
        self.answers = answers
        self.seen = []

    def request(self, method, url, headers=None, timeout=None, **kw):
        path = "/" + url.split("/", 3)[3].split("?")[0]
        self.seen.append((path, (headers or {}).get("Authorization")))
        answer = self.answers.get(path, Response(404))
        return answer() if callable(answer) else answer


def _library(api_token="", username="", password=""):
    config = SimpleNamespace(base_url="http://romm.test", api_token=api_token,
                             username=username, password=password)
    return SimpleNamespace(romm=SimpleNamespace(_config=config, token=lambda: "library-token"))


def test_password_sign_in_asks_for_a_token_that_can_read_firmware(monkeypatch):
    grants = []

    def post(url, timeout=None, data=None):
        grants.append(data["scope"])
        return Response(200, {"access_token": "plugin-" + ("write" if "write" in data["scope"]
                                                          else "read")})

    monkeypatch.setattr(handheld_romm.requests, "post", post)
    api = from_service(_library(username="me", password="pw"))
    assert api._token(False) == "plugin-read"
    assert api._token(False) == "plugin-read"  # cached, not a second grant
    assert api._token(True) == "plugin-write"
    assert grants == [READ_SCOPES, WRITE_SCOPES]
    assert "firmware.read" in READ_SCOPES


def test_a_refused_read_grant_falls_back_to_the_library_token(monkeypatch):
    calls = []
    monkeypatch.setattr(handheld_romm.requests, "post",
                        lambda url, timeout=None, data=None: calls.append(1) or Response(403))
    api = from_service(_library(username="me", password="pw"))
    assert api._token(False) == "library-token"
    assert api._token(False) == "library-token"
    assert len(calls) == 1  # refused once, not asked again for every request
    assert api._token(True) is None


def test_a_grant_that_times_out_is_asked_again(monkeypatch):
    answers = [Response(503), Response(200, {"access_token": "plugin-read"})]
    monkeypatch.setattr(handheld_romm.requests, "post",
                        lambda url, timeout=None, data=None: answers.pop(0))
    api = from_service(_library(username="me", password="pw"))
    assert api._token(False) == "library-token"  # RomM was briefly down
    assert api._token(False) == "plugin-read"    # and is asked again once it is back


def test_an_api_token_is_used_as_it_is(monkeypatch):
    monkeypatch.setattr(handheld_romm.requests, "post",
                        lambda *a, **k: pytest.fail("no password grant with an API token"))
    api = from_service(_library(api_token="rmm_abc", username="me", password="pw"))
    assert api._token(False) == "rmm_abc" and api._token(True) == "rmm_abc"


def test_a_firmware_403_names_the_missing_scope():
    session = Session({"/api/firmware": Response(403), "/api/platforms": Response(200, [])})
    api = RommApi("http://romm.test", lambda write: "t", session=session)
    with pytest.raises(RommError, match="firmware.read"):
        api.firmware([])


def test_a_failed_smart_collection_read_is_not_an_empty_list():
    session = Session({"/api/collections": Response(200, []),
                       "/api/collections/smart": Response(503)})
    api = RommApi("http://romm.test", lambda write: "t", session=session)
    with pytest.raises(RommError) as caught:
        api.collections()
    assert caught.value.status == 503


def test_a_romm_without_smart_collections_still_lists_manual_ones():
    session = Session({"/api/collections": Response(200, [{"id": 1, "name": "A", "rom_ids": [3]}]),
                       "/api/collections/smart": Response(404)})
    api = RommApi("http://romm.test", lambda write: "t", session=session)
    assert [c["key"] for c in api.collections()] == ["manual:1"]


def test_version_reports_why_romm_could_not_be_asked():
    session = Session({"/api/heartbeat": Response(401), "/api/config": Response(401)})
    api = RommApi("http://romm.test", lambda write: "t", session=session)
    with pytest.raises(RommError, match="401"):
        api.version()
    answered = Session({"/api/heartbeat": Response(200, {"SYSTEM": {}}),
                        "/api/config": Response(500)})
    assert RommApi("http://romm.test", lambda w: "t", session=answered).version() == ""
