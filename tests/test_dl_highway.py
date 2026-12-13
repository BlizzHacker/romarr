"""High-Way.me: a file-host link unlocker that signs in with the account.

Offline: answers are shaped like High-Way's own API thread
(https://high-way.me/threads/highway-api.201/) and Postman examples
(https://documenter.getpostman.com/view/5631083/RWgtTcZj): `apiV2.php?login`
with POST `user`/`pass`, `{"error": "NotLoggedIn"}` when the session ended,
and `load.php?json&link=...` whose `download` comes percent-encoded.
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
from romarr import dl_highway
from romarr.dl_highway import HighWay, HighWayConfig, build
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

    def to(self, suffix):
        return [c for c in self.calls if c["url"].endswith(suffix)]


ROM = b"ROMBYTES"
PASSWORD = "SECRET-PASSWORD-1"
LINK = "https://1fichier.com/?abcdef123456"
OTHER = "https://rapidgator.net/file/xyz/Game_B.zip.html"
SERVER = "https://srv300.high-way.test/dl/"
USER = {"loggedin": 1, "premium": 1,
        "user": {"id": 42, "premium": 1, "premium_traffic": 10 ** 12}}


def key_of(url):
    return "link:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


def unlocked(name="Super Metroid (USA).zip"):
    """A finished answer, `download` percent-encoded as in the Postman sample."""
    return Reply({"code": "0", "name": name, "link": LINK, "size": 8,
                  "download": requests.utils.quote(SERVER + name, safe="")})


def service(*, login=None, user=None, load=None):
    """Answers shaped like the documented ones; each may be overridden."""
    def handler(method, url, kw):
        if url.startswith(SERVER):
            return Reply(content=ROM)
        if url.endswith("/apiV2.php?login"):
            return login(kw) if login else Reply(USER)
        if url.endswith("/apiV2.php?user"):
            return Reply(user if user is not None else USER)
        if url.endswith("/apiV2.php?hoster"):
            return Reply({"hoster": [{"name": "1fichier.com", "active": "1"},
                                     {"name": "rapidgator.net", "active": "0"}]})
        if url.endswith("/load.php?json"):
            return load(kw) if load else unlocked()
        return None
    return handler


def highway(tmp_path, handler):
    session = Router(handler)
    client = HighWay(HighWayConfig(api_token="", save_path=str(tmp_path),
                                   username="player1", password=PASSWORD),
                     session=session)
    return client, session


# --- signing in and unlocking ---------------------------------------------------

def test_signs_in_once_and_unlocks_a_link(tmp_path):
    client, session = highway(tmp_path, service())
    assert client.add(LINK, name="Super Metroid (USA)")
    assert client.last_job_id == f"highway:{key_of(LINK)}"
    assert session.calls == []          # recorded now, unlocked by the sweep

    done = client.completed()
    assert [(d["name"], d["id"], d["state"]) for d in done] == [
        ("Super Metroid (USA)", f"highway:{key_of(LINK)}", "unlocked")]
    folder = tmp_path / f"highway-{key_of(LINK)[5:]}"
    # THE High-Way trap: `download` arrives percent-encoded; used as is, the
    # fetch fails on a URL that starts "https%3A%2F%2F".
    assert (folder / "Super Metroid (USA).zip").read_bytes() == ROM
    login, = session.to("/apiV2.php?login")
    assert login["method"] == "post"
    assert login["data"] == {"user": "player1", "pass": PASSWORD}
    load, = session.to("/load.php?json")
    assert load["params"] == {"link": LINK}
    assert load["timeout"] > 0
    # The session is kept: the account check does not sign in again.
    assert client.reachable()
    assert len(session.to("/apiV2.php?login")) == 1


def test_a_finished_file_is_not_unlocked_again(tmp_path):
    client, session = highway(tmp_path, service())
    assert client.add(LINK)
    assert len(client.completed()) == 1
    session.calls.clear()
    assert len(client.completed()) == 1
    assert session.calls == []


def test_a_plain_download_url_is_used_as_is():
    assert dl_highway._plain_url("https://srv1.high-way.me/a%20b.zip") == "https://srv1.high-way.me/a%20b.zip"
    assert dl_highway._plain_url("https%3A%2F%2Fsrv1.high-way.me%2Fa.zip") == "https://srv1.high-way.me/a.zip"
    assert dl_highway._plain_url("javascript%3Aalert(1)") == ""
    assert dl_highway._plain_url(None) == ""


def test_a_file_high_way_is_still_caching_waits_the_time_it_named(tmp_path):
    """Not failure: the job stays alive, and High-Way is not asked again
    before `retry_in_seconds` has passed."""
    client, session = highway(tmp_path, service(load=lambda kw: Reply({
        "code": "0", "cacheStatus": "d", "status": "retry", "retry_in_seconds": 120,
        "percentage_Complete": 40, "name": "x.zip"})))
    assert client.add(LINK)
    assert client.completed() == []
    assert len(session.to("/load.php?json")) == 1
    assert client.completed() == []
    assert len(session.to("/load.php?json")) == 1      # waited, not asked
    assert [r["id"] for r in client.active_downloads()] == [f"highway:{key_of(LINK)}"]
    assert client._not_before[key_of(LINK)] >= time.monotonic() + 100


def test_a_file_that_is_gone_fails_the_job_at_once(tmp_path):
    client, session = highway(tmp_path, service(load=lambda kw: Reply({"code": "9"})))
    assert client.add(LINK)
    assert client.completed() == []
    failed, = client.failed_jobs()
    assert failed["id"] == f"highway:{key_of(LINK)}"
    assert failed["release_fault"] is True and "not found" in failed["detail"]
    assert client.active_downloads() == []
    session.calls.clear()
    assert client.completed() == []
    assert session.calls == []          # a failed job is not asked about again


def test_an_unsupported_host_is_left_for_the_stall_timeout(tmp_path):
    client, _ = highway(tmp_path, service(load=lambda kw: Reply({"code": "10"})))
    assert client.add(LINK)
    assert client.completed() == []
    assert client.failed_jobs() == []
    assert client.active_downloads() == []


def test_account_codes_are_shown_and_the_job_waits(tmp_path):
    client, _ = highway(tmp_path, service(load=lambda kw: Reply({"code": "3"})))
    assert client.add(LINK)
    assert client.completed() == []
    assert "no traffic" in client.detail
    assert [r["id"] for r in client.active_downloads()] == [f"highway:{key_of(LINK)}"]


def test_an_ended_session_signs_in_again_once(tmp_path):
    state = {"loads": 0}

    def load(kw):
        state["loads"] += 1
        return Reply({"error": "NotLoggedIn"}) if state["loads"] == 1 else unlocked()

    client, session = highway(tmp_path, service(load=load))
    client.LOGIN_GAP = 0
    assert client.add(LINK)
    assert len(client.completed()) == 1
    assert len(session.to("/apiV2.php?login")) == 2
    assert len(session.to("/load.php?json")) == 2


def test_code_2_also_means_sign_in_again(tmp_path):
    state = {"loads": 0}

    def load(kw):
        state["loads"] += 1
        return Reply({"code": "2"}) if state["loads"] == 1 else unlocked()

    client, session = highway(tmp_path, service(load=load))
    client.LOGIN_GAP = 0
    assert client.add(LINK)
    assert len(client.completed()) == 1
    assert len(session.to("/apiV2.php?login")) == 2


def test_a_session_that_keeps_ending_does_not_loop(tmp_path):
    client, session = highway(tmp_path, service(load=lambda kw: Reply({"error": "NotLoggedIn"})))
    client.LOGIN_GAP = 0
    assert client.add(LINK)
    assert client.completed() == []
    assert len(session.to("/load.php?json")) == 2       # once, then once more, then stop


def test_a_wrong_password_is_not_retried_for_minutes(tmp_path, caplog):
    client, session = highway(tmp_path, service(login=lambda kw: Reply({"error": "UserOrPassInvalid"})))
    caplog.set_level(logging.DEBUG)
    assert not client.reachable()
    assert "username or password" in client.detail
    client._reach_cache = None
    assert not client.reachable()
    assert client.add(LINK) and client.completed() == []
    assert len(session.to("/apiV2.php?login")) == 1
    assert not session.to("/load.php?json")
    assert PASSWORD not in caplog.text


def test_a_bare_401_at_login_is_a_wrong_password(tmp_path):
    client, session = highway(tmp_path, service(login=lambda kw: Reply(status=401, text="no")))
    assert not client.reachable()
    assert "username or password" in client.detail


def test_an_undocumented_login_body_is_confirmed_by_the_user_call(tmp_path):
    """Only the login's failure answer is documented. Whatever a 2xx says,
    `user`'s documented `loggedin` is what decides."""
    client, _ = highway(tmp_path, service(login=lambda kw: Reply([])))
    assert client.reachable()
    client2, _ = highway(tmp_path, service(login=lambda kw: Reply([]),
                                          user={"loggedin": 0, "error": "NotLoggedIn"}))
    assert not client2.reachable()


def test_loggedin_zero_is_not_signed_in(tmp_path):
    """The flags are 1/0 numbers or strings: `0` is a no, though it is not False."""
    for flag in (0, "0"):
        client, _ = highway(tmp_path, service(user={"loggedin": flag, "user": {"id": 42}}))
        assert not client.reachable(), flag


def test_reachable_is_answered_from_memory_for_a_minute(tmp_path):
    client, session = highway(tmp_path, service())
    assert client.reachable() and client.reachable()
    assert len(session.to("/apiV2.php?user")) == 1


def test_an_account_without_premium_says_so(tmp_path):
    client, _ = highway(tmp_path, service(user={"loggedin": 1, "premium": 0,
                                                "user": {"id": 42, "premium": 0}}))
    assert client.reachable()
    assert "no premium" in client.detail


def test_the_host_list_keeps_only_active_hosts(tmp_path):
    client, _ = highway(tmp_path, service())
    assert client.supports_host("1fichier.com")
    assert client.supports_host("www.1fichier.com")
    assert not client.supports_host("rapidgator.net")
    assert not client.supports_host("example.org")


def test_the_hoster_route_hands_it_a_supported_link(tmp_path):
    client, _ = highway(tmp_path, service())
    assert downloaders.pick_client("torrent", [client]) is None
    route = downloaders.pick_client("hoster", [client])
    assert isinstance(route, HosterRoute) and client in route.debrid
    assert route.add(LINK, name="Super Metroid (USA)")
    assert route.last_job_id == f"highway:{key_of(LINK)}"
    assert not route.add(OTHER, name="Game B")      # inactive host: not taken


def test_a_magnet_is_refused(tmp_path):
    client, session = highway(tmp_path, service())
    assert not client.add("magnet:?xt=urn:btih:" + "a" * 40)
    assert "file-host links only" in client.last_error
    assert session.calls == []


# --- failures and limits ------------------------------------------------------

def test_an_html_page_is_no_answer(tmp_path):
    client, _ = highway(tmp_path, lambda m, u, kw: Reply(text="<html>Wartung</html>"))
    assert not client.reachable()
    assert client.add(LINK)
    assert client.completed() == []
    assert [r["id"] for r in client.active_downloads()] == [f"highway:{key_of(LINK)}"]


def test_a_429_is_honoured_with_retry_after(tmp_path):
    client, session = highway(tmp_path, lambda m, u, kw: Reply(status=429, headers={"Retry-After": "90"}))
    before = time.monotonic()
    assert not client.reachable()
    assert client._cooldown_until >= before + 89
    sent = len(session.calls)
    client._reach_cache = None
    client._login_after = 0.0
    assert not client.reachable()
    assert client.add(LINK) and client.completed() == []
    assert len(session.calls) == sent


def test_a_timeout_never_escapes(tmp_path):
    def handler(method, url, kw):
        raise requests.Timeout("slow")

    client, _ = highway(tmp_path, handler)
    assert not client.reachable()
    assert client.add(LINK)
    assert client.completed() == []
    assert client.supports_host("1fichier.com")    # cannot say -> do not refuse
    assert [r["id"] for r in client.active_downloads()] == [f"highway:{key_of(LINK)}"]


def test_the_per_minute_budget_is_kept_without_sleeping(tmp_path, monkeypatch):
    """Thirty link generations a minute is the documented limit. Over budget
    the call is skipped as "not now": a sleep would hold the shared thread."""
    def no_sleep(seconds):
        raise AssertionError("slept")

    monkeypatch.setattr(dl_highway.time, "sleep", no_sleep)
    names = iter(["a.zip", "b.zip", "c.zip"])
    client, session = highway(tmp_path, service(load=lambda kw: unlocked(next(names))))
    client.LINK_CALLS_PER_MINUTE = 2
    for n in range(3):
        assert client.add(f"https://1fichier.com/?file{n}")
    assert len(client.completed()) == 2
    assert len(session.to("/load.php?json")) == 2


# --- the registry and the form -------------------------------------------------

def test_build_reads_a_stored_row(tmp_path):
    client = build({"id": 9, "name": "HW", "username": "player1", "password": PASSWORD,
                    "save_path": str(tmp_path)})
    assert isinstance(client, HighWay) and client.configured
    assert (client.config_id, client.display_name, client.protocol) == (9, "HW", "hoster")
    assert client._config.base_url == "https://high-way.me"
    blank = build({"username": "player1", "save_path": str(tmp_path)})
    assert not blank.configured and not blank.add(LINK)
    assert blank.completed() == [] and blank.active_downloads() == [] and blank.failed_jobs() == []


def test_the_password_is_a_secret_field():
    spec = dl_highway.CLIENT_TYPES["highway"]
    assert spec["protocol"] == "hoster" and spec["default_port"] == 0
    fields = {f["name"]: f for f in spec["fields"]}
    assert fields["password"]["type"] == "secret"
    assert fields["username"]["type"] == "text"
    assert "api_token" not in fields


@pytest.fixture
def registered(monkeypatch):
    """The two registration lines the lead adds to downloaders.py."""
    monkeypatch.setitem(downloaders.CLIENT_TYPES, "highway", dl_highway.CLIENT_TYPES["highway"])
    monkeypatch.setitem(downloaders.DEBRID_CLIENTS, "highway", HighWay)


def test_once_registered_build_client_builds_a_hoster_row(registered, tmp_path):
    client = downloaders.build_client({"type": "highway", "username": "player1",
                                       "password": PASSWORD, "save_path": str(tmp_path),
                                       "name": "x"})
    assert isinstance(client, HighWay) and client.configured
    assert client.protocol == downloaders.CLIENT_TYPES["highway"]["protocol"]
    bare = downloaders.build_client({"type": "highway", "host": "h", "port": 1, "name": "x"})
    assert bare is not None and not bare.configured
    stored = {"type": "highway", "username": "player1", "password": "real"}
    shown = downloaders.redact(dict(stored))
    assert "real" not in str(shown) and shown["username"] == "player1"
    assert downloaders.merge_secrets(shown, stored)["password"] == "real"
    ledgers = [cls.LEDGER for cls in downloaders.DEBRID_CLIENTS.values()]
    assert len(set(ledgers)) == len(ledgers)
    inert = HighWay(downloaders.DebridConfig(api_token="t", save_path="",
                                            base_url=HighWay.DEFAULT_URL,
                                            username="u", password="p"))
    assert not inert.configured and inert.completed() == []
