"""pyLoad-ng (0.5) over its HTTP API.

Offline: answers are shaped like pyLoad's own source
(https://github.com/pyload/pyload/blob/develop/src/pyload/webui/app/blueprints/api_blueprint.py,
.../webui/app/helpers.py, .../core/api/__init__.py and
.../core/datatypes/data.py): /api/<method>, an X-API-Key header on current
builds and basic auth on older ones, reads as GETs and writes as POSTs, 401 for
bad credentials and 429 with Retry-After when the 100-calls-a-minute limit
is reached.
"""

from __future__ import annotations

import json

import pytest
import requests

import romarr.downloaders as downloaders
from romarr import dl_pyload
from romarr.dl_pyload import PyLoad, PyLoadConfig, build
from romarr.hosters import HosterRoute
from tests._dl_fakes import Reply, Router  # noqa: E402

BASE = "http://pyload.lan:8000"
KEY = "pl_" + "a" * 32


def client(handler, **cfg) -> tuple[PyLoad, Router]:
    session = Router(handler)
    if "username" not in cfg and "api_key" not in cfg:
        cfg["api_key"] = KEY
    config = PyLoadConfig(base_url=cfg.pop("base_url", BASE), **cfg)
    return PyLoad(config, session=session), session


def link(status, name="game.zip", **extra):
    return {"fid": 1, "url": "https://host/x", "name": name, "status": status, **extra}


def package(pid=5, token="0a1b2c3d", links=(), folder=None, done=0, total=100,
            name="Game"):
    full = f"{name} [romarr-{token}]"
    return {"pid": pid, "name": full,
            "folder": full if folder is None else folder,
            "sizedone": done, "sizetotal": total, "links": list(links)}


def serve(queue=(), *, live=(), version="0.5.0b3", storage="/downloads", pid=42):
    def handler(method, url, kw):
        call = url.rsplit("/api/", 1)[-1]
        if call == "get_queue_data":
            return Reply(list(queue))
        if call == "status_downloads":
            return Reply(list(live))
        if call == "get_server_version":
            return Reply(version)
        if call == "get_config_value":
            return Reply(storage)
        if call == "add_package":
            return Reply(pid)
        if call == "delete_packages":
            return Reply(True)
        return Reply(None, status=404)
    return handler


# --- configuration ------------------------------------------------------------

def test_needs_an_address_and_a_way_to_sign_in():
    assert client(serve())[0].configured
    assert client(serve(), api_key="", username="pyload")[0].configured
    assert not client(serve(), api_key="")[0].configured
    assert not client(serve(), base_url="")[0].configured


def test_build_reads_a_stored_row_and_stamps_it():
    py = build({"type": "pyload", "host": "pyload.lan", "port": 8000, "id": 9,
                "name": "pyLoad", "api_key": f" {KEY} ", "save_path": "/downloads",
                "hoster_links": False, "remote_path": "/downloads",
                "local_path": "/mnt/dl"})
    assert isinstance(py, PyLoad)
    assert py.config_id == 9 and py.display_name == "pyLoad"
    assert py._config.api_key == KEY and not py.takes_hoster_links
    assert py.romarr_path_mapping == {"remote": "/downloads", "local": "/mnt/dl"}


def test_registered_with_the_download_clients():
    spec = downloaders.CLIENT_TYPES["pyload"]
    assert spec["protocol"] == "direct" and spec["default_port"] == 8000
    py = downloaders.build_client({"type": "pyload", "host": "h", "port": 8000,
                                   "api_key": KEY})
    assert isinstance(py, PyLoad)


def test_the_api_key_is_kept_out_of_redacted_settings():
    row = {"type": "pyload", "api_key": KEY, "password": "pw"}
    shown = downloaders.redact(row)
    assert KEY not in json.dumps(shown) and "pw" not in json.dumps(shown)


# --- transport --------------------------------------------------------------------

def test_an_api_key_rides_in_its_header():
    py, session = client(serve())
    assert py.reachable()
    (call,) = session.calls
    assert call["method"] == "get"
    assert call["url"] == f"{BASE}/api/get_server_version"
    assert call["headers"] == {"X-API-Key": KEY} and "auth" not in call
    assert call["timeout"]
    assert py.detail == "pyLoad 0.5.0b3"


def test_older_builds_get_basic_auth():
    py, session = client(serve(), username="pyload", password="pyload")
    assert py.reachable()
    assert session.calls[0]["auth"] == ("pyload", "pyload")
    assert "headers" not in session.calls[0]


def test_a_refused_key_says_what_keys_look_like():
    py, _ = client(lambda m, u, kw: Reply({"error": "Invalid API key"}, status=401),
                   api_key="wrong")
    assert not py.reachable()
    assert "API key" in py.detail and "pl_" in py.detail


def test_refused_basic_auth_points_at_api_keys():
    py, _ = client(lambda m, u, kw: Reply({"error": "Unauthorized"}, status=401),
                   username="pyload", password="x")
    assert not py.reachable()
    assert "username and password" in py.detail


def test_a_web_page_is_not_the_api():
    py, _ = client(lambda m, u, kw: Reply(None, text="<html>"))
    assert not py.reachable()
    assert "web page" in py.detail


def test_rate_limit_backs_off_without_calling_again():
    limited = Reply({"error": "Rate limit exceeded", "retry_after": 30}, status=429)
    py, session = client(lambda m, u, kw: limited)
    assert not py.reachable()
    calls = len(session.calls)
    assert not py.reachable()
    assert len(session.calls) == calls and "slow down" in py.detail


def test_connection_errors_never_raise():
    def boom(m, u, kw):
        raise requests.ConnectionError("refused")
    py, _ = client(boom)
    assert not py.reachable()
    assert "could not connect" in py.detail


# --- add ----------------------------------------------------------------------------

def test_add_queues_one_marked_package_as_json_with_a_key():
    py, session = client(serve(pid=77))
    assert py.add("https://host.example/game.zip", name="Super Game (USA)")
    (call,) = session.calls
    assert call["method"] == "post" and call["url"].endswith("/api/add_package")
    body = call["json"]
    assert body["links"] == ["https://host.example/game.zip"]
    assert body["name"].startswith("Super Game (USA) [romarr-")
    assert dl_pyload._TOKEN.search(body["name"])
    assert py.last_job_id == "pyload:77"


def test_add_sends_python_literals_with_basic_auth():
    py, session = client(serve(), username="pyload", password="pyload")
    assert py.add("https://host/a%20b.zip", name="G")
    data = session.calls[0]["data"]
    # pyLoad unquotes form values once more, so % is escaped beforehand.
    assert data["links"] == '["https://host/a%2520b.zip"]'
    assert data["name"].startswith('"G [romarr-')


def test_add_refuses_what_is_not_http():
    py, session = client(serve())
    assert not py.add("magnet:?xt=urn:btih:abc")
    assert not session.calls and "http" in py.last_error


def test_add_without_a_package_id_fails():
    py, _ = client(lambda m, u, kw: Reply(True))
    assert not py.add("https://h/f.zip", name="G")
    assert "package id" in py.last_error and py.last_job_id == ""


# --- listing ----------------------------------------------------------------------------

def test_completed_lists_finished_romarr_packages_in_their_folders():
    queue = [
        package(5, "0a1b2c3d", [link(0)], done=100),
        package(6, "11111111", [link(12)], done=10),
        {"pid": 7, "name": "Mine", "folder": "Mine", "links": [link(0)]},
    ]
    py, session = client(serve(queue), save_path="/downloads")
    (row,) = py.completed()
    assert row["id"] == "pyload:5"
    assert row["content_path"] == "/downloads/Game [romarr-0a1b2c3d]"
    assert row["save_path"] == "/downloads" and row["size"] == 100
    assert not any(c["url"].endswith("get_config_value") for c in session.calls)


def test_the_download_folder_is_read_from_pyload_when_not_set():
    queue = [package(5, links=[link(0)])]
    py, session = client(serve(queue, storage="/data/dl"))
    (row,) = py.completed()
    assert row["content_path"] == "/data/dl/Game [romarr-0a1b2c3d]"
    call = next(c for c in session.calls if c["url"].endswith("get_config_value"))
    assert call["params"] == {"category": '"general"', "option": '"storage_folder"'}


def test_an_unreadable_download_folder_holds_finished_rows_as_unknown():
    queue = [package(5, links=[link(0)])]
    py, _ = client(serve(queue, storage="relative"))
    assert py.completed() == []
    assert py._last_api_error and "Download Directory" in py.detail


def test_a_one_file_package_without_a_folder_points_at_the_file():
    queue = [package(5, links=[link(0, name="game.7z")], folder="")]
    py, _ = client(serve(queue), save_path="/downloads")
    assert py.completed()[0]["content_path"] == "/downloads/game.7z"


def test_a_many_file_package_without_a_folder_is_not_guessed():
    queue = [package(5, links=[link(0, name="a"), link(0, name="b")], folder="")]
    py, _ = client(serve(queue), save_path="/downloads")
    assert py.completed() == [] and py._last_api_error


def test_running_and_waiting_packages_are_active():
    queue = [
        package(5, "aaaaaaaa", [link(12)], done=50, total=100),
        package(6, "bbbbbbbb", [link(5)]),
    ]
    live = [{"package_id": 5, "speed": 2048, "eta": 60}]
    py, _ = client(serve(queue, live=live))
    rows = {r["id"]: r for r in py.active_downloads()}
    assert rows["pyload:5"]["state"] == "downloading"
    assert rows["pyload:5"]["dlspeed"] == 2048 and rows["pyload:5"]["progress"] == 0.5
    assert rows["pyload:6"]["state"] == "queuedDL" and not rows["pyload:6"]["worker_active"]


def test_statuses_may_arrive_as_names():
    queue = [package(5, links=[link("downloading")])]
    py, _ = client(serve(queue))
    assert py.active_downloads()[0]["state"] == "downloading"


def test_offline_links_fail_the_release_and_other_failures_do_not_blame_it():
    queue = [
        package(5, "aaaaaaaa", [link(1, error="File not found")]),
        package(6, "bbbbbbbb", [link(8, statusmsg="plugin out of date")]),
    ]
    py, _ = client(serve(queue))
    rows = {r["id"]: r for r in py.failed_jobs()}
    assert rows["pyload:5"]["release_fault"] is True
    assert rows["pyload:5"]["detail"] == "File not found"
    assert rows["pyload:6"]["release_fault"] is False
    assert py.active_downloads() == []


def test_an_unreadable_queue_is_unknown_not_empty():
    py, _ = client(lambda m, u, kw: Reply({}, status=500))
    assert py.completed() == [] and py._last_api_error
    with pytest.raises(RuntimeError):
        py.active_downloads()
    assert py.progress() == {}


def test_the_expensive_queue_call_is_reused_briefly():
    py, session = client(serve([package(5, links=[link(5)])]))
    py.active_downloads()
    py.progress()
    py.failed_jobs()
    assert len([c for c in session.calls if c["url"].endswith("get_queue_data")]) == 1


# --- removal -------------------------------------------------------------------------------

def test_remove_deletes_only_a_marked_package():
    py, session = client(serve([package(5)]))
    assert py.remove_download("pyload:5")
    call = session.calls[-1]
    assert call["url"].endswith("/api/delete_packages") and call["method"] == "post"
    assert call["json"] == {"package_ids": [5]}


def test_remove_ignores_ids_that_are_not_ours():
    py, session = client(serve([package(5)]))
    assert not py.remove_download("pyload:6")
    assert not py.remove_download("pyload:abc")
    assert not py.remove_download("jdownloader:5")
    assert not any(c["url"].endswith("delete_packages") for c in session.calls)


# --- the file-host route -----------------------------------------------------------------

def test_the_file_host_route_offers_it_host_links():
    py, _ = client(serve())
    route = HosterRoute.for_clients([py])
    assert route is not None and py in route.debrid


def test_module_is_portable():
    source = open(dl_pyload.__file__, encoding="utf-8").read()
    for banned in ("import subprocess", "import socket", "import ctypes",
                   "import multiprocessing", "os.fork"):
        assert banned not in source
