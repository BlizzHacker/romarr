"""Tribler over its REST API, against answers shaped like its documentation.

Fixtures follow https://tribler.readthedocs.io/en/latest/restapi/downloads.html
(GET/PUT /api/downloads, DELETE /api/downloads/{infohash}) and the
DownloadStatus names. Nothing here touches a network.
"""

import ast
from pathlib import Path

import pytest
import requests

# downloaders first: once the lead registers this module at the bottom of
# downloaders.py, importing dl_tribler on its own would be a circular import.
import romarr.downloaders as downloaders
from romarr import dl_tribler
from romarr.dl_tribler import Tribler, TriblerConfig

DONE = "a" * 40
SINGLE = "b" * 40
GOING = "c" * 40
MAGNET = f"magnet:?xt=urn:btih:{DONE}&dn=Super+Metroid"
KEY = "0123456789abcdef"


class Reply:
    def __init__(self, body=None, status=200, headers=None):
        self._body = body
        self.status_code = status
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def _do(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        outcome = self.handler(method, url, kwargs)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def get(self, url, **kwargs):
        return self._do("get", url, **kwargs)

    def put(self, url, **kwargs):
        return self._do("put", url, **kwargs)

    def delete(self, url, **kwargs):
        return self._do("delete", url, **kwargs)


def client(handler, **config):
    config.setdefault("api_key", KEY)
    session = FakeSession(handler)
    return Tribler(TriblerConfig(base_url="http://tribler:8085", **config),
                   session=session), session


def download(infohash, name, *, status="SEEDING", progress=1.0,
             destination="/downloads", error="", speed=0, eta=0, seeds=0,
             code=None):
    return {"infohash": infohash, "name": name, "status": status,
            "status_code": code if code is not None else 4,
            "progress": progress, "destination": destination, "error": error,
            "speed_down": speed, "speed_up": 0, "eta": eta, "num_seeds": seeds,
            "num_peers": seeds, "size": 1024, "hops": 0, "safe_seeding": False,
            "time_added": 1700000000}


def listing(*downloads, all_loaded=True):
    return {"downloads": list(downloads),
            "checkpoints": {"all_loaded": all_loaded, "loaded": 1, "total": 2}}


# -- adding ----------------------------------------------------------------

def test_add_puts_the_link_with_the_key_in_the_header():
    c, s = client(lambda m, u, k: Reply({"infohash": DONE, "started": True}),
                  save_path="/downloads/roms")
    assert c.add(MAGNET) is True
    method, url, kwargs = s.calls[0]
    assert (method, url) == ("put", "http://tribler:8085/api/downloads")
    assert kwargs["headers"] == {"X-Api-Key": KEY}
    assert "params" not in kwargs  # never the ?apikey= form: it ends up in logs
    assert KEY not in url
    assert kwargs["json"] == {"uri": MAGNET, "destination": "/downloads/roms"}
    assert c.last_job_id == DONE
    assert downloaders.hand_off_with_id(c, MAGNET) == (True, DONE)


def test_default_hops_leave_tribler_to_decide():
    c, s = client(lambda m, u, k: Reply({"infohash": DONE, "started": True}))
    c.add(MAGNET)
    assert s.calls[0][2]["json"] == {"uri": MAGNET}


def test_anonymous_hops_always_come_with_safe_seeding():
    """Tribler refuses an anonymous download without safe seeding."""
    c, s = client(lambda m, u, k: Reply({"infohash": DONE, "started": True}),
                  anon_hops=2)
    c.add(MAGNET)
    assert s.calls[0][2]["json"] == {"uri": MAGNET, "anon_hops": 2,
                                     "safe_seeding": True}


def test_zero_hops_is_plain_bittorrent():
    c, s = client(lambda m, u, k: Reply({"infohash": DONE, "started": True}),
                  anon_hops=0)
    c.add(MAGNET)
    assert s.calls[0][2]["json"] == {"uri": MAGNET, "anon_hops": 0}


@pytest.mark.parametrize("raw, hops", [("", None), (None, None), ("0", 0),
                                       ("1", 1), ("3", 3), (2, 2),
                                       ("7", None), ("x", None)])
def test_the_hops_field_is_read_strictly(raw, hops):
    assert dl_tribler._hops(raw) == hops


def test_a_refusal_shows_tribler_words_without_links():
    body = {"error": {"handled": True,
                      "message": "could not fetch https://t.example/a?passkey=SECRET"}}
    c, _ = client(lambda m, u, k: Reply(body, status=500))
    assert c.add("https://t.example/a.torrent") is False
    assert "SECRET" not in c.last_error
    assert "HTTP 500" in c.last_error
    assert c.last_job_id == ""


def test_a_plain_string_error_is_read_too():
    c, _ = client(lambda m, u, k: Reply({"error": "uri parameter missing"},
                                        status=400))
    assert c.add(MAGNET) is False
    assert "uri parameter missing" in c.last_error


def test_no_api_key_is_not_configured_and_sends_nothing():
    c, s = client(lambda m, u, k: Reply({}), api_key="")
    assert c.configured is False
    assert c.add(MAGNET) is False
    assert c.reachable() is False
    assert s.calls == []


# -- auth, junk, rate limits, timeouts --------------------------------------

def test_a_wrong_key_says_so():
    c, _ = client(lambda m, u, k: Reply({"error": "Unauthorized access"},
                                        status=401))
    assert c.reachable() is False
    assert "API key" in c.detail
    assert KEY not in c.detail


def test_the_web_ui_page_instead_of_json_is_named():
    c, _ = client(lambda m, u, k: Reply(None))
    assert c.reachable() is False
    assert "not JSON" in c.detail
    assert c.completed() == []
    assert c._last_api_error is True


def test_429_backs_off_for_retry_after():
    c, s = client(lambda m, u, k: Reply(None, status=429,
                                        headers={"Retry-After": "60"}))
    assert c.completed() == []
    # A failed read is "unknown" to the stall check, never "gone".
    with pytest.raises(RuntimeError):
        c.active_downloads()
    assert len(s.calls) == 1
    assert "wait" in c.detail


def test_timeouts_never_raise_out():
    c, _ = client(lambda m, u, k: requests.Timeout("down"))
    assert c.reachable() is False
    assert c.add(MAGNET) is False
    assert c.completed(timeout=1) == []
    assert c._last_api_error is True
    assert c.progress(deadline=None) == {}
    with pytest.raises(RuntimeError):  # unknown to the stall check
        c.active_downloads()
    assert c.remove_download(DONE) is False


def test_an_expired_deadline_sends_nothing():
    c, s = client(lambda m, u, k: Reply(listing()))
    assert c.completed(timeout=0) == []
    assert s.calls == []


def test_reachable_reports_the_count_and_loading():
    c, _ = client(lambda m, u, k: Reply(listing(download(DONE, "x"),
                                                all_loaded=False)))
    assert c.reachable() is True
    assert c.detail == "Tribler, 1 download(s), still loading (1 of 2)"


# -- reading ---------------------------------------------------------------

def test_completed_reports_finished_settled_downloads():
    downloads = listing(
        download(DONE, "Super Metroid (USA)", destination="/downloads/roms"),
        download(SINGLE, "Tetris.gb", status="STOPPED",
                 destination="D:\\Torrents"),
        download(GOING, "Going", status="DOWNLOADING", progress=0.5),
        # Being moved to the completed folder: in neither place for certain.
        download("d" * 40, "Moving", status="MOVING"),
        download("e" * 40, "Broken", status="STOPPED_ON_ERROR",
                 error="disk full"),
        download("f" * 40, "Relative", destination="downloads"),
        download("0" * 40, "../escape", destination="/downloads"),
        {"infohash": "not-a-hash", "name": "x", "status": "SEEDING",
         "progress": 1.0, "destination": "/downloads"},
    )
    c, s = client(lambda m, u, k: Reply(downloads))
    got = c.completed(timeout=5)
    assert s.calls[0][1] == "http://tribler:8085/api/downloads"
    assert got == [
        {"id": DONE, "hash": DONE, "name": "Super Metroid (USA)",
         "save_path": "/downloads/roms",
         "content_path": "/downloads/roms/Super Metroid (USA)",
         "state": "complete"},
        {"id": SINGLE, "hash": SINGLE, "name": "Tetris.gb",
         "save_path": "D:\\Torrents", "content_path": "D:\\Torrents\\Tetris.gb",
         "state": "complete"},
    ]
    assert c._last_api_error is False


def test_tribler_7_status_names_and_bare_codes_are_understood():
    downloads = listing(
        download(DONE, "Old", status="DLSTATUS_SEEDING"),
        download(SINGLE, "Code only", status="", code=5),
        # An unknown code with no name is not guessed at.
        download(GOING, "Unknown", status="", code=42),
    )
    c, _ = client(lambda m, u, k: Reply(downloads))
    assert [r["hash"] for r in c.completed()] == [DONE, SINGLE]


def test_a_list_while_loading_is_not_proof_of_absence():
    c, _ = client(lambda m, u, k: Reply(listing(all_loaded=False)))
    assert c.completed() == []
    assert c._last_api_error is True


def test_empty_tribler_lists_nothing():
    c, _ = client(lambda m, u, k: Reply(listing()))
    assert c.completed() == []
    assert c.progress(deadline=None) == {}
    assert c.active_downloads() == []
    assert c._last_api_error is False


def test_progress_and_stall_rows_speak_qbittorrent():
    downloads = listing(
        download(GOING, "Going", status="DOWNLOADING", progress=0.42,
                 speed=2048, eta=300, seeds=4),
        download(SINGLE, "Circuits", status="EXIT_NODES", progress=0.0),
        download(DONE, "Stopped", status="STOPPED", progress=0.3),
        download("d" * 40, "Hashing", status="HASHCHECKING", progress=0.9),
        download("e" * 40, "Meta", status="METADATA", progress=0.0),
    )
    c, _ = client(lambda m, u, k: Reply(downloads))
    progress = c.progress(deadline=None)
    assert progress[GOING] == {"progress": 42.0, "eta": 300, "speed": 2048,
                               "dl_state": "downloading"}
    assert progress[SINGLE]["dl_state"] == "stalledDL"
    assert progress[DONE]["dl_state"] == "pausedDL"
    assert progress["d" * 40]["dl_state"] == "checkingDL"
    active = {r["hash"]: r for r in c.active_downloads()}
    assert active[GOING]["num_seeds"] == 4
    assert active[GOING]["dlspeed"] == 2048
    assert active[GOING]["progress"] == 0.42
    assert active["e" * 40]["state"] == "metaDL"


def test_junk_numbers_do_not_break_progress():
    odd = download(GOING, "Odd", status="DOWNLOADING", progress="half",
                   speed=float("nan"), eta=-1, seeds=None)
    c, _ = client(lambda m, u, k: Reply(listing(odd)))
    assert c.progress(deadline=None)[GOING] == {
        "progress": 0.0, "eta": None, "speed": 0, "dl_state": "downloading"}


# -- removing --------------------------------------------------------------

def test_remove_always_says_whether_to_remove_data():
    """Tribler refuses a delete that leaves remove_data out."""
    c, s = client(lambda m, u, k: Reply({"removed": True, "infohash": DONE}))
    assert c.remove_download(DONE.upper()) is True
    method, url, kwargs = s.calls[-1]
    assert (method, url) == ("delete", f"http://tribler:8085/api/downloads/{DONE}")
    assert kwargs["json"] == {"remove_data": False}
    assert kwargs["headers"] == {"X-Api-Key": KEY}
    c.remove_download(DONE, delete_files=True)
    assert s.calls[-1][2]["json"] == {"remove_data": True}


def test_remove_needs_an_infohash():
    c, s = client(lambda m, u, k: Reply({"removed": True}))
    assert c.remove_download("tribler:7") is False
    assert s.calls == []


def test_a_delete_tribler_did_not_confirm_is_not_a_success():
    c, _ = client(lambda m, u, k: Reply({"error": "this download does not exist"},
                                        status=404))
    assert c.remove_download(DONE) is False


# -- registration ----------------------------------------------------------

def filled_in():
    cfg = {"type": "tribler", "host": "h", "port": 1}
    for field in dl_tribler.CLIENT_TYPES["tribler"]["fields"]:
        if field["type"] not in ("bool", "int"):
            cfg.setdefault(field["name"], "x")
    return cfg


def test_build_makes_a_configured_routable_client():
    c = dl_tribler.build(filled_in())
    assert c.protocol == "torrent" and c.name
    assert c.configured
    assert downloaders.pick_client("torrent", [c]) is c
    assert c._config.anon_hops is None  # "x" is no hop count
    assert c.display_name == "x"
    assert c.romarr_path_mapping == {"remote": "x", "local": "x"}


def test_build_reads_the_hop_choice():
    c = dl_tribler.build({**filled_in(), "anon_hops": "1"})
    assert c._config.anon_hops == 1


def test_schema_shape():
    spec = dl_tribler.CLIENT_TYPES["tribler"]
    assert spec["protocol"] == "torrent" and spec["default_port"] == 8085
    fields = {f["name"]: f for f in spec["fields"]}
    assert fields["anon_hops"]["default"] == ""
    assert fields["anon_hops"]["options"][0] == ("", "Tribler's default")
    names = [f["name"] for f in spec["fields"]]
    assert len(names) == len(set(names))


def test_the_api_key_never_reaches_a_browser(monkeypatch):
    monkeypatch.setitem(downloaders.CLIENT_TYPES, "tribler",
                        dl_tribler.CLIENT_TYPES["tribler"])
    secrets = {f["name"] for f in dl_tribler.CLIENT_TYPES["tribler"]["fields"]
               if f["type"] == "secret"}
    assert secrets == {"api_key"}
    assert "SECRET" not in str(downloaders.redact(
        {"type": "tribler", "api_key": "SECRET"}))
    kept = downloaders.merge_secrets(
        {"type": "tribler", "api_key": downloaders.SECRET_PLACEHOLDER},
        {"type": "tribler", "api_key": "SECRET"})
    assert kept["api_key"] == "SECRET"


def test_module_stays_portable():
    tree = ast.parse(Path(dl_tribler.__file__).read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names}
    imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.level == 0}
    assert not imported & {"subprocess", "socket", "ctypes", "multiprocessing",
                           "fcntl", "pwd", "grp", "termios", "httpx"}
