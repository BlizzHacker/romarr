"""QNAP Download Station, against answers shaped like the observed V4 API.

QNAP publishes no task API reference; the shapes below follow the three
clients cited in romarr/dl_qnap.py (Misc/Login -> {error, sid}; Task/AddUrl
-> {error}; Task/Query -> {data: [...], status, total}; an expired session is
HTTP 200 with {"error": 5, "reason": "session error"}). No network.
"""

import ast
import base64
from pathlib import Path
from urllib.parse import parse_qs

import pytest
import requests

# downloaders first: once the lead registers this module at the bottom of
# downloaders.py, importing dl_qnap on its own would be a circular import.
import romarr.downloaders as downloaders
from romarr import dl_qnap
from romarr.dl_qnap import QnapConfig, QnapDownloadStation

HASH = "a" * 40
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=Super+Metroid"
URL = "https://tracker.example/download/123.torrent"


class Reply:
    def __init__(self, body=None, status=200, headers=None):
        self._body = body
        self.status_code = status
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


class FakeNas:
    """Download Station's V4 endpoints, scripted per endpoint."""

    def __init__(self, tasks=None, *, password="hunter2", sids=("s1", "s2")):
        self.calls = []
        self.tasks = list(tasks or [])
        self.password = password
        self.sids = list(sids)
        self.valid = set()
        self.expire_next = False
        self.add_answer = {"error": 0}
        self.queries = []

    def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        endpoint = url.split("/downloadstation/V4/", 1)[1]
        form = dict(kwargs["data"])
        if endpoint == "Misc/Login":
            given = base64.b64decode(form["pass"]).decode("utf-8")
            if form["user"] != "admin" or given != self.password:
                return Reply({"error": 1, "reason": "login failed"})
            sid = self.sids.pop(0)
            self.valid = {sid}
            return Reply({"error": 0, "sid": sid, "user": "admin", "admin": 1})
        if form.get("sid") not in self.valid or self.expire_next:
            self.expire_next = False
            self.valid = set()
            return Reply({"error": 5, "reason": "session error"})
        if endpoint == "Task/AddUrl":
            return Reply(self.add_answer)
        if endpoint == "Task/Query":
            self.queries.append(form)
            start, limit = int(form.get("from", 0)), int(form.get("limit", 50))
            status = form.get("status", "all")
            pool = [t for t in self.tasks
                    if status == "all" or t.get("_filter") == status]
            page = [{k: v for k, v in t.items() if k != "_filter"}
                    for t in pool[start:start + limit]]
            return Reply({"data": page, "status": {}, "total": len(pool)})
        return Reply({"error": 8, "reason": "unknown"})


def task(name, *, job="", source="", state=100, move="Download",
         status="completed"):
    return {"hash": job, "source": source, "source_name": name, "state": state,
            "move": move, "temp": "Download", "progress": 100, "size": 10,
            "_filter": status}


def client(nas, **config):
    config.setdefault("username", "admin")
    config.setdefault("password", "hunter2")
    return QnapDownloadStation(QnapConfig(base_url="http://nas:8080", **config),
                               session=nas)


# -- login and adding -------------------------------------------------------

def test_add_logs_in_then_sends_both_folders():
    """AddUrl without both temp and move is refused, so a blank temporary
    folder sends the move folder twice."""
    nas = FakeNas([task("Super Metroid", job="job-1", source=MAGNET,
                        status="downloading", state=104)])
    c = client(nas, move_path="/Multimedia/Games/")
    assert c.add(MAGNET) is True
    login, add = nas.calls[0], nas.calls[1]
    assert login[1] == "http://nas:8080/downloadstation/V4/Misc/Login"
    assert login[2]["data"]["pass"] == base64.b64encode(b"hunter2").decode()
    assert add[1] == "http://nas:8080/downloadstation/V4/Task/AddUrl"
    assert add[2]["data"] == {"url": MAGNET, "temp": "Multimedia/Games",
                              "move": "Multimedia/Games", "sid": "s1"}
    assert all(call[2]["verify"] is True for call in nas.calls)
    assert all(call[2]["timeout"] for call in nas.calls)
    # The task it created, found again by the link it was given.
    assert c.last_job_id == "job-1"
    assert downloaders.hand_off_with_id(c, MAGNET) == (True, "job-1")


def test_a_separate_temporary_folder_is_sent_as_given():
    nas = FakeNas()
    c = client(nas, temp_path="Download/tmp", move_path="Download")
    c.add(URL)
    assert nas.calls[1][2]["data"]["temp"] == "Download/tmp"
    assert nas.calls[1][2]["data"]["move"] == "Download"


def test_a_non_ascii_password_is_encoded_as_utf8():
    nas = FakeNas(password="pässwörd")
    c = client(nas, password="pässwörd")
    assert c.reachable() is True


def test_the_task_is_found_by_its_infohash_when_the_source_differs():
    nas = FakeNas([task("Super Metroid", job=HASH.upper(), source="magnet:?other",
                        status="downloading", state=104)])
    c = client(nas)
    assert c.add(MAGNET)
    assert c.last_job_id == HASH.upper()


def test_two_matching_tasks_name_no_job():
    nas = FakeNas([task("A", job="one", source=URL, status="downloading"),
                   task("A", job="two", source=URL, status="downloading")])
    c = client(nas)
    assert c.add(URL) is True
    assert c.last_job_id == ""


def test_a_stale_session_is_renewed_once():
    nas = FakeNas()
    c = client(nas)
    assert c.reachable()
    nas.expire_next = True
    assert c.add(URL) is True
    endpoints = [call[1].rsplit("/V4/", 1)[1] for call in nas.calls]
    assert endpoints[:5] == ["Misc/Login", "Task/Query", "Task/AddUrl",
                             "Misc/Login", "Task/AddUrl"]
    assert nas.calls[4][2]["data"]["sid"] == "s2"


def test_a_session_that_stays_stale_is_not_retried_forever():
    class AlwaysStale(FakeNas):
        def post(self, url, **kwargs):
            if url.endswith("Misc/Login"):
                return super().post(url, **kwargs)
            self.calls.append(("post", url, kwargs))
            return Reply({"error": 5, "reason": "session error"})

    nas = AlwaysStale(sids=("s1", "s2", "s3"))
    c = client(nas)
    assert c.add(URL) is False
    assert len([c for c in nas.calls if c[1].endswith("Task/AddUrl")]) == 2


def test_a_refused_task_reports_the_reason_without_links():
    nas = FakeNas()
    nas.add_answer = {"error": 17, "reason": f"bad url {URL}?passkey=SECRET"}
    c = client(nas)
    assert c.add(URL) is False
    assert "SECRET" not in c.last_error
    assert "refused the task" in c.last_error
    assert c.last_job_id == ""


def test_wrong_credentials_say_so_and_never_echo_the_password():
    nas = FakeNas()
    c = client(nas, password="wrong")
    assert c.reachable() is False
    assert "username or password" in c.detail
    assert "wrong" not in c.detail
    assert c.add(URL) is False
    assert c.last_error


def test_no_username_is_not_configured():
    nas = FakeNas()
    c = client(nas, username="")
    assert c.configured is False
    assert c.add(URL) is False
    assert c.completed() == []
    assert nas.calls == []


def test_an_empty_move_folder_is_refused_before_calling():
    nas = FakeNas()
    c = client(nas, move_path="/")
    assert c.add(URL) is False
    assert nas.calls == []


# -- junk, rate limits, TLS, timeouts ---------------------------------------

class Scripted:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def test_a_web_page_instead_of_json_is_named():
    c = client(Scripted(Reply(None)))
    assert c.reachable() is False
    assert "web page" in c.detail
    assert c.completed() == []
    assert c._last_api_error is True


def test_a_404_suggests_download_station_is_missing():
    c = client(Scripted(Reply(None, status=404)))
    assert c.reachable() is False
    assert "Download Station installed" in c.detail


def test_429_backs_off_for_retry_after():
    nas = Scripted(Reply(None, status=429, headers={"Retry-After": "45"}))
    c = client(nas)
    assert c.completed() == []
    assert c.add(URL) is False
    assert len(nas.calls) == 1
    assert "wait" in c.detail


def test_an_untrusted_certificate_is_explained():
    c = client(Scripted(requests.exceptions.SSLError("self signed")))
    assert c.reachable() is False
    assert "certificate" in c.detail


def test_verify_tls_off_reaches_requests():
    nas = FakeNas()
    c = client(nas, verify_tls=False)
    c.reachable()
    assert all(call[2]["verify"] is False for call in nas.calls)


def test_timeouts_never_raise_out():
    nas = Scripted(requests.Timeout("down"))
    c = client(nas)
    assert c.reachable() is False
    assert c.add(URL) is False
    assert c.completed(timeout=1) == []
    assert c._last_api_error is True


def test_connection_errors_do_not_leak_the_password():
    c = client(Scripted(requests.ConnectionError("pass=aHVudGVyMg== refused")))
    assert c.reachable() is False
    assert "aHVudGVyMg" not in c.detail


def test_an_expired_deadline_sends_nothing():
    nas = FakeNas()
    c = client(nas)
    assert c.completed(timeout=0) == []
    assert nas.calls == []


# -- reading ---------------------------------------------------------------

def test_completed_reports_share_relative_payloads():
    nas = FakeNas([
        task("Super Metroid (USA)", job="job-1", move="Multimedia/Games"),
        task("Tetris.gb", job="job-2", move="/Download/"),
        # The filter said completed; the task itself says downloading.
        task("Still Going", job="job-3", state=104),
        task("Elsewhere", job="job-4", status="downloading", state=104),
        task("../escape", job="job-5"),
        task("Climb", job="job-6", move="Download/../etc"),
        task("", job="job-7"),
        task("No id", job=""),
    ])
    c = client(nas)
    got = c.completed(timeout=5)
    assert nas.queries[0]["status"] == "completed"
    assert got == [
        {"id": "job-1", "name": "Super Metroid (USA)",
         "save_path": "Multimedia/Games",
         "content_path": "Multimedia/Games/Super Metroid (USA)",
         "state": "complete"},
        {"id": "job-2", "name": "Tetris.gb", "save_path": "Download",
         "content_path": "Download/Tetris.gb", "state": "complete"},
        {"name": "No id", "save_path": "Download",
         "content_path": "Download/No id", "state": "complete"},
    ]
    # The task hash is Download Station's id, not a verified infohash, so it
    # is never offered as one.
    assert all("hash" not in row for row in got)
    assert c._last_api_error is False


def test_the_state_may_arrive_as_text():
    nas = FakeNas([task("Going", job="j", state="104")])
    assert client(nas).completed() == []


def test_completed_pages_through_every_task():
    nas = FakeNas([task(f"Game {i}", job=f"j{i}") for i in range(250)])
    c = client(nas)
    got = c.completed()
    assert len(got) == 250
    assert [q["from"] for q in nas.queries] == [0, 100, 200]


def test_empty_download_station_lists_nothing():
    nas = FakeNas()
    c = client(nas)
    assert c.completed() == []
    assert c._last_api_error is False
    assert c.reachable() is True
    assert c.detail == "Download Station, 0 task(s)"


def test_finished_task_matches_its_queue_row_by_job_id():
    nas = FakeNas([task("Torrent Name", job="job-1", source=URL,
                        status="downloading", state=104)])
    c = client(nas)
    assert c.add(URL)

    class Row:
        release = "Indexer Title"
        download_id = c.last_job_id
        release_id = f"btih:{HASH}"
        download_client = ""
        state = "grabbed"

    nas.tasks = [task("Torrent Name", job="job-1", source=URL)]
    finished = c.completed()
    assert downloaders.match_queue_item([Row()], finished[0]) is not None


# -- registration ----------------------------------------------------------

def filled_in():
    cfg = {"type": "qnap", "host": "h", "port": 1}
    for field in dl_qnap.CLIENT_TYPES["qnap"]["fields"]:
        if field["type"] not in ("bool", "int"):
            cfg.setdefault(field["name"], "x")
    return cfg


def test_build_makes_a_configured_routable_client():
    c = dl_qnap.build(filled_in())
    assert c.protocol == "torrent" and c.name
    assert c.configured
    assert downloaders.pick_client("torrent", [c]) is c
    assert c._config.verify_tls is True
    assert c.display_name == "x"
    assert c.romarr_path_mapping == {"remote": "x", "local": "x"}


def test_build_defaults():
    c = dl_qnap.build({"type": "qnap", "host": "nas", "username": "admin"})
    assert c._config.move_path == "Download"
    assert c._config.temp_path == ""
    assert c._config.base_url == "http://nas"


def test_schema_shape():
    spec = dl_qnap.CLIENT_TYPES["qnap"]
    assert spec["protocol"] == "torrent" and spec["default_port"] == 8080
    names = [f["name"] for f in spec["fields"]]
    assert len(names) == len(set(names))
    assert {"username", "password", "move_path", "temp_path",
            "verify_tls"} <= set(names)


def test_the_password_never_reaches_a_browser(monkeypatch):
    monkeypatch.setitem(downloaders.CLIENT_TYPES, "qnap",
                        dl_qnap.CLIENT_TYPES["qnap"])
    secrets = {f["name"] for f in dl_qnap.CLIENT_TYPES["qnap"]["fields"]
               if f["type"] == "secret"}
    assert secrets == {"password"}
    assert "SECRET" not in str(downloaders.redact(
        {"type": "qnap", "password": "SECRET"}))
    kept = downloaders.merge_secrets(
        {"type": "qnap", "password": downloaders.SECRET_PLACEHOLDER},
        {"type": "qnap", "password": "SECRET"})
    assert kept["password"] == "SECRET"


def test_module_stays_portable():
    tree = ast.parse(Path(dl_qnap.__file__).read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names}
    imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.level == 0}
    assert not imported & {"subprocess", "socket", "ctypes", "multiprocessing",
                           "fcntl", "pwd", "grp", "termios", "httpx"}


# -- the stall check ----------------------------------------------------------

def test_active_downloads_keeps_unfinished_tasks_alive():
    nas = FakeNas([task("Going", job="j1", status="downloading", state=104),
                   task("Waiting", job="j2", status="waiting", state=1)])
    rows = {r["id"]: r for r in client(nas).active_downloads()}
    assert rows["j1"]["state"] == "downloading" and rows["j1"]["worker_active"]
    assert rows["j2"]["state"] == "queuedDL" and not rows["j2"]["worker_active"]
    assert all("hash" not in row for row in rows.values())


def test_active_downloads_raises_when_the_nas_cannot_be_read():
    nas = FakeNas()
    nas.post = lambda url, **kw: (_ for _ in ()).throw(requests.ConnectionError())
    with pytest.raises(RuntimeError):
        client(nas).active_downloads()


def test_a_page_without_a_list_is_a_failed_read():
    nas = FakeNas([task(f"Game {i}", job=f"j{i}") for i in range(150)])
    real = nas.post

    def second_page_breaks(url, **kwargs):
        reply = real(url, **kwargs)
        if url.endswith("Task/Query") and kwargs["data"].get("from") == 100:
            return Reply({"data": None, "total": 150})
        return reply
    nas.post = second_page_breaks
    c = client(nas)
    assert len(c.completed()) == 100
    assert c._last_api_error is True
