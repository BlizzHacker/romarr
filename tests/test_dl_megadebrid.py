"""Mega-Debrid: a file-host link unlocker, registered under the hoster protocol.

Offline: every answer is shaped like Mega-Debrid's documented envelope
(https://api.mega-debrid.eu/ and the older
https://www.mega-debrid.eu/index.php?lang=es&page=api): `response_code`
"ok" on success, `response_text` otherwise -- with HTTP 200 either way.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time

import pytest
import requests

# downloaders first: the dl_ modules import from it, and the lead may import
# them from the bottom of downloaders.py.
import romarr.downloaders as downloaders
from romarr import dl_megadebrid
from romarr.dl_megadebrid import MegaDebrid, MegaDebridConfig, build
from romarr.hosters import HosterRoute


# --- the fakes -------------------------------------------------------------

class Reply:
    """A canned response, in the shapes `requests` hands back."""

    def __init__(self, body=None, *, status=200, text=None, content=b"", headers=None):
        self._body = body
        self.status_code = status
        self.headers = headers or {}
        self.content = content
        self.text = ("" if body is None else json.dumps(body)) if text is None else text

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def iter_content(self, chunk_size=None):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Router:
    """A session that answers from one function and remembers every call."""

    def __init__(self, handler):
        self._handler = handler
        self.calls = []

    def _do(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        return self._handler(method, url, kw) or Reply({})

    def get(self, url, **kw):
        return self._do("get", url, **kw)

    def post(self, url, **kw):
        return self._do("post", url, **kw)

    def actions(self):
        return [(c.get("params") or {}).get("action") for c in self.calls
                if c["url"] == MegaDebrid.DEFAULT_URL]


ROM = b"ROMBYTES"
TOKEN = "SECRETTOKEN123"
LINK = "https://1fichier.com/?abcdef123456"
DIRECT = "https://dl.mega-debrid.test/f/Super%20Metroid%20(USA).zip"


def key_of(url):
    return "link:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


def service(*, get_link=None):
    """Answers shaped like the documented envelope."""
    def handler(method, url, kw):
        if url.startswith("https://dl.mega-debrid.test/"):
            return Reply(content=ROM)
        action = (kw.get("params") or {}).get("action")
        if action == "getUserHistory":
            return Reply({"response_code": "ok", "response_text": "History"})
        if action == "getHostersList":
            return Reply({"response_code": "ok", "hosters": [
                {"name": "1fichier", "status": "up",
                 "domains": ["1fichier.com", "alterupload.com"]},
                {"name": "Rapidgator", "status": "up", "domains": ["rapidgator.net", "rg.to"]},
            ]})
        if action == "getLink":
            if get_link is not None:
                return get_link(kw)
            return Reply({"response_code": "ok", "response_text": "Lien debride",
                          "debridLink": DIRECT, "filename": "Super Metroid (USA).zip"})
        return None
    return handler


def mega(tmp_path, handler):
    session = Router(handler)
    client = MegaDebrid(MegaDebridConfig(api_token=TOKEN, save_path=str(tmp_path)),
                        session=session)
    client.MIN_INTERVAL = 0.0
    return client, session


# --- unlocking a file-host link ---------------------------------------------

def test_a_file_host_link_is_unlocked_and_downloaded(tmp_path):
    client, session = mega(tmp_path, service())
    assert client.add(LINK, name="Super Metroid (USA)")
    assert client.last_job_id == f"megadebrid:{key_of(LINK)}"
    assert session.calls == []          # recorded now, unlocked by the sweep

    done = client.completed()
    assert [(d["name"], d["id"], d["state"]) for d in done] == [
        ("Super Metroid (USA)", f"megadebrid:{key_of(LINK)}", "unlocked")]
    folder = tmp_path / f"megadebrid-{key_of(LINK)[5:]}"
    assert (folder / "Super Metroid (USA).zip").read_bytes() == ROM

    unlock, = [c for c in session.calls if (c.get("params") or {}).get("action") == "getLink"]
    # The documented token query parameter, and the link as a POST form field.
    assert unlock["method"] == "post"
    assert unlock["params"] == {"action": "getLink", "token": TOKEN}
    assert unlock["data"] == {"link": LINK}
    assert unlock["headers"] == {}
    assert unlock["timeout"] > 0


def test_a_finished_file_is_not_unlocked_again(tmp_path):
    client, session = mega(tmp_path, service())
    assert client.add(LINK)
    assert len(client.completed()) == 1
    session.calls.clear()
    assert len(client.completed()) == 1
    assert session.calls == []


def test_a_magnet_is_refused_so_torrents_go_elsewhere(tmp_path):
    """Its torrent API is not documented well enough to build on, so the row
    is a hoster row: a torrent grab never reaches it."""
    client, session = mega(tmp_path, service())
    assert not client.add("magnet:?xt=urn:btih:" + "a" * 40)
    assert "file-host links only" in client.last_error
    assert not client.add("https://indexer.test/release.torrent")
    assert session.calls == []
    assert client.protocol == "hoster"
    assert downloaders.pick_client("torrent", [client]) is None
    route = downloaders.pick_client("hoster", [client])
    assert isinstance(route, HosterRoute) and client in route.debrid


def test_the_hoster_route_hands_it_a_supported_link(tmp_path):
    client, _ = mega(tmp_path, service())
    route = HosterRoute.for_clients([client])
    assert route.add(LINK, name="Super Metroid (USA)")
    assert route.last_job_id == f"megadebrid:{key_of(LINK)}"


def test_two_grabs_with_one_title_get_their_own_folders(tmp_path):
    client, _ = mega(tmp_path, service())
    other = "https://rapidgator.net/file/xyz/Super_Metroid.zip.html"
    assert client.add(LINK, name="Super Metroid (USA)")
    assert client.add(other, name="Super Metroid (USA)")
    paths = {d["content_path"] for d in client.completed()}
    assert len(paths) == 2


def test_a_quoted_debrid_link_is_still_a_url(tmp_path):
    client, _ = mega(tmp_path, service(get_link=lambda kw: Reply({
        "response_code": "ok", "debridLink": f'"{DIRECT}"', "filename": "sm.zip"})))
    assert client.add(LINK)
    assert len(client.completed()) == 1


def test_a_missing_filename_falls_back_to_the_url(tmp_path):
    client, _ = mega(tmp_path, service(get_link=lambda kw: Reply({
        "response_code": "ok", "debridLink": DIRECT})))
    assert client.add(LINK)
    done, = client.completed()
    assert (tmp_path / done["content_path"] / "Super Metroid (USA).zip").is_file()


def test_a_filename_cannot_choose_a_path(tmp_path):
    client, _ = mega(tmp_path, service(get_link=lambda kw: Reply({
        "response_code": "ok", "debridLink": DIRECT, "filename": "../../evil.zip"})))
    assert client.add(LINK)
    done, = client.completed()
    assert (tmp_path / done["content_path"] / "evil.zip").is_file()
    assert not (tmp_path.parent / "evil.zip").exists()


# --- refusals, failures and limits ---------------------------------------------

def test_a_refusal_arrives_with_http_200(tmp_path):
    """THE Mega-Debrid trap: an error is a 200 whose envelope says so. Read
    as success, it would download nothing under a ROM's name; read as "still
    working", it would keep a dead link's row downloading for ever."""
    state = {"ok": False}

    def get_link(kw):
        if state["ok"]:
            return Reply({"response_code": "ok", "debridLink": DIRECT, "filename": "sm.zip"})
        return Reply({"response_code": "ko", "response_text": "Lien invalide ou hebergeur non supporte"})

    client, _ = mega(tmp_path, service(get_link=get_link))
    assert client.add(LINK)
    assert [r["id"] for r in client.active_downloads()] == [f"megadebrid:{key_of(LINK)}"]
    assert client.completed() == []
    assert "Lien invalide" in client.last_refusal
    assert client.active_downloads() == []           # left for the stall timeout
    state["ok"] = True
    assert len(client.completed()) == 1               # and it recovers if it works later
    assert [r["id"] for r in client.active_downloads()] == [f"megadebrid:{key_of(LINK)}"]


def test_a_refused_token_keeps_the_job_waiting(tmp_path):
    """A bad token is the account's fault, not the link's: retiring the job
    would blocklist a good release."""
    client, _ = mega(tmp_path, service(get_link=lambda kw: Reply({
        "response_code": "ko", "response_text": "Token error, please log-in"})))
    assert client.add(LINK)
    assert client.completed() == []
    assert client._last_api_error
    assert "API keys" in client.detail
    assert [r["id"] for r in client.active_downloads()] == [f"megadebrid:{key_of(LINK)}"]


def test_an_answer_without_a_download_link_is_a_refusal(tmp_path):
    client, _ = mega(tmp_path, service(get_link=lambda kw: Reply({
        "response_code": "ok", "debridLink": "", "filename": "x.zip"})))
    assert client.add(LINK)
    assert client.completed() == []
    assert client.active_downloads() == []


def test_reachable_uses_the_token_and_one_history_row(tmp_path):
    client, session = mega(tmp_path, service())
    assert client.reachable()
    call, = session.calls
    assert call["method"] == "get"
    assert call["params"] == {"action": "getUserHistory", "token": TOKEN, "limit": 1}


def test_a_refused_token_is_not_reachable(tmp_path):
    client, _ = mega(tmp_path, lambda m, u, kw: Reply({
        "response_code": "ko", "response_text": "Token error, please log-in"}))
    assert not client.reachable()
    assert "API keys" in client.detail


def test_the_host_list_reads_every_domain(tmp_path):
    client, session = mega(tmp_path, service())
    assert client.supports_host("1fichier.com")
    assert client.supports_host("alterupload.com")
    assert client.supports_host("www.rg.to")
    assert not client.supports_host("example.org")
    assert session.actions() == ["getHostersList"]       # read once, then cached


def test_an_html_page_is_no_answer(tmp_path):
    client, _ = mega(tmp_path, lambda m, u, kw: Reply(text="<html>maintenance</html>"))
    assert not client.reachable()
    assert client.add(LINK)
    assert client.completed() == []
    # Not knowing is not a refusal: the job stays alive.
    assert [r["id"] for r in client.active_downloads()] == [f"megadebrid:{key_of(LINK)}"]


def test_a_429_is_honoured_with_retry_after(tmp_path):
    client, session = mega(tmp_path, lambda m, u, kw: Reply(status=429, headers={"Retry-After": "45"}))
    before = time.monotonic()
    assert not client.reachable()
    assert client._cooldown_until >= before + 44
    sent = len(session.calls)
    assert not client.reachable()
    assert client.add(LINK) and client.completed() == []
    assert len(session.calls) == sent


def test_a_timeout_never_escapes_and_the_token_is_not_logged(tmp_path, caplog):
    def handler(method, url, kw):
        raise requests.ConnectionError(f"{url}?action=getLink&token={TOKEN}")

    client, _ = mega(tmp_path, handler)
    caplog.set_level(logging.DEBUG)
    assert not client.reachable()
    assert client.add(LINK)
    assert client.completed() == []
    assert client.supports_host("1fichier.com")    # cannot say -> do not refuse
    assert TOKEN not in caplog.text
    assert [r["id"] for r in client.active_downloads()] == [f"megadebrid:{key_of(LINK)}"]


def test_calls_are_spaced_without_a_long_sleep(tmp_path, monkeypatch):
    """The documented ban is for more than 50 requests a second."""
    slept = []
    monkeypatch.setattr(dl_megadebrid.time, "sleep", slept.append)
    client, _ = mega(tmp_path, service())
    client.MIN_INTERVAL = 0.1
    client.reachable()
    client.reachable()
    assert slept and all(0 < s <= 0.1 for s in slept)


# --- the registry and the form -------------------------------------------------

def test_build_reads_a_stored_row(tmp_path):
    client = build({"id": 3, "name": "MD", "api_token": TOKEN, "save_path": str(tmp_path)})
    assert isinstance(client, MegaDebrid) and client.configured
    assert (client.config_id, client.display_name, client.protocol) == (3, "MD", "hoster")
    assert client._config.base_url == "https://www.mega-debrid.eu/api.php"
    blank = build({"api_token": TOKEN})
    assert not blank.configured and not blank.add(LINK)
    assert blank.completed() == [] and blank.active_downloads() == []


def test_the_token_is_a_secret_field():
    spec = dl_megadebrid.CLIENT_TYPES["megadebrid"]
    assert spec["protocol"] == "hoster" and spec["default_port"] == 0
    fields = {f["name"]: f for f in spec["fields"]}
    assert fields["api_token"]["type"] == "secret"


@pytest.fixture
def registered(monkeypatch):
    """The two registration lines the lead adds to downloaders.py."""
    monkeypatch.setitem(downloaders.CLIENT_TYPES, "megadebrid",
                        dl_megadebrid.CLIENT_TYPES["megadebrid"])
    monkeypatch.setitem(downloaders.DEBRID_CLIENTS, "megadebrid", MegaDebrid)


def test_once_registered_build_client_builds_a_hoster_row(registered, tmp_path):
    client = downloaders.build_client({"type": "megadebrid", "api_token": TOKEN,
                                       "save_path": str(tmp_path), "name": "x"})
    assert isinstance(client, MegaDebrid) and client.configured
    assert client.protocol == downloaders.CLIENT_TYPES["megadebrid"]["protocol"]
    bare = downloaders.build_client({"type": "megadebrid", "host": "h", "port": 1, "name": "x"})
    assert bare is not None and not bare.configured
    stored = {"type": "megadebrid", "api_token": "real"}
    shown = downloaders.redact(dict(stored))
    assert "real" not in str(shown)
    assert downloaders.merge_secrets(shown, stored)["api_token"] == "real"
    ledgers = [cls.LEDGER for cls in downloaders.DEBRID_CLIENTS.values()]
    assert len(set(ledgers)) == len(ledgers)
