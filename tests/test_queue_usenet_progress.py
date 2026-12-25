"""Queue progress from SABnzbd and NZBGet, and what it tells the stall check."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests

from romarr.app import ROMarr
from romarr.downloaders import NZBGet, NzbgetConfig, SabConfig, SABnzbd
from romarr.queue_progress import annotate
from romarr.store import QueueItem

GB = 1 << 30


class _SabSession:
    """SABnzbd's API over fixed queue and history slots; None is an outage."""

    def __init__(self, queue=(), history=(), **top):
        self.queue, self.history, self.top, self.timeouts = queue, history, top, []

    def get(self, _url, params, timeout):
        """Answer one API call."""
        self.timeouts.append(timeout)
        rows = {"queue": self.queue, "history": self.history}[params["mode"]]
        if rows is None:
            raise requests.ConnectionError("down")
        rows = [] if params.get("failed_only") else list(rows)
        body = {params["mode"]: {"slots": rows, "paused": False, "kbpersec": "0.00", **self.top}}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)


class _NzbgetSession:
    """NZBGet's JSON-RPC over fixed answers; a missing one is an outage."""

    def __init__(self, **answers):
        self.answers = {"history": [], "status": {}, **answers}

    def post(self, _url, json, auth, timeout):
        """Answer one RPC call."""
        if self.answers.get(json["method"]) is None:
            raise requests.ConnectionError("down")
        body = {"result": self.answers[json["method"]]}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)


def _sab(*args, **top) -> SABnzbd:
    client = SABnzbd(SabConfig(base_url="http://s", api_key="k"), session=_SabSession(*args, **top))
    client.romarr_id = "nzb"
    return client


def _nzbget(**answers) -> NZBGet:
    client = NZBGet(NzbgetConfig(base_url="http://n"), session=_NzbgetSession(**answers))
    client.romarr_id = "nzb"
    return client


def _slot(job="a", status="Downloading", mb="1000.00", left="579.60", timeleft="0:01:30") -> dict:
    """One SABnzbd queue slot."""
    return {"nzo_id": job, "filename": job, "status": status, "mb": mb, "mbleft": left,
            "timeleft": timeleft, "percentage": "42"}


def _group(job=7, status="DOWNLOADING", size=10 * GB, left=5 * GB, active=4, **more) -> dict:
    """One NZBGet group, with its sizes split in 32-bit halves."""
    return {"NZBID": job, "NZBName": "g", "Status": status, "ActiveDownloads": active,
            "FileSizeHi": size >> 32, "FileSizeLo": size & 0xFFFFFFFF,
            "RemainingSizeHi": left >> 32, "RemainingSizeLo": left & 0xFFFFFFFF, **more}


# --- SABnzbd ----------------------------------------------------------------

def test_sabnzbd_reports_the_running_job():
    """Percent comes from the sizes, which are finer than `percentage`."""
    client = _sab([_slot(), _slot("b", "Queued", left="1000.00", timeleft="1:00:00")], kbpersec="2048.0")
    jobs = client.progress()
    assert jobs["a"] == {"progress": 42.0, "eta": 90, "speed": 2097152,
                         "dl_state": "downloading", "dl_detail": ""}
    # The speed belongs to the running job, and a waiting one has no estimate.
    assert jobs["b"] == {"progress": 0.0, "eta": None, "speed": 0,
                         "dl_state": "queuedDL", "dl_detail": ""}
    assert all(0 < timeout <= 2 for timeout in client._session.timeouts)


@pytest.mark.parametrize(("timeleft", "eta"), [
    ("1:02:03", 3723), ("2:01:00:00", 176400), ("0:00:00", None), ("unknown", None), (None, None)])
def test_sabnzbd_time_left(timeleft, eta):
    """Days are a fourth field, and zero means SABnzbd has no estimate."""
    assert _sab([_slot(timeleft=timeleft)]).progress()["a"]["eta"] == eta


@pytest.mark.parametrize(("status", "paused", "state"), [
    ("Paused", False, "pausedDL"), ("Queued", True, "pausedDL"), ("Propagating", False, "queuedDL"),
    ("Fetching", False, "downloading"), ("Checking", False, "checkingDL"), ("Something new", False, "unknown")])
def test_sabnzbd_queue_states(status, paused, state):
    """A paused SABnzbd pauses the jobs waiting in it."""
    assert _sab([_slot(status=status)], paused=paused).progress()["a"]["dl_state"] == state


@pytest.mark.parametrize(("status", "state"), [
    ("Queued", "queuedPP"), ("Repairing", "unpacking"), ("Extracting", "unpacking"),
    ("Moving", "unpacking"), ("Running", "unpacking"), ("Completed", "downloaded")])
def test_sabnzbd_post_processing_is_read_from_its_history(status, state):
    """A downloaded job leaves SABnzbd's queue before it is unpacked."""
    history = [{"nzo_id": "a", "name": "a", "status": status, "action_line": "Repair: 12%"}]
    job = _sab([], history).progress()["a"]
    assert (job["progress"], job["dl_state"]) == (100.0, state)
    assert job["dl_detail"] == ("Repair: 12%" if state == "unpacking" else "")


def test_a_failed_sabnzbd_job_says_why():
    """The reason is shown without the credentials a URL in it may carry."""
    history = [{"nzo_id": "a", "status": "Failed",
                "fail_message": "URL https://i.example/get?apikey=secret failed"}]
    job = _sab([], history).progress()["a"]
    assert job["dl_state"] == "error" and "secret" not in job["dl_detail"]


# --- NZBGet -----------------------------------------------------------------

def test_nzbget_reports_the_running_job():
    """Sizes over 4GB need both halves."""
    client = _nzbget(listgroups=[_group()], status={"DownloadRateHi": 0, "DownloadRateLo": 10 << 20})
    assert client.progress() == {"7": {"progress": 50.0, "eta": 512, "speed": 10 << 20,
                                       "dl_state": "downloading", "dl_detail": ""}}


@pytest.mark.parametrize(("status", "paused", "percent", "eta"), [
    ("DOWNLOADING", 2 * GB, 50.0, 512),   # Extra par2 files wait, paused, until they are needed.
    ("PAUSED", 7 * GB, 41.7, None),       # All that is left is paused: not 100 percent.
])
def test_nzbget_leaves_out_files_it_has_paused(status, paused, percent, eta):
    """Percent and time left are about what NZBGet is going to download."""
    group = _group(status=status, size=12 * GB, left=7 * GB, active=int(status == "DOWNLOADING"),
                   PausedSizeHi=paused >> 32, PausedSizeLo=paused & 0xFFFFFFFF)
    job = _nzbget(listgroups=[group], status={"DownloadRate": 10 << 20}).progress()["7"]
    assert (job["progress"], job["eta"]) == (percent, eta)


def test_nzbget_splits_its_speed_between_running_jobs():
    """NZBGet gives one speed, and each job's number of connections."""
    client = _nzbget(listgroups=[_group(1, active=3), _group(2, active=1)], status={"DownloadRate": 4000})
    assert [job["speed"] for job in client.progress().values()] == [3000, 1000]


@pytest.mark.parametrize(("status", "paused", "state"), [
    ("QUEUED", False, "queuedDL"), ("QUEUED", True, "pausedDL"), ("PAUSED", False, "pausedDL"),
    ("PP_QUEUED", False, "queuedPP"), ("UNPACKING", False, "unpacking"), ("REPAIRING", False, "unpacking")])
def test_nzbget_states(status, paused, state):
    """Every documented stage maps to words the queue page knows."""
    client = _nzbget(listgroups=[_group(status=status, active=0)], status={"DownloadPaused": paused})
    assert client.progress()["7"]["dl_state"] == state


def test_nzbget_history_covers_the_step_before_import():
    """A finished job has left the groups and waits for ROMarr's import."""
    client = _nzbget(listgroups=[], history=[
        {"NZBID": 1, "Status": "SUCCESS/ALL"}, {"NZBID": 2, "Status": "FAILURE/PAR"}])
    assert [job["dl_state"] for job in client.progress().values()] == ["downloaded", "error"]


# --- both, in the queue and the stall check ----------------------------------

@pytest.mark.parametrize("client", [
    _sab(None, None), _sab([_slot()], None), _nzbget(listgroups=None), _sab([_slot(mb="?"), None]),
])
def test_an_outage_or_a_bad_row_is_not_progress(client):
    """Unknown stays unknown instead of becoming 0 percent."""
    assert client.progress() == {}


def test_the_queue_row_gets_the_progress_of_its_own_job():
    """Rows are matched by job id, never by title."""
    service = SimpleNamespace(clients=[_sab([_slot("SABnzbd_nzo_Xy")])], _lock=__import__("threading").RLock())
    rows = [{"state": "grabbed", "download_client": "nzb", "download_id": job, "release": "Same"}
            for job in ("SABnzbd_nzo_Xy", "SABnzbd_nzo_other")]
    annotate(service, rows)
    assert rows[0]["progress"] == 42.0
    assert "progress" not in rows[1]


def _sweep(tmp_path, client) -> QueueItem:
    """Run the stall sweep over one four-hour-old job and return its row."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    service.store.settings["stalled_timeout_minutes"] = 180
    stamp = (datetime.now(timezone.utc) - timedelta(minutes=240)).isoformat(timespec="seconds")
    row = QueueItem(game="Forza", platform="xbox360", release="Forza", indexer="NZBGeek", size=1,
                    seeders=0, state="grabbed", at=stamp, release_id="nzbgeek|forza|1",
                    download_id="7", download_client="nzb", manual=True)
    service.queue = [row]
    service.clients = [client]
    service.retire_dead_downloads()
    return row


@pytest.mark.parametrize("client", [
    _sab([_slot("7")]), _sab([_slot("7", "Queued")]), _sab([], [{"nzo_id": "7", "status": "Repairing"}]),
    _sab(None, []), _nzbget(listgroups=[_group()]), _nzbget(listgroups=[_group(status="UNPACKING")]),
    _nzbget(listgroups=None),
], ids=["sab downloading", "sab waiting", "sab repairing", "sab down",
        "nzbget downloading", "nzbget unpacking", "nzbget down"])
def test_a_long_usenet_job_is_not_stalled(tmp_path, client):
    """A large set can take hours to download and unpack."""
    assert _sweep(tmp_path, client).state == "grabbed"


@pytest.mark.parametrize("client", [
    _sab(), _sab([], [{"nzo_id": "7", "status": "Failed", "fail_message": "disk full"}]),
    _nzbget(listgroups=[]),
], ids=["sab lost it", "sab failed locally", "nzbget lost it"])
def test_a_lost_or_failed_usenet_job_still_stalls_out(tmp_path, client):
    """The stall timeout stays the fallback for jobs that are gone."""
    assert _sweep(tmp_path, client).state == "failed"


def _unblock(tmp_path, client, rows=()) -> tuple[dict, list[QueueItem]]:
    """Unblock job 7 and return the outcome and the queue."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    service.clients, service.queue = [client], list(rows)
    service.block_id("nzbgeek|forza|1", title="Forza", reason="stalled", game="Forza",
                     platform="xbox360", download_client="nzb", download_id="7")
    return service.unblock_and_recover("nzbgeek|forza|1"), service.queue


@pytest.mark.parametrize("client", [
    _sab([], [{"nzo_id": "7", "status": "Failed", "fail_message": "disk full"}]),
    _nzbget(listgroups=[], history=[{"NZBID": 7, "Status": "FAILURE/PAR"}]),
], ids=["sab", "nzbget"])
def test_unblocking_a_failed_usenet_job_searches_again(tmp_path, client):
    """A failed job does not start again by itself, so there is nothing to go back to."""
    outcome, queue = _unblock(tmp_path, client)
    assert outcome["wanted"] and not outcome["requeued"]
    assert queue == []


def test_unblocking_restores_the_failed_row_that_was_kept(tmp_path):
    """With failed rows kept in the queue, the one for this download runs again."""
    old = "2026-01-01T00:00:00+00:00"
    row = QueueItem(game="Forza", platform="xbox360", release="Forza", seeders=0, state="failed",
                    at=old, waited_at=old, detail="stalled", release_id="nzbgeek|forza|1", release_fault=True,
                    blocklisted=True, download_id="7", download_client="nzb")
    outcome, queue = _unblock(tmp_path, _sab([_slot("7")]), [row])
    assert outcome["requeued"]
    [row] = queue
    assert (row.state, row.release_fault, row.blocklisted) == ("grabbed", False, False)
    assert row.at > old and not row.waited_at


def test_unblocking_leaves_a_running_row_alone(tmp_path):
    """A row that is already active is neither changed nor doubled."""
    row = QueueItem(game="Forza", platform="xbox360", release="Forza", seeders=0, state="grabbed",
                    detail="as it was", download_id="7", download_client="nzb")
    _, queue = _unblock(tmp_path, _sab([_slot("7")]), [row])
    assert [r.detail for r in queue] == ["as it was"]


def test_unblocking_restores_only_the_matching_clients_failed_row(tmp_path):
    """A failed row on another client with the same job id is left alone."""
    other_failed = QueueItem(
        game="Halo", platform="xbox360", release="Halo", seeders=0, state="failed",
        detail="other client failed", release_id="other|halo|7", release_fault=True,
        blocklisted=True, download_id="7", download_client="other-nzb",
    )
    own_failed = QueueItem(
        game="Forza", platform="xbox360", release="Forza", seeders=0, state="failed",
        detail="stalled", release_id="nzbgeek|forza|1", release_fault=True,
        blocklisted=True, download_id="7", download_client="nzb",
    )
    outcome, queue = _unblock(tmp_path / "both", _sab([_slot("7")]), [other_failed, own_failed])
    assert outcome["requeued"]
    by_client = {r.download_client: r for r in queue}
    assert (by_client["nzb"].state, by_client["nzb"].release_fault, by_client["nzb"].blocklisted) == (
        "grabbed", False, False
    )
    assert (by_client["other-nzb"].state, by_client["other-nzb"].release_fault,
            by_client["other-nzb"].blocklisted) == ("failed", True, True)

    other_only = QueueItem(
        game="Halo", platform="xbox360", release="Halo", seeders=0, state="failed",
        detail="other client failed", release_id="other|halo|7", release_fault=True,
        blocklisted=True, download_id="7", download_client="other-nzb",
    )
    outcome2, queue2 = _unblock(tmp_path / "other", _sab([_slot("7")]), [other_only])
    assert outcome2["requeued"]
    by_client2 = {r.download_client: r for r in queue2}
    assert set(by_client2) == {"nzb", "other-nzb"}
    assert by_client2["nzb"].state == "grabbed"
    assert (by_client2["other-nzb"].state, by_client2["other-nzb"].blocklisted) == ("failed", True)
