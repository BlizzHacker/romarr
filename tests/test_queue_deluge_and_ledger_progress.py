"""Queue progress from Deluge, and where Direct and ROM Hub jobs stand."""

import json
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
import requests

from romarr import downloaders, ui
from romarr.app import QueueItem, ROMarr
from romarr.downloaders import Deluge, DelugeConfig, HubConfig, HubDownloader, _without_url_secrets
from romarr.queue_progress import annotate
from romarr.store import SeerrRequest, now_iso

A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


class FakeDeluge:
    """A WebUI session that wants a login before it answers."""

    def __init__(self, torrents, password="pw"):
        self.torrents, self.password = torrents, password
        self.signed_in, self.methods = False, []

    def post(self, _url, data, headers, timeout):
        """Answer one JSON-RPC call."""
        assert timeout <= 2
        call = json.loads(data)
        self.methods.append(call["method"])
        result = None
        if call["method"] == "auth.login":
            result = self.signed_in = call["params"] == [self.password]
        elif self.signed_in:
            result = {"web.connected": True, "core.get_torrents_status": self.torrents}.get(call["method"])
        return SimpleNamespace(json=lambda: {"result": result, "error": None})


def deluge(session):
    """A Deluge client on that session, as the service configures it."""
    client = Deluge(DelugeConfig(base_url="http://d:8112", password="pw"), session=session)
    client.romarr_id = "deluge"
    return client


def test_deluge_reports_progress_and_signs_in_once():
    session = FakeDeluge({
        A.upper(): {"state": "Downloading", "progress": 42.04, "eta": 90, "download_payload_rate": 2048, "label": "romarr"},
        B: {"state": "Queued", "progress": 0, "eta": 0, "download_payload_rate": 0, "label": ""},
        C: {"state": "Downloading", "progress": 5, "eta": 1, "download_payload_rate": 1, "label": "sonarr"},
        D: {"state": "Error", "progress": 7, "eta": 0, "download_payload_rate": 0,
            "message": "tracker https://t.example/announce?passkey=secret said no"},
        "e" * 40: {"state": "Downloading", "progress": "NaN"}, "f" * 40: None,
    })
    client = deluge(session)
    data = client.progress()
    assert data[A] == {"progress": 42.0, "eta": 90, "speed": 2048, "dl_state": "downloading", "dl_detail": ""}
    assert (data[B]["eta"], data[B]["dl_state"]) == (None, "queuedDL")
    assert data[D]["dl_state"] == "error" and "secret" not in data[D]["dl_detail"]
    assert set(data) == {A, B, D}
    client.progress()
    assert session.methods.count("auth.login") == 1


def test_deluge_with_a_wrong_password_reports_nothing():
    assert deluge(FakeDeluge({A: {"progress": 1}}, password="other")).progress() == {}


def test_signing_in_to_deluge_shares_the_queues_deadline(monkeypatch):
    """Each call gets only the time the ones before it left."""
    now, given = [100.0], []
    monkeypatch.setattr(downloaders, "time", SimpleNamespace(monotonic=lambda: now[0]))
    session = FakeDeluge({A: {"progress": 1}})
    answer = session.post

    def slow(url, data, headers, timeout):
        """Take 0.8 seconds over every call."""
        given.append(round(timeout, 1))
        now[0] += 0.8
        return answer(url, data, headers, timeout)

    session.post = slow
    with pytest.raises(requests.Timeout):
        deluge(session).progress(deadline=102.0)
    assert given == [2.0, 1.2, 0.4]


@pytest.mark.parametrize("text, left", [
    ("HTTPConnectionPool(host='h', port=1): Max retries exceeded with url: /file?apikey=SECRET (Caused by X)",
     "HTTPConnectionPool(host='h', port=1): Max retries exceeded with url: /file (Caused by X)"),
    ("404 for url: https://u:SECRET@h.example/a/b?token=SECRET&x=1", "404 for url: https://h.example/a/b"),
    ("refused '/dl?SECRET'", "refused '/dl'"),
    ("request?url=/file?apikey=SECRET", "request?url=/file"),
    ("a?b/file?SECRET", "a?b/file"),
    ("404 for url: https://h.example/a?token='SECRET'", "404 for url: https://h.example/a'"),
    ("404 for url: https://h.example/a?token=x'SECRET&y=1", "404 for url: https://h.example/a"),
    ("404 for url: https://u:x'SECRET@h.example/a", "404 for url: https://h.example/a"),
    ('refused "/dl?SECRET"', 'refused "/dl"'),
    ("Is the disk full? Check it", "Is the disk full? Check it"),
])
def test_a_failure_shows_no_url_secrets(text, left):
    assert _without_url_secrets(text) == left


def test_a_long_path_does_not_slow_the_redaction():
    text = "with url: /file" + "/" * 200_000
    started = time.monotonic()
    assert _without_url_secrets(text) == text
    assert time.monotonic() - started < 2


def hub_client(tmp_path, *jobs):
    """A ROM Hub client whose ledger holds `jobs`."""
    client = HubDownloader(HubConfig(save_path=str(tmp_path)))
    client.romarr_id = "hub"
    client._write([{"id": f"{tmp_path.name}-{n}", **job} for n, job in enumerate(jobs)])
    return client


def test_a_hub_job_says_waiting_downloading_downloaded_or_failed(tmp_path):
    client = hub_client(
        tmp_path, {"name": "Now", "state": "pending"}, {"name": "Later", "state": "pending"},
        {"name": "Here", "state": "done"},
        {"name": "Broken", "state": "failed", "detail": "GET https://u:p@x.example/f?token=secret failed"},
        {"name": "Again", "state": "failed", "detail": "old"}, {"name": "Again", "state": "pending"})
    client._config.max_active = 2
    seen = []

    def fetch(job):
        seen.append({k: v["dl_state"] for k, v in client.progress().items()})
        job.update(state="failed", detail="no")

    client._run = fetch
    client.completed()
    assert seen[0] == {"Now": "downloading", "Later": "queuedDL", "Here": "downloaded",
                       "Broken": "error", "Again": "queuedDL"}
    assert seen[1]["Later"] == "downloading"
    assert client.progress()["Broken"]["dl_detail"] == "GET https://x.example/f failed"


def test_rows_get_only_their_own_jobs_status(tmp_path):
    client = hub_client(tmp_path, {"name": "One", "state": "failed", "detail": "Downloads are disabled"},
                        {"name": "Twice", "state": "pending"})

    def row(release, client_id="hub", state="grabbed"):
        return {"state": state, "download_client": client_id, "download_id": "", "release": release}

    service = SimpleNamespace(_lock=threading.RLock(), clients=[client])
    rows = annotate(service, [row("One"), row("One", "other"), row("one"), row("Twice"), row("Twice"),
                              row("One", state="imported")])
    assert [r.get("dl_state") for r in rows] == ["error", None, None, None, None, None]
    assert rows[0]["dl_detail"] == "Downloads are disabled" and "progress" not in rows[0]


def test_the_page_words_each_status():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to draw the row")
    helper = ui.JS[ui.JS.index("function queueDownload("):ui.JS.index("RENDER.queue=async()=>{")]
    cases = [({"progress": 42, "eta": 90, "speed": 1048576, "dl_state": "downloading"}, "42.0% · 2 min left · 1.0 MB/s"),
             ({"progress": 3, "eta": None, "speed": 0, "dl_state": "stalledDL"}, "3.0% · ETA unknown · 0.0 MB/s"),
             ({"progress": 0, "eta": None, "speed": 0, "dl_state": "queuedDL"}, "0.0% · Waiting to start"),
             ({"dl_state": "downloading"}, ">Downloading<"),
             ({"progress": 100, "eta": None, "speed": 0, "dl_state": "unpacking", "dl_detail": "Repair: 12%"},
              "100.0% · Checking and unpacking: Repair: 12%"),
             ({"progress": 100, "eta": None, "speed": 0, "dl_state": "queuedPP"},
              "100.0% · Downloaded, waiting to be unpacked"),
             ({"dl_state": "error", "dl_detail": "<b>"}, "Download failed: &lt;b>")]
    script = ("const esc=s=>String(s).replace(/</g,'&lt;');" + helper
              + f"console.log(JSON.stringify([...{json.dumps([c[0] for c in cases])},{{}}].map(queueDownload)))")
    out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True,
                                    encoding="utf-8", timeout=20, check=True).stdout)
    for shown, (_row, expected) in zip(out, cases):
        assert expected in shown
    assert out[-1] == ""


@pytest.fixture
def service(tmp_path):
    """A ROMarr with one ROM Hub client whose ledger the test fills."""
    s = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    s.clients = [hub_client(tmp_path)]
    yield s
    s.close()


def grabbed(release, **extra):
    """A row handed to that client."""
    return QueueItem(release, "snes", release, 0, "grabbed", download_client="hub", **extra)


def test_a_failed_job_fails_its_row_so_it_can_be_retried(service):
    now = now_iso()
    service.clients[0]._write([
        {"id": "f1", "name": "Bad", "state": "failed", "detail": "Downloads are disabled", "at": now},
        {"id": "f2", "name": "Picked", "state": "failed", "detail": "gone", "at": now},
        {"id": "f3", "name": "Old", "state": "failed", "detail": "x", "at": "2020-01-01T00:00:00+00:00"},
        {"id": "f4", "name": "Twice", "state": "failed", "detail": "x", "at": now}])
    service.queue = [grabbed("Bad"), grabbed("Picked", manual=True), grabbed("Old"),
                     grabbed("Twice"), grabbed("Twice"), grabbed("Unknown")]
    service.import_finished(retry_failed=False)
    assert [(q.release, q.state) for q in service.queue] == [
        ("Bad", "failed"), ("Picked", "failed"), ("Old", "grabbed"),
        ("Twice", "grabbed"), ("Twice", "grabbed"), ("Unknown", "grabbed")]
    bad = service.queue[0]
    assert bad.detail == "Downloads are disabled" and not bad.release_fault
    assert [(w.game, w.attempts) for w in service.store.wanted] == [("Bad", 1)]
    assert not service.store.list_items("blocklist")
    service.import_finished(retry_failed=False)
    assert service.store.wanted[0].attempts == 1, "one failure is counted once"


def test_an_outside_request_hears_that_its_download_failed(service):
    service.store.put_seerr_request(SeerrRequest(
        external_request_id="r1", platform="snes", game="Bad", status="downloading"))
    service.clients[0]._write([{"id": "g1", "name": "Bad", "state": "failed", "detail": "gone",
                                "at": now_iso()}])
    service.queue = [grabbed("Bad", external_request_id="r1")]
    service.import_finished(retry_failed=False)
    request = service.store.get_seerr_request("r1")
    assert (request.status, request.error) == ("failed", "gone")


def test_a_row_and_its_request_fail_in_one_save(service, monkeypatch):
    """A restart between two saves would leave the peer waiting on a failed row."""
    service.store.put_seerr_request(SeerrRequest(
        external_request_id="r1", platform="snes", game="Bad", status="downloading"))
    service.clients[0]._write([{"id": "h1", "name": "Bad", "state": "failed", "detail": "gone",
                                "at": now_iso()}])
    service.queue = [grabbed("Bad", external_request_id="r1")]
    saved, save = [], service.store.save

    def watch(**options):
        """Note what every save writes."""
        saved.append((service.queue[0].state, service.store.get_seerr_request("r1").status))
        return save(**options)

    monkeypatch.setattr(service.store, "save", watch)
    assert service._fail_dead_ledger_rows() == 1
    assert ("failed", "failed") in saved and ("failed", "downloading") not in saved


def test_a_failure_is_not_put_on_a_grab_made_after_the_list_was_read(service, monkeypatch):
    """The same release grabbed again meanwhile has its own job, still pending."""
    client = service.clients[0]
    client._write([{"id": "i1", "name": "Bad", "state": "failed", "detail": "gone", "at": now_iso()}])
    report = client.failed_titles

    def then_grab():
        """Answer, and let a new grab land before the queue is looked at."""
        answer = report()
        service.queue = [grabbed("Bad")]
        return answer

    monkeypatch.setattr(client, "failed_titles", then_grab)
    assert service._fail_dead_ledger_rows() == 0
    assert service.queue[0].state == "grabbed"
