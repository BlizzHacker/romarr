"""JDownloader 2 over its local "Deprecated API".

Offline: answers are shaped like the official API reference
(https://my.jdownloader.org/developers/) and the Docker image's notes
(https://github.com/jlesage/docker-jdownloader-2/issues/68): every route is a
GET, each parameter one URL-encoded JSON value in the documented order, and a
reply arrives wrapped as {"data": ...}.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests

import romarr.downloaders as downloaders
from romarr import dl_jdownloader
from romarr.dl_jdownloader import JDownloader, JDownloaderConfig, build
from romarr.hosters import HosterRoute
from tests._dl_fakes import Reply  # noqa: E402


class Router:
    """A session that answers from one function and remembers every call."""

    def __init__(self, handler):
        self._handler = handler
        self.calls = []

    def get(self, url, **kw):
        self.calls.append({"url": url, **kw})
        return self._handler(url, kw)

    def post(self, url, **kw):  # pragma: no cover - the client never POSTs
        raise AssertionError("JDownloader's API is called with GETs only")

    def to(self, route):
        return [c for c in self.calls if urlsplit(c["url"]).path.endswith(route)]


def params(call) -> list[tuple[str, object]]:
    """The (name, decoded JSON value) pairs of a call, in order."""
    query = urlsplit(call["url"]).query
    return [(k, json.loads(v)) for k, v in parse_qsl(query, keep_blank_values=True)]


BASE = "http://jd.lan:3128"
ROOT = "/output/romarr"


def client(handler, **cfg) -> tuple[JDownloader, Router]:
    session = Router(handler)
    config = JDownloaderConfig(base_url=cfg.pop("base_url", BASE),
                               save_path=cfg.pop("save_path", ROOT), **cfg)
    return JDownloader(config, session=session), session


def package(token="0a1b2c3d", *, finished=False, loaded=0, total=100, running=False,
            speed=0, enabled=True, uuid=11, save_to=None, name="Game"):
    return {"uuid": uuid, "name": f"{name} [romarr-{token}]",
            "saveTo": save_to or f"{ROOT}/{name} [romarr-{token}]",
            "finished": finished, "bytesLoaded": loaded, "bytesTotal": total,
            "running": running, "speed": speed, "enabled": enabled, "eta": 30,
            "childCount": 1}


def lists(downloads=(), grabber=()):
    """A handler serving the two package lists."""
    def handler(url, kw):
        path = urlsplit(url).path
        if path.endswith("downloadsV2/queryPackages"):
            return Reply({"data": list(downloads)})
        if path.endswith("linkgrabberv2/queryPackages"):
            return Reply({"data": list(grabber)})
        if path.endswith("removeLinks"):
            return Reply(None)
        if path.endswith("jd/version"):
            return Reply({"data": 43190})
        return Reply({"data": {"id": 7}})
    return handler


# --- configuration ------------------------------------------------------------

def test_needs_an_address_and_a_download_root():
    assert client(lists())[0].configured
    assert not client(lists(), save_path="")[0].configured
    assert not client(lists(), base_url="")[0].configured


def test_hoster_links_can_be_switched_off():
    assert client(lists())[0].takes_hoster_links
    assert not client(lists(), hoster_links=False)[0].takes_hoster_links


def test_build_reads_a_stored_row_and_stamps_it():
    jd = build({"type": "jdownloader", "host": "jd.lan", "port": 3128, "id": 4,
                "name": "JD", "save_path": " /dl ", "hoster_links": "false",
                "remote_path": "/dl", "local_path": "/mnt/dl"})
    assert isinstance(jd, JDownloader)
    assert jd.config_id == 4 and jd.display_name == "JD" and jd.enabled
    assert not jd.takes_hoster_links
    assert jd.romarr_path_mapping == {"remote": "/dl", "local": "/mnt/dl"}
    assert jd._config.save_path == "/dl"


def test_registered_with_the_download_clients():
    spec = downloaders.CLIENT_TYPES["jdownloader"]
    assert spec["protocol"] == "direct" and spec["default_port"] == 3128
    jd = downloaders.build_client({"type": "jdownloader", "host": "h", "port": 3128,
                                   "save_path": "/d"})
    assert isinstance(jd, JDownloader) and jd.protocol == "direct"


# --- reachable ------------------------------------------------------------------

def test_reachable_reports_the_version():
    jd, session = client(lists())
    assert jd.reachable()
    assert jd.detail == "JDownloader 43190"
    assert session.to("jd/version")


def test_reachable_says_how_to_enable_the_api():
    jd, _ = client(lambda url, kw: (_ for _ in ()).throw(requests.ConnectionError()))
    assert not jd.reachable()
    assert "deprecatedapi" in jd.detail and "3128" in jd.detail


def test_reachable_wants_a_download_root():
    jd, _ = client(lists(), save_path="")
    assert not jd.reachable()
    assert "Download Directory" in jd.detail


def test_a_web_page_is_not_the_api():
    jd, _ = client(lambda url, kw: Reply(None))
    assert not jd.reachable()
    assert "Deprecated API port" in jd.detail


def test_error_bodies_are_reported_without_links():
    body = {"src": "DEVICE", "type": "BAD_PARAMETERS https://host/secret?t=1"}
    jd, _ = client(lambda url, kw: Reply(body, status=400))
    assert not jd.reachable()
    assert "HTTP 400" in jd.detail and "secret" not in jd.detail


def test_rate_limit_backs_off_without_calling_again():
    jd, session = client(lambda url, kw: Reply({}, status=429,
                                               headers={"Retry-After": "120"}))
    assert not jd.reachable()
    before = len(session.calls)
    assert not jd.reachable()
    assert len(session.calls) == before
    assert "slow down" in jd.detail


# --- add -------------------------------------------------------------------------

def test_add_sends_one_package_with_a_marked_folder():
    jd, session = client(lists())
    assert jd.add("https://host.example/file.zip", name="Super Game (USA)")
    (call,) = session.to("linkgrabberv2/addLinks")
    assert call["timeout"]
    ((key, query),) = params(call)
    assert key == "query"
    assert query["links"] == "https://host.example/file.zip"
    assert query["autostart"] is True and query["autoExtract"] is False
    assert query["deepDecrypt"] is False and query["overwritePackagizerRules"] is True
    token = jd.last_job_id.split(":", 1)[1]
    assert jd.last_job_id == f"jdownloader:{token}" and len(token) == 8
    assert query["packageName"] == f"Super Game (USA) [romarr-{token}]"
    assert query["destinationFolder"] == f"{ROOT}/Super Game (USA) [romarr-{token}]"


def test_add_joins_a_windows_root_with_backslashes():
    jd, session = client(lists(), save_path="D:\\Downloads\\romarr")
    assert jd.add("https://h/f.7z", name="G")
    query = params(session.to("addLinks")[0])[0][1]
    assert query["destinationFolder"].startswith("D:\\Downloads\\romarr\\G [romarr-")


def test_add_refuses_what_is_not_http():
    jd, session = client(lists())
    assert not jd.add("magnet:?xt=urn:btih:abc", name="G")
    assert not jd.add("file:///etc/passwd")
    assert not session.calls
    assert "http" in jd.last_error


def test_add_reports_a_refusal():
    jd, _ = client(lambda url, kw: Reply({"type": "INTERNAL_SERVER_ERROR"}, status=500))
    assert not jd.add("https://h/f.zip", name="G")
    assert "refused" in jd.last_error and jd.last_job_id == ""


def test_two_grabs_of_one_title_get_two_folders():
    jd, session = client(lists())
    jd.add("https://h/a.zip", name="Same")
    jd.add("https://h/b.zip", name="Same")
    folders = {params(c)[0][1]["destinationFolder"] for c in session.to("addLinks")}
    assert len(folders) == 2


# --- listing ------------------------------------------------------------------------

def test_completed_lists_finished_romarr_packages_only():
    downloads = [
        package("0a1b2c3d", finished=True, loaded=100),
        package("11111111", finished=False, loaded=40, uuid=12),
        {"uuid": 13, "name": "Mine", "saveTo": "/output/mine", "finished": True,
         "bytesLoaded": 5, "bytesTotal": 5},
    ]
    jd, _ = client(lists(downloads))
    (row,) = jd.completed()
    assert row["id"] == "jdownloader:0a1b2c3d"
    assert row["content_path"] == f"{ROOT}/Game [romarr-0a1b2c3d]"
    assert row["save_path"] == ROOT
    assert row["state"] == "complete" and row["size"] == 100


def test_an_empty_finished_package_is_not_complete():
    jd, _ = client(lists([package(finished=True, loaded=0)]))
    assert jd.completed() == []


def test_a_climbing_or_relative_folder_is_never_handed_on():
    for bad in ("relative/Game [romarr-0a1b2c3d]", "/x/../Game [romarr-0a1b2c3d]"):
        jd, _ = client(lists([package(finished=True, loaded=9, save_to=bad)]))
        assert jd.completed() == []
        assert jd._last_api_error


def test_active_downloads_maps_states():
    downloads = [
        package("aaaaaaaa", running=True, loaded=50, speed=1000, uuid=1),
        package("bbbbbbbb", enabled=False, uuid=2),
        package("cccccccc", uuid=3),
    ]
    jd, _ = client(lists(downloads))
    rows = {r["id"]: r for r in jd.active_downloads()}
    assert rows["jdownloader:aaaaaaaa"]["state"] == "downloading"
    assert rows["jdownloader:aaaaaaaa"]["progress"] == 0.5
    assert rows["jdownloader:aaaaaaaa"]["worker_active"]
    assert rows["jdownloader:bbbbbbbb"]["state"] == "pausedDL"
    assert rows["jdownloader:cccccccc"]["state"] == "queuedDL"


def test_links_still_in_the_link_grabber_are_waiting():
    grabber = [{"uuid": 5, "name": "G [romarr-dddddddd]",
                "saveTo": f"{ROOT}/G [romarr-dddddddd]", "childCount": 2,
                "onlineCount": 1, "offlineCount": 0, "bytesTotal": 9}]
    jd, _ = client(lists([], grabber))
    (row,) = jd.active_downloads()
    assert row["id"] == "jdownloader:dddddddd" and row["state"] == "queuedDL"
    assert jd.failed_jobs() == []


def test_every_link_offline_fails_the_release():
    grabber = [{"uuid": 5, "name": "G [romarr-eeeeeeee]",
                "saveTo": f"{ROOT}/G [romarr-eeeeeeee]", "childCount": 2,
                "offlineCount": 2}]
    jd, _ = client(lists([], grabber))
    (row,) = jd.failed_jobs()
    assert row["id"] == "jdownloader:eeeeeeee" and row["release_fault"]
    assert jd.active_downloads() == []


def test_progress_is_a_percentage():
    jd, _ = client(lists([package(running=True, loaded=25, speed=7)]))
    (entry,) = jd.progress().values()
    assert entry == {"progress": 25.0, "eta": 30, "speed": 7, "dl_state": "downloading"}


def test_a_listing_is_reused_briefly():
    jd, session = client(lists([package()]))
    jd.active_downloads()
    jd.completed()
    jd.progress()
    assert len(session.to("downloadsV2/queryPackages")) == 1


def test_an_unreadable_listing_is_unknown_not_empty():
    jd, _ = client(lambda url, kw: Reply({}, status=503))
    assert jd.completed() == []
    assert jd._last_api_error
    # The stall check reads an exception as "unknown"; [] would mean "gone".
    with pytest.raises(RuntimeError):
        jd.active_downloads()
    assert jd.progress() == {}


def test_the_queries_ask_for_the_fields_they_read():
    jd, session = client(lists())
    jd.completed()
    query = params(session.to("downloadsV2/queryPackages")[0])
    assert query[0][0] == "queryParams"
    assert {"saveTo", "finished", "bytesLoaded"} <= set(query[0][1])


# --- removal ---------------------------------------------------------------------------

def test_remove_takes_the_package_out_of_both_lists():
    downloads = [package("0a1b2c3d", uuid=21), package("99999999", uuid=22)]
    grabber = [{"uuid": 31, "saveTo": f"{ROOT}/G [romarr-0a1b2c3d]"}]
    jd, session = client(lists(downloads, grabber))
    assert jd.remove_download("jdownloader:0a1b2c3d", delete_files=True)
    (dl,) = session.to("downloadsV2/removeLinks")
    (lg,) = session.to("linkgrabberv2/removeLinks")
    assert params(dl) == [("linkIds", []), ("packageIds", [21])]
    assert params(lg) == [("linkIds", []), ("packageIds", [31])]


def test_remove_ignores_ids_that_are_not_ours():
    jd, session = client(lists([package("0a1b2c3d")]))
    assert not jd.remove_download("qbittorrent:abc")
    assert not jd.remove_download("jdownloader:../../x")
    assert not jd.remove_download("jdownloader:12345678")
    assert not session.to("removeLinks")


# --- the file-host route ------------------------------------------------------------------

def test_the_file_host_route_offers_it_host_links():
    jd, _ = client(lists())
    route = HosterRoute.for_clients([jd])
    assert route is not None
    assert jd in route.debrid and route.direct is jd


def test_module_is_portable():
    source = open(dl_jdownloader.__file__, encoding="utf-8").read()
    for banned in ("import subprocess", "import socket", "import ctypes",
                   "import multiprocessing", "os.fork"):
        assert banned not in source
