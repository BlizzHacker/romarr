"""rqbit over its HTTP API, against handwritten answers shaped like librqbit's.

The fixtures follow the structs cited in romarr/dl_rqbit.py: ApiAddTorrentResponse,
TorrentListResponse / TorrentDetailsResponse, TorrentStats with LiveStats and
the ApiError body. Nothing here touches a network.
"""

import ast
from pathlib import Path

import pytest
import requests

# downloaders first: once the lead registers this module at the bottom of
# downloaders.py, importing dl_rqbit on its own would be a circular import.
import romarr.downloaders as downloaders
from romarr import dl_rqbit
from romarr.dl_rqbit import Rqbit, RqbitConfig

MULTI = "a" * 40
SINGLE = "b" * 40
GOING = "c" * 40
MAGNET = f"magnet:?xt=urn:btih:{MULTI}&dn=Super+Metroid"


class Reply:
    def __init__(self, body=None, status=200, headers=None, text=None):
        self._body = body
        self.status_code = status
        self.headers = headers or {}
        self.text = text if text is not None else ("" if body is None else "{}")

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


class FakeSession:
    """Answers through `handler(method, url, kwargs)` and records each call."""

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

    def post(self, url, **kwargs):
        return self._do("post", url, **kwargs)


def client(handler, **config):
    session = FakeSession(handler)
    return Rqbit(RqbitConfig(base_url="http://rq:3030", **config),
                 session=session), session


def added(info_hash=MULTI, folder="/downloads/Super Metroid (USA)"):
    return {"id": 0, "details": {"info_hash": info_hash, "name": "Super Metroid",
                                 "output_folder": folder, "files": []},
            "output_folder": folder, "seen_peers": []}


def stats(*, state="live", finished=True, files=2, done=100, total=100,
          mbps=0.0, secs=None, seeders=None, error=None):
    live = None
    if state == "live":
        peer_stats = {"queued": 0, "connecting": 0, "live": 3, "seen": 9,
                      "dead": 0, "not_needed": 0}
        if seeders is not None:
            peer_stats["live_seeders"] = seeders
        live = {"snapshot": {"downloaded_and_checked_bytes": done,
                             "peer_stats": peer_stats},
                "download_speed": {"mbps": mbps, "human_readable": f"{mbps} MiB/s"},
                "upload_speed": {"mbps": 0.0, "human_readable": "0 MiB/s"},
                "time_remaining": (None if secs is None else
                                   {"duration": {"secs": secs, "nanos": 0},
                                    "human_readable": f"{secs}s"})}
    return {"state": state, "file_progress": [done] * files, "error": error,
            "progress_bytes": done, "uploaded_bytes": 0, "total_bytes": total,
            "finished": finished, "live": live}


def listing(*rows):
    return {"torrents": list(rows)}


def row(info_hash, name, folder, the_stats=None, *, index=0):
    out = {"id": index, "info_hash": info_hash, "name": name,
           "output_folder": folder}
    if the_stats is not None:
        out["stats"] = the_stats
    return out


# -- adding ----------------------------------------------------------------

def test_magnet_add_sends_overwrite_and_a_folder_per_release():
    """rqbit uses an explicit output folder as-is, so a shared Save Path
    would mix every multi-file torrent's files together; and without
    `overwrite` a re-grab whose files exist is refused."""
    c, s = client(lambda m, u, k: Reply(added()), save_path="/downloads")
    assert c.add(MAGNET, name="Super Metroid (USA)") is True
    method, url, kwargs = s.calls[0]
    assert (method, url) == ("post", "http://rq:3030/torrents")
    assert kwargs["params"] == {"overwrite": "true",
                                "output_folder": "/downloads/Super Metroid (USA)"}
    assert kwargs["data"] == MAGNET.encode()
    assert kwargs["headers"]["Content-Type"] == "text/plain"
    # A magnet add waits for metadata from peers; it gets the long budget.
    assert kwargs["timeout"] >= Rqbit.MAGNET_TIMEOUT
    assert c.last_job_id == MULTI
    assert downloaders.hand_off_with_id(c, MAGNET, name="x") == (True, MULTI)


def test_without_a_save_path_rqbit_picks_the_folder():
    c, s = client(lambda m, u, k: Reply(added()))
    assert c.add("https://example.invalid/x.torrent", name="X")
    params = s.calls[0][2]["params"]
    assert params == {"overwrite": "true"}
    assert s.calls[0][2]["timeout"] == 30


def test_a_windows_save_path_is_joined_the_windows_way():
    c, s = client(lambda m, u, k: Reply(added()), save_path="D:\\Torrents")
    c.add(MAGNET, name="Chrono Trigger")
    assert s.calls[0][2]["params"]["output_folder"] == "D:\\Torrents\\Chrono Trigger"


def test_a_title_cannot_climb_out_of_the_save_path():
    c, s = client(lambda m, u, k: Reply(added()), save_path="/downloads")
    c.add(MAGNET, name="../../etc/passwd")
    assert s.calls[0][2]["params"]["output_folder"] == "/downloads/passwd"


def test_no_title_names_the_folder_after_the_infohash():
    c, s = client(lambda m, u, k: Reply(added()), save_path="/downloads")
    c.add(MAGNET)
    assert s.calls[0][2]["params"]["output_folder"] == f"/downloads/{MULTI}"


def test_a_magnet_that_timed_out_but_was_added_is_adopted():
    """rqbit may finish the add just after ROMarr stopped waiting."""
    def handler(method, url, kwargs):
        if method == "post":
            return requests.Timeout("slow swarm")
        assert url == f"http://rq:3030/torrents/{MULTI}"
        return Reply(row(MULTI, "Super Metroid", "/downloads/Super Metroid"))
    c, _ = client(handler)
    assert c.add(MAGNET) is True
    assert c.last_job_id == MULTI


def test_a_malformed_link_is_not_a_crash():
    c, s = client(lambda m, u, k: requests.Timeout("x"), save_path="/dl")
    assert c.add("magnet:?xt=urn:btih:nothex") is False
    assert c.add("http://[bad") is False
    assert s.calls[0][2]["params"]["output_folder"].startswith("/dl/romarr-")


def test_a_magnet_nobody_answered_for_is_a_clear_failure():
    def handler(method, url, kwargs):
        if method == "post":
            return requests.Timeout("no peers")
        return Reply({"error_kind": "torrent_not_found",
                      "human_readable": "torrent not found", "status": 404,
                      "status_text": "Not Found"}, status=404)
    c, _ = client(handler)
    assert c.add(MAGNET) is False
    assert c.last_job_id == ""
    assert "metadata" in c.last_error


def test_torrent_bytes_are_uploaded_as_the_body():
    c, s = client(lambda m, u, k: Reply(added(SINGLE)), save_path="/dl")
    assert c.supports_torrent_file is True
    assert c.add_torrent_file(b"d8:announce...e", name="Tetris") is True
    _, url, kwargs = s.calls[0]
    assert url == "http://rq:3030/torrents"
    assert kwargs["data"] == b"d8:announce...e"
    assert kwargs["headers"]["Content-Type"] == "application/x-bittorrent"
    assert kwargs["params"]["output_folder"] == "/dl/Tetris"
    assert c.last_job_id == SINGLE


def test_a_refusal_carries_rqbit_words_without_links():
    body = {"error_kind": "internal_error", "status": 500,
            "status_text": "Internal Server Error",
            "human_readable": "error fetching https://tracker.example/announce?passkey=SECRET"}
    c, _ = client(lambda m, u, k: Reply(body, status=500))
    assert c.add(MAGNET) is False
    assert "SECRET" not in c.last_error and "SECRET" not in c.detail
    assert "HTTP 500" in c.last_error


# -- auth, junk, rate limits, timeouts --------------------------------------

def test_basic_auth_is_sent_and_a_401_says_which_setting():
    c, s = client(lambda m, u, k: Reply(None, status=401, text="Unauthorized"),
                  username="rom", password="hunter2")
    assert c.reachable() is False
    assert s.calls[0][2]["auth"] == ("rom", "hunter2")
    assert "RQBIT_HTTP_BASIC_AUTH_USERPASS" in c.detail
    assert "hunter2" not in c.detail


def test_no_username_sends_no_auth():
    c, s = client(lambda m, u, k: Reply({"server": "rqbit", "version": "8.0.0"}))
    assert c.reachable() is True
    assert "auth" not in s.calls[0][2]
    assert c.detail == "rqbit 8.0.0"


def test_a_web_page_instead_of_json_is_named():
    c, _ = client(lambda m, u, k: Reply(None, text="<html>login</html>"))
    assert c.reachable() is False
    assert "not JSON" in c.detail
    assert c.completed() == []
    assert c._last_api_error is True


def test_429_backs_off_for_retry_after():
    c, s = client(lambda m, u, k: Reply(None, status=429,
                                        headers={"Retry-After": "120"}))
    assert c.completed() == []
    assert c.progress(deadline=None) == {}
    assert len(s.calls) == 1  # the second call never left ROMarr
    assert "wait" in c.detail


def test_timeouts_never_raise_out():
    c, _ = client(lambda m, u, k: requests.Timeout("down"))
    assert c.reachable() is False
    assert c.completed(timeout=1) == []
    assert c._last_api_error is True
    with pytest.raises(RuntimeError):  # unknown to the stall check
        c.active_downloads()
    assert c.progress(deadline=None) == {}
    assert c.remove_download(MULTI) is False
    assert c.add("https://example.invalid/x.torrent") is False


def test_connection_errors_do_not_leak_the_url():
    c, _ = client(lambda m, u, k: requests.ConnectionError(
        "http://rom:hunter2@rq:3030/ refused"))
    assert c.reachable() is False
    assert "hunter2" not in c.detail


def test_an_expired_deadline_sends_nothing():
    c, s = client(lambda m, u, k: Reply(listing()))
    assert c.completed(timeout=0) == []
    assert s.calls == []


# -- reading ---------------------------------------------------------------

def test_completed_reports_only_finished_torrents_with_their_payload():
    torrents = listing(
        row(MULTI, "Super Metroid", "/downloads/Super Metroid (USA)",
            stats(files=3)),
        row(SINGLE, "Tetris.gb", "/downloads/Tetris", stats(files=1), index=1),
        row(GOING, "Going", "/downloads/Going",
            stats(finished=False, done=10, total=100), index=2),
        # Checking its files: `finished` is not trusted until it is live.
        row("d" * 40, "Checking", "/downloads/Checking",
            stats(state="initializing"), index=3),
        row("e" * 40, "Broken", "/downloads/Broken",
            stats(state="error", error="disk full"), index=4),
        # A relative or climbing folder is not somewhere to read from.
        row("f" * 40, "Rel", "downloads/rel", stats(), index=5),
        row("0" * 40, "Up", "/downloads/../etc", stats(), index=6),
        # Without a file count the payload cannot be told from its folder.
        row("1" * 40, "Unknown", "/downloads/Unknown", stats(files=0), index=7),
        # A numeric id alone is not an identity.
        {"id": 9, "name": "No hash", "output_folder": "/downloads/x",
         "stats": stats()},
    )
    c, s = client(lambda m, u, k: Reply(torrents))
    got = c.completed(timeout=5)
    assert s.calls[0][2]["params"] == {"with_stats": "true"}
    assert got == [
        {"id": MULTI, "hash": MULTI, "name": "Super Metroid",
         "save_path": "/downloads/Super Metroid (USA)",
         "content_path": "/downloads/Super Metroid (USA)", "state": "complete"},
        {"id": SINGLE, "hash": SINGLE, "name": "Tetris.gb",
         "save_path": "/downloads/Tetris",
         "content_path": "/downloads/Tetris/Tetris.gb", "state": "complete"},
    ]
    assert c._last_api_error is False


def test_a_finished_paused_torrent_still_counts():
    c, _ = client(lambda m, u, k: Reply(listing(
        row(MULTI, "Done", "/dl/Done", stats(state="paused")))))
    assert [r["hash"] for r in c.completed()] == [MULTI]


def test_empty_rqbit_lists_nothing():
    c, _ = client(lambda m, u, k: Reply(listing()))
    assert c.completed() == []
    assert c.active_downloads() == []
    assert c.progress(deadline=None) == {}
    assert c._last_api_error is False


def test_an_old_rqbit_without_list_stats_is_asked_per_torrent():
    def handler(method, url, kwargs):
        if url.endswith("/torrents"):
            return Reply(listing(row(MULTI, "Old", "/dl/Old")))
        assert url == f"http://rq:3030/torrents/{MULTI}/stats/v1"
        return Reply(stats(files=2))
    c, _ = client(handler)
    assert [r["content_path"] for r in c.completed()] == ["/dl/Old"]


def test_a_missing_per_torrent_stat_is_an_api_error_not_an_absence():
    def handler(method, url, kwargs):
        if url.endswith("/torrents"):
            return Reply(listing(row(MULTI, "Old", "/dl/Old")))
        return requests.Timeout("slow")
    c, _ = client(handler)
    assert c.completed() == []
    assert c._last_api_error is True


def test_progress_and_stall_rows_speak_qbittorrent():
    torrents = listing(
        row(MULTI, "Going", "/dl/Going",
            stats(finished=False, done=25, total=100, mbps=1.5, secs=90,
                  seeders=2)),
        row(SINGLE, "Paused", "/dl/Paused",
            stats(state="paused", finished=False, done=10, total=100), index=1),
        row(GOING, "Seeding", "/dl/Seeding", stats(seeders=0), index=2),
    )
    c, _ = client(lambda m, u, k: Reply(torrents))
    progress = c.progress(deadline=None)
    assert progress[MULTI] == {"progress": 25.0, "eta": 90,
                               "speed": 1572864, "dl_state": "downloading"}
    assert progress[SINGLE]["dl_state"] == "pausedDL"
    assert progress[SINGLE]["eta"] is None
    assert progress[GOING]["dl_state"] == "uploading"
    active = {r["hash"]: r for r in c.active_downloads()}
    assert active[MULTI]["num_seeds"] == 2
    assert active[MULTI]["dlspeed"] == 1572864
    assert active[MULTI]["progress"] == 0.25
    assert active[SINGLE]["state"] == "pausedDL"


def test_old_rqbit_peer_count_stands_in_for_seeders():
    c, _ = client(lambda m, u, k: Reply(listing(
        row(MULTI, "Going", "/dl/Going", stats(finished=False, done=1)))))
    assert c.active_downloads()[0]["num_seeds"] == 3


def test_odd_numbers_do_not_break_progress():
    broken = stats(finished=False, done=5, total=0)
    broken["live"]["download_speed"] = {"mbps": "fast"}
    broken["live"]["time_remaining"] = {"duration": "soon"}
    c, _ = client(lambda m, u, k: Reply(listing(row(MULTI, "x", "/dl/x", broken))))
    assert c.progress(deadline=None)[MULTI] == {
        "progress": 0.0, "eta": None, "speed": 0, "dl_state": "downloading"}


# -- removing --------------------------------------------------------------

def test_remove_forgets_by_infohash_and_keeps_files():
    c, s = client(lambda m, u, k: Reply(None, text=""))
    assert c.remove_download(MULTI.upper()) is True
    assert s.calls[-1][:2] == ("post", f"http://rq:3030/torrents/{MULTI}/forget")
    assert c.remove_download(MULTI, delete_files=True) is True
    assert s.calls[-1][1] == f"http://rq:3030/torrents/{MULTI}/delete"


def test_remove_refuses_rqbit_numeric_ids():
    """rqbit reuses its numeric ids; "torrent 3" after a restart may be
    somebody else's."""
    c, s = client(lambda m, u, k: Reply({}))
    assert c.remove_download("3") is False
    assert s.calls == []


# -- registration ----------------------------------------------------------

def filled_in():
    cfg = {"type": "rqbit", "host": "h", "port": 1}
    for field in dl_rqbit.CLIENT_TYPES["rqbit"]["fields"]:
        if field["type"] not in ("bool", "int"):
            cfg.setdefault(field["name"], "x")
    return cfg


def test_build_makes_a_configured_routable_client():
    c = dl_rqbit.build(filled_in())
    assert c.protocol == "torrent" and c.name
    assert c.configured
    assert downloaders.pick_client("torrent", [c]) is c
    assert c._config.base_url == "http://h:1/x"  # url_base "x" included
    assert c.display_name == "x"
    assert c.romarr_path_mapping == {"remote": "x", "local": "x"}


def test_default_port_and_fields():
    spec = dl_rqbit.CLIENT_TYPES["rqbit"]
    assert spec["default_port"] == 3030 and spec["protocol"] == "torrent"
    names = [f["name"] for f in spec["fields"]]
    assert len(names) == len(set(names))


def test_the_password_never_reaches_a_browser(monkeypatch):
    monkeypatch.setitem(downloaders.CLIENT_TYPES, "rqbit",
                        dl_rqbit.CLIENT_TYPES["rqbit"])
    secrets = {f["name"] for f in dl_rqbit.CLIENT_TYPES["rqbit"]["fields"]
               if f["type"] == "secret"}
    assert secrets == {"password"}
    shown = downloaders.redact({"type": "rqbit", "password": "SECRET"})
    assert "SECRET" not in str(shown)
    kept = downloaders.merge_secrets(
        {"type": "rqbit", "password": downloaders.SECRET_PLACEHOLDER},
        {"type": "rqbit", "password": "SECRET"})
    assert kept["password"] == "SECRET"


def test_module_stays_portable():
    tree = ast.parse(Path(dl_rqbit.__file__).read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names}
    imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.level == 0}
    assert not imported & {"subprocess", "socket", "ctypes", "multiprocessing",
                           "fcntl", "pwd", "grp", "termios", "httpx"}
