"""Gopeed over its REST API.

Offline: answers are shaped like Gopeed's OpenAPI specification
(https://gopeed.com/openapi.json): `{code, msg, data}` envelopes, the
`X-Api-Token` header, and Task objects with `meta.req.labels`,
`meta.opts.path`, `status` and `progress`.
"""

from __future__ import annotations

import pytest

import romarr.downloaders as downloaders
from romarr import dl_gopeed
from romarr.dl_gopeed import Gopeed, GopeedConfig, build
from romarr.hosters import HosterRoute
from tests._dl_fakes import Reply, Router  # noqa: E402

BASE = "http://gopeed.lan:9999"
ROOT = "/downloads/romarr"


def ok(data):
    return Reply({"code": 0, "msg": "", "data": data})


def task(tid="t1", token="0a1b2c3d", status="running", size=100, downloaded=0,
         speed=0, path=None, name="game.zip"):
    labels = {"romarr": token} if token else {}
    return {"id": tid, "name": name, "status": status, "size": size,
            "progress": {"used": 1, "speed": speed, "downloaded": downloaded,
                         "uploadSpeed": 0, "uploaded": 0},
            "meta": {"req": {"url": "https://h/game.zip", "labels": labels},
                     "opts": {"name": "", "path": path or f"{ROOT}/Game [romarr-{token}]"},
                     "res": {"name": name, "size": size, "files": []}}}


def serve(tasks=(), *, created="new-task"):
    def handler(method, url, kw):
        path = url[len(BASE):]
        if path == "/api/v1/info":
            return ok({"version": "1.6.10", "runtime": "go"})
        if path == "/api/v1/tasks" and method == "get":
            return ok(list(tasks))
        if path == "/api/v1/tasks" and method == "post":
            return ok(created)
        if path.startswith("/api/v1/tasks/"):
            return ok(None)
        return Reply({}, status=404)
    return handler


class Session(Router):
    def delete(self, url, **kw):
        return self._do("delete", url, **kw)


def client(handler, **cfg) -> tuple[Gopeed, Session]:
    session = Session(handler)
    config = GopeedConfig(base_url=cfg.pop("base_url", BASE),
                          save_path=cfg.pop("save_path", ROOT), **cfg)
    return Gopeed(config, session=session), session


# --- configuration ------------------------------------------------------------

def test_needs_an_address_and_a_download_root():
    assert client(serve())[0].configured
    assert not client(serve(), save_path="")[0].configured
    assert not client(serve(), base_url="")[0].configured


def test_build_and_registration():
    gp = build({"type": "gopeed", "host": "gopeed.lan", "port": 9999, "id": 3,
                "api_token": " tok ", "save_path": "/dl"})
    assert isinstance(gp, Gopeed) and gp.config_id == 3
    assert gp._config.api_token == "tok" and not gp.takes_hoster_links
    spec = downloaders.CLIENT_TYPES["gopeed"]
    assert spec["protocol"] == "direct" and spec["default_port"] == 9999
    assert isinstance(downloaders.build_client({"type": "gopeed", "host": "h",
                                                "port": 9999, "save_path": "/d"}), Gopeed)


def test_the_token_is_kept_out_of_redacted_settings():
    shown = downloaders.redact({"type": "gopeed", "api_token": "s3cret"})
    assert "s3cret" not in str(shown)


# --- transport ------------------------------------------------------------------

def test_reachable_sends_the_token_and_reports_the_version():
    gp, session = client(serve(), api_token="tok")
    assert gp.reachable()
    (call,) = session.calls
    assert call["url"] == f"{BASE}/api/v1/info"
    assert call["headers"] == {"X-Api-Token": "tok"} and call["timeout"]
    assert gp.detail == "Gopeed 1.6.10"


def test_no_token_sends_no_header():
    gp, session = client(serve())
    gp.reachable()
    assert "headers" not in session.calls[0]


def test_reachable_says_how_to_turn_the_api_on():
    gp, _ = client(lambda m, u, kw: Reply(None, text="<html>"))
    assert not gp.reachable()
    assert "Communication Protocol" in gp.detail


def test_a_refusal_carries_gopeeds_message_without_links():
    gp, _ = client(lambda m, u, kw: Reply({"code": 1001, "msg": "bad https://x/y?k=1",
                                           "data": None}))
    assert not gp.reachable()
    assert "refused: bad <link>" in gp.detail


def test_rate_limit_backs_off():
    gp, session = client(lambda m, u, kw: Reply({}, status=429, headers={"Retry-After": "30"}))
    assert not gp.reachable()
    assert not gp.reachable()
    assert len(session.calls) == 1


# --- add --------------------------------------------------------------------------

def test_add_creates_a_labelled_task_in_its_own_folder():
    gp, session = client(serve(created="abc123"))
    assert gp.add("https://host/game.zip", name="Super Game (USA)")
    (call,) = session.calls
    assert call["method"] == "post" and call["url"] == f"{BASE}/api/v1/tasks"
    body = call["json"]
    token = body["req"]["labels"]["romarr"]
    assert body["req"]["url"] == "https://host/game.zip"
    assert body["opts"]["path"] == f"{ROOT}/Super Game (USA) [romarr-{token}]"
    assert gp.last_job_id == "gopeed:abc123"


def test_add_refuses_what_is_not_http_and_answers_without_an_id():
    gp, session = client(serve(created=""))
    assert not gp.add("magnet:?xt=urn:btih:abc")
    assert not session.calls
    assert not gp.add("https://h/f.zip", name="G")
    assert "task id" in gp.last_error


# --- listing -------------------------------------------------------------------------

def test_completed_lists_finished_romarr_tasks_only():
    tasks = [task("t1", status="done", downloaded=100),
             task("t2", "11111111", status="running"),
             task("mine", token="", status="done")]
    gp, _ = client(serve(tasks))
    (row,) = gp.completed()
    assert row["id"] == "gopeed:t1" and row["size"] == 100
    assert row["content_path"] == f"{ROOT}/Game [romarr-0a1b2c3d]"


def test_a_relative_folder_is_never_handed_on():
    gp, _ = client(serve([task(status="done", path="relative/x")]))
    assert gp.completed() == [] and gp._last_api_error


def test_active_states_and_progress():
    tasks = [task("a", "aaaaaaaa", "running", 100, 25, 5),
             task("b", "bbbbbbbb", "pause"), task("c", "cccccccc", "wait")]
    gp, _ = client(serve(tasks))
    rows = {r["id"]: r for r in gp.active_downloads()}
    assert rows["gopeed:a"]["state"] == "downloading" and rows["gopeed:a"]["eta"] == 15
    assert rows["gopeed:b"]["state"] == "pausedDL"
    assert rows["gopeed:c"]["state"] == "queuedDL"
    assert gp.progress()["gopeed:a"]["progress"] == 25.0


def test_errors_are_reported_without_blaming_the_release():
    gp, _ = client(serve([task(status="error")]))
    (row,) = gp.failed_jobs()
    assert row["release_fault"] is False and gp.active_downloads() == []


def test_an_unreadable_list_is_unknown_not_empty():
    gp, _ = client(lambda m, u, kw: Reply({}, status=500))
    assert gp.completed() == [] and gp._last_api_error
    with pytest.raises(RuntimeError):
        gp.active_downloads()


def test_a_listing_is_reused_briefly():
    gp, session = client(serve([task()]))
    gp.active_downloads()
    gp.completed()
    gp.progress()
    assert len(session.calls) == 1


# --- removal ---------------------------------------------------------------------------

def test_remove_deletes_only_a_romarr_task_and_maps_delete_files_to_force():
    gp, session = client(serve([task("t1")]))
    assert gp.remove_download("gopeed:t1", delete_files=True)
    call = session.calls[-1]
    assert call["method"] == "delete" and call["url"] == f"{BASE}/api/v1/tasks/t1"
    assert call["params"] == {"force": "true"}
    assert not gp.remove_download("gopeed:other")
    assert not gp.remove_download("pyload:1")


def test_the_file_host_route_uses_it_only_as_a_direct_client():
    gp, _ = client(serve())
    route = HosterRoute.for_clients([gp])
    assert route.direct is gp and gp not in route.debrid


def test_module_is_portable():
    source = open(dl_gopeed.__file__, encoding="utf-8").read()
    for banned in ("import subprocess", "import socket", "import ctypes",
                   "import multiprocessing", "os.fork"):
        assert banned not in source
