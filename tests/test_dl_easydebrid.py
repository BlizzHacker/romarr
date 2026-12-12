"""EasyDebrid: a debrid service that only ever serves torrents it already holds.

Offline: every answer below is shaped like the samples in EasyDebrid's API
reference (https://easydebrid.com/apidoc/index.html). The traps are the ones
the module docstring names -- a not-cached magnet must be refused at grab
time, a finished job must not cost API calls on every sweep, and a LAN-only
Prowlarr URL must never be handed to a cloud service.
"""

from __future__ import annotations

import json
import time

import pytest
import requests

# downloaders first: the dl_ modules import from it, and the lead may import
# them from the bottom of downloaders.py.
import romarr.downloaders as downloaders
from romarr import dl_easydebrid
from romarr.dl_easydebrid import EasyDebrid, EasyDebridConfig, build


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
HASH = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=Super+Metroid+(USA)"
CDN = "https://cdn.easydebrid.test/"

ONE_FILE = [{"filename": "Super Metroid (USA).sfc",
             "directory": ["Super Metroid (USA)"], "size": 8,
             "url": CDN + "sm.sfc"}]
COLLECTION = [
    {"filename": "Game A (USA).sfc", "directory": ["Collection"], "size": 8,
     "url": CDN + "a.sfc"},
    {"filename": "Game B (USA).sfc", "directory": ["Collection"], "size": 8,
     "url": CDN + "b.sfc"},
]


def service(*, cached=True, files=ONE_FILE, user=None):
    """Answers the way the reference's samples are shaped."""
    def handler(method, url, kw):
        if url.endswith("/user/details"):
            return Reply(user if user is not None else {"id": 123123123, "paid_until": "2099-10-01"})
        if url.endswith("/link/lookup"):
            return Reply({"cached": [cached for _ in kw["json"]["urls"]]})
        if url.endswith("/link/generate"):
            return Reply({"files": files})
        if url.startswith(CDN):
            return Reply(content=url.rsplit("/", 1)[-1].encode() + ROM)
        return None
    return handler


def easy(tmp_path, handler, **kw):
    session = Router(handler)
    client = EasyDebrid(EasyDebridConfig(api_token="KEY", save_path=str(tmp_path), **kw),
                        session=session)
    return client, session


# --- handing over a release --------------------------------------------------

def test_a_cached_magnet_is_recorded_and_downloaded(tmp_path):
    client, session = easy(tmp_path, service())
    assert client.add(MAGNET, name="Super Metroid (USA)")
    assert client.last_job_id == f"easydebrid:{HASH}"
    lookup, = session.to("/link/lookup")
    assert lookup["json"] == {"urls": [MAGNET]}
    # The reference marks every user endpoint "OAuth2": the key is a bearer token.
    assert lookup["headers"] == {"Authorization": "Bearer KEY"}
    assert lookup["timeout"] > 0

    done = client.completed()
    assert [(d["name"], d["id"], d["hash"], d["state"]) for d in done] == [
        ("Super Metroid (USA)", f"easydebrid:{HASH}", HASH, "cached")]
    folder = tmp_path / f"easydebrid-{HASH}"
    assert done[0]["content_path"] == str(folder)
    assert (folder / "Super Metroid (USA).sfc").read_bytes() == b"sm.sfc" + ROM
    # The CDN download carries no API key.
    cdn_call, = [c for c in session.calls if c["url"].startswith(CDN)]
    assert "headers" not in cdn_call or "Authorization" not in (cdn_call["headers"] or {})


def test_a_torrent_that_is_not_cached_is_refused_at_grab_time(tmp_path):
    """THE EasyDebrid trap. There is no call that starts a download, so a
    magnet it has not cached would sit in the queue until the stall timeout
    retired it. Refused now, with a sentence that says why."""
    client, session = easy(tmp_path, service(cached=False))
    assert not client.add(MAGNET)
    assert "cached" in client.last_error
    assert client.last_job_id == ""
    assert not session.to("/link/generate")
    assert not (tmp_path / EasyDebrid.LEDGER).exists()


def test_only_a_magnet_is_handed_over(tmp_path):
    """A Prowlarr download URL is LAN-only and carries Prowlarr's API key: it
    must never reach a cloud service, so nothing is sent at all."""
    client, session = easy(tmp_path, service())
    assert not client.add("http://prowlarr:9696/1/download?apikey=SECRET&link=x")
    assert "magnet" in client.last_error
    assert session.calls == []
    assert EasyDebrid.magnet_only


def test_a_magnet_without_an_info_hash_is_refused(tmp_path):
    client, session = easy(tmp_path, service())
    assert not client.add("magnet:?dn=no+hash")
    assert session.calls == []


def test_a_finished_job_costs_no_api_call_on_the_next_sweep(tmp_path):
    """The base resolves every link before it looks at the disk; for a
    service that mints a URL per call that is a generate call per job per
    sweep, for ever."""
    client, session = easy(tmp_path, service())
    client.GENERATE_TTL = 0      # no memo: only the disk check can save the call
    assert client.add(MAGNET)
    assert len(client.completed()) == 1
    session.calls.clear()
    again = client.completed()
    assert [d["id"] for d in again] == [f"easydebrid:{HASH}"]
    assert session.calls == []


def test_a_job_recorded_while_generate_failed_is_fetched_by_the_sweep(tmp_path):
    state = {"generate": "down"}

    def handler(method, url, kw):
        if url.endswith("/link/generate") and state["generate"] == "down":
            return Reply(status=500, text="oops")
        return service()(method, url, kw)

    client, _ = easy(tmp_path, handler)
    assert client.add(MAGNET)                      # the lookup said cached
    assert "files" not in client._ours()[0]
    assert client.completed() == []                # still cannot generate
    state["generate"] = "up"
    done = client.completed()
    assert [d["id"] for d in done] == [f"easydebrid:{HASH}"]
    assert client._ours()[0]["files"] == [["Super Metroid (USA)/Super Metroid (USA).sfc",
                                           "Super Metroid (USA).sfc"]]


# --- one game out of a collection -------------------------------------------

def test_a_collection_selection_downloads_only_that_file(tmp_path):
    client, _ = easy(tmp_path, service(files=COLLECTION))
    assert EasyDebrid.selects_collection_files
    assert client.add_magnet_selective(MAGNET, "Collection/Game B (USA).sfc")
    job = client.last_job_id
    assert job.startswith(f"easydebrid:{HASH}:")
    done = client.completed()
    assert [d["id"] for d in done] == [job]
    folder = tmp_path / done[0]["content_path"]
    assert [p.name for p in folder.iterdir()] == ["Game B (USA).sfc"]
    assert (folder / "Game B (USA).sfc").read_bytes() == b"b.sfc" + ROM


def test_two_games_from_one_collection_are_two_jobs(tmp_path):
    client, _ = easy(tmp_path, service(files=COLLECTION))
    assert client.add_magnet_selective(MAGNET, "Collection/Game A (USA).sfc")
    first = client.last_job_id
    assert client.add_magnet_selective(MAGNET, "Collection/Game B (USA).sfc")
    second = client.last_job_id
    assert first != second
    assert sorted(d["id"] for d in client.completed()) == sorted([first, second])


def test_a_selection_the_collection_does_not_hold_is_refused(tmp_path):
    client, _ = easy(tmp_path, service(files=COLLECTION))
    assert not client.add_magnet_selective(MAGNET, "Collection/Missing (USA).sfc")
    assert "did not match" in client.last_error


def test_an_unsafe_selection_path_is_refused_before_any_call(tmp_path):
    client, session = easy(tmp_path, service(files=COLLECTION))
    assert not client.add_magnet_selective(MAGNET, "../../etc/passwd")
    assert session.calls == []


def test_a_selection_found_missing_by_the_sweep_fails_the_job(tmp_path):
    """Recorded while generate was down; once it answers and the file is not
    in the torrent, the job fails now rather than after the stall timeout."""
    state = {"generate": "down"}

    def handler(method, url, kw):
        if url.endswith("/link/generate") and state["generate"] == "down":
            return Reply(status=502, text="bad gateway")
        return service(files=COLLECTION)(method, url, kw)

    client, _ = easy(tmp_path, handler)
    assert client.add_magnet_selective(MAGNET, "Collection/Missing (USA).sfc")
    job = client.last_job_id
    state["generate"] = "up"
    assert client.completed() == []
    failed, = client.failed_jobs()
    assert failed["id"] == job
    assert failed["release_fault"] is True
    assert failed["scope"] == "collection/missing (usa).sfc"


# --- the account and the queue ------------------------------------------------

def test_reachable_reads_the_account(tmp_path):
    client, session = easy(tmp_path, service())
    assert client.reachable()
    assert session.to("/user/details")[0]["method"] == "get"
    assert client.detail == ""


def test_an_expired_subscription_is_not_reachable(tmp_path):
    """/user/details still answers for a lapsed account; the date says why
    nothing will generate."""
    client, _ = easy(tmp_path, service(user={"id": 1, "paid_until": "2020-01-31"}))
    assert not client.reachable()
    assert "2020-01-31" in client.detail


def test_a_refused_key_is_reported_not_raised(tmp_path):
    client, _ = easy(tmp_path, lambda m, u, kw: Reply({"error": "unauthorized"}, status=401))
    assert not client.reachable()
    assert "refused the API key" in client.detail
    assert not client.add(MAGNET)
    assert client._last_api_error


def test_an_html_page_is_no_answer(tmp_path):
    """A Cloudflare or error page instead of JSON is "did not answer"."""
    client, _ = easy(tmp_path, lambda m, u, kw: Reply(text="<html>busy</html>"))
    assert not client.reachable()
    assert not client.add(MAGNET)
    assert "did not answer" in client.last_error


def test_an_empty_generate_answer_records_the_job_without_files(tmp_path):
    def handler(method, url, kw):
        if url.endswith("/link/generate"):
            return Reply({"files": []})
        return service()(method, url, kw)

    client, _ = easy(tmp_path, handler)
    assert client.add(MAGNET)
    assert client.completed() == []


def test_429_is_honoured_with_retry_after(tmp_path):
    client, session = easy(tmp_path, lambda m, u, kw: Reply(status=429, headers={"Retry-After": "120"}))
    before = time.monotonic()
    assert not client.add(MAGNET)
    assert client._cooldown_until >= before + 119
    calls = len(session.calls)
    assert not client.add(MAGNET)          # inside the cool-down: nothing is sent
    assert not client.reachable()
    assert len(session.calls) == calls


def test_a_timeout_never_escapes(tmp_path):
    def handler(method, url, kw):
        raise requests.Timeout("slow")

    client, _ = easy(tmp_path, handler)
    assert not client.reachable()
    assert not client.add(MAGNET)
    assert client._last_api_error
    (tmp_path / EasyDebrid.LEDGER).write_text(json.dumps([{"id": HASH, "magnet": MAGNET}]))
    assert client.completed() == []
    # Not being able to ask is not "gone": the job stays alive for the sweep.
    assert [r["id"] for r in client.active_downloads()] == [f"easydebrid:{HASH}"]


def test_active_downloads_drops_a_job_that_left_the_cache(tmp_path):
    """Every job is "finished" by a ledger read, so without asking the cache
    a torrent EasyDebrid evicted would look alive for ever."""
    state = {"cached": True}

    def handler(method, url, kw):
        return service(cached=state["cached"])(method, url, kw)

    client, session = easy(tmp_path, handler)
    assert client.add(MAGNET)
    active = client.active_downloads()
    assert [(r["id"], r["worker_active"]) for r in active] == [(f"easydebrid:{HASH}", True)]
    state["cached"] = False
    session.calls.clear()
    assert client.active_downloads() == []
    # One batched lookup, and no link generated just to answer.
    assert [c["url"].rsplit("/", 2)[-2:] for c in session.calls] == [["link", "lookup"]]


def test_a_probe_without_fetch_reads_only_the_disk(tmp_path):
    client, session = easy(tmp_path, service())
    assert client.add(MAGNET)
    assert client.completed(fetch=False) == []
    client.completed()
    session.calls.clear()
    assert [d["id"] for d in client.completed(fetch=False)] == [f"easydebrid:{HASH}"]
    assert session.calls == []


def test_a_title_cannot_choose_a_path(tmp_path):
    client, _ = easy(tmp_path, service())
    assert client.add(MAGNET, name="../../etc/Super Metroid")
    done = client.completed()
    assert done[0]["content_path"] == str(tmp_path / f"easydebrid-{HASH}")


# --- the registry and the form -------------------------------------------------

def test_build_reads_a_stored_row(tmp_path):
    client = build({"id": 7, "name": "Cache", "api_token": "KEY",
                    "save_path": str(tmp_path), "remote_path": "/r", "local_path": "/l"})
    assert isinstance(client, EasyDebrid)
    assert client.configured and client.protocol == "torrent"
    assert (client.config_id, client.display_name, client.enabled) == (7, "Cache", True)
    assert client._config.base_url == "https://easydebrid.com/api/v1"
    assert client.romarr_path_mapping == {"remote": "/r", "local": "/l"}
    blank = build({"api_token": "KEY"})
    assert not blank.configured
    assert not blank.add(MAGNET)
    assert blank.completed() == []


def test_the_api_key_is_a_secret_field():
    spec = dl_easydebrid.CLIENT_TYPES["easydebrid"]
    assert spec["protocol"] == "torrent" and spec["default_port"] == 0
    fields = {f["name"]: f for f in spec["fields"]}
    assert fields["api_token"]["type"] == "secret"
    assert fields["save_path"]["default"] == "/downloads/easydebrid"


@pytest.fixture
def registered(monkeypatch):
    """The two registration lines the lead adds to downloaders.py."""
    monkeypatch.setitem(downloaders.CLIENT_TYPES, "easydebrid",
                        dl_easydebrid.CLIENT_TYPES["easydebrid"])
    monkeypatch.setitem(downloaders.DEBRID_CLIENTS, "easydebrid", EasyDebrid)


def test_once_registered_build_client_and_pick_client_route_to_it(registered, tmp_path):
    client = downloaders.build_client({"type": "easydebrid", "api_token": "KEY",
                                       "save_path": str(tmp_path), "name": "x"})
    assert isinstance(client, EasyDebrid) and client.configured
    assert client._config.base_url == EasyDebrid.DEFAULT_URL
    assert downloaders.pick_client("torrent", [client]) is client
    stored = {"type": "easydebrid", "api_token": "real"}
    shown = downloaders.redact(dict(stored))
    assert "real" not in str(shown)
    assert downloaders.merge_secrets(shown, stored)["api_token"] == "real"


def test_once_registered_its_ledger_is_its_own(registered):
    ledgers = [cls.LEDGER for cls in downloaders.DEBRID_CLIENTS.values()]
    assert len(set(ledgers)) == len(ledgers)
