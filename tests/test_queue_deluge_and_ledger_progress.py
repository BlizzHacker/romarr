"""Queue progress from Deluge, and where Direct and ROM Hub jobs stand."""

import json
import shutil
import subprocess
import threading
from types import SimpleNamespace

import pytest

from romarr import ui
from romarr.downloaders import Deluge, DelugeConfig, HubConfig, HubDownloader
from romarr.queue_progress import annotate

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
             ({"dl_state": "error", "dl_detail": "<b>"}, "Download failed: &lt;b>")]
    script = ("const esc=s=>String(s).replace(/</g,'&lt;');" + helper
              + f"console.log(JSON.stringify([...{json.dumps([c[0] for c in cases])},{{}}].map(queueDownload)))")
    out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True,
                                    encoding="utf-8", timeout=20, check=True).stdout)
    for shown, (_row, expected) in zip(out, cases):
        assert expected in shown
    assert out[-1] == ""
