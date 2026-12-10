"""TorBox and Real-Debrid can take one file out of a MiNERVA collection (Discord, Dec 2026).

Before, a collection row on a TorBox-only setup failed with "this collection
source requires qBittorrent or Standalone MDM CLI for exact file selection".
"""

import json

import requests

from romarr.downloaders import DebridConfig, RealDebrid, TorBox, TorBoxConfig

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40
WANTED = "./Redump/Sony - PlayStation 3/Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es).zip"


class _Resp:
    def __init__(self, body, status=200):
        self._body = body
        self.status_code = status
        self.text = json.dumps(body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class _Session:
    def __init__(self, gets=None, posts=None):
        self.gets = gets or {}
        self.posts = posts or {}
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs.get("params")))
        for suffix, body in self.gets.items():
            if url.endswith(suffix):
                return _Resp(body(kwargs.get("params")) if callable(body) else body)
        return _Resp({}, 404)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs.get("data")))
        for suffix, body in self.posts.items():
            if url.endswith(suffix):
                return _Resp(body) if not isinstance(body, _Resp) else body
        return _Resp({})

    def delete(self, url, **kwargs):
        self.calls.append(("DELETE", url, None))
        status = self.deletes.pop(0) if getattr(self, "deletes", None) else 204
        return _Resp({}, status)


def _torbox(tmp_path, session):
    return TorBox(TorBoxConfig(api_token="k", save_path=str(tmp_path)), session=session)


def test_torbox_fetches_only_the_selected_collection_file(tmp_path):
    session = _Session(
        posts={"/torrents/createtorrent": {"success": True, "data": {"torrent_id": 7}}},
        gets={"/torrents/mylist": {"success": True, "data": [{
            "id": 7, "name": "Minerva_Myrient", "hash": "a" * 40,
            "download_finished": True, "download_present": True,
            "files": [
                {"id": 0, "name": "Minerva_Myrient/Redump/Sony - PlayStation 3/Other Game (USA).zip",
                 "short_name": "Other Game (USA).zip"},
                {"id": 1, "name": "Minerva_Myrient/Redump/Sony - PlayStation 3/"
                              "Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es).zip",
                 "short_name": "Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es).zip"},
            ]}]}},
    )
    client = _torbox(tmp_path, session)
    assert client.selects_collection_files
    assert client.add_magnet_selective(MAGNET, WANTED)
    assert client.last_job_id.startswith("torbox:7:")
    [job] = client._finished()
    assert [link[1] for link in job.links] == ["1"]
    assert job.job_id == client.last_job_id


OTHER = "./Redump/Sony - PlayStation 3/Other Game (USA).zip"
LISTING = {"success": True, "data": [{
    "id": 7, "name": "Minerva_Myrient", "hash": "a" * 40,
    "download_finished": True, "download_present": True,
    "files": [
        {"id": 0, "name": "Minerva_Myrient/Redump/Sony - PlayStation 3/Other Game (USA).zip",
         "short_name": "Other Game (USA).zip"},
        {"id": 1, "name": "Minerva_Myrient/Redump/Sony - PlayStation 3/"
                      "Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es).zip",
         "short_name": "Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es).zip"},
    ]}]}


def test_torbox_gives_a_second_game_from_the_same_collection_its_own_job(tmp_path):
    session = _Session(posts={"/torrents/createtorrent": {"success": True, "data": {"torrent_id": 7}}},
                       gets={"/torrents/mylist": LISTING})
    client = _torbox(tmp_path, session)
    assert client.add_magnet_selective(MAGNET, WANTED)
    first = client.last_job_id
    assert client.add_magnet_selective(MAGNET, OTHER)
    second = client.last_job_id
    assert first != second
    assert len(client._ours()) == 2
    jobs = {job.job_id: job for job in client._finished()}
    assert set(jobs) == {first, second}
    assert [link[1] for link in jobs[first].links] == ["1"]
    assert [link[1] for link in jobs[second].links] == ["0"]
    assert jobs[first].folder != jobs[second].folder


def test_completion_finds_the_second_game_not_the_imported_first(tmp_path):
    from types import SimpleNamespace

    from romarr.downloaders import match_queue_item

    first = SimpleNamespace(release_id="btih:" + "a" * 40, download_id="torbox:7:aaa",
                            download_client="tb", release="Minerva_Myrient", state="imported")
    second = SimpleNamespace(release_id="btih:" + "a" * 40, download_id="torbox:7:bbb",
                             download_client="tb", release="Minerva_Myrient", state="grabbed")
    row = {"name": "Minerva_Myrient", "hash": "a" * 40, "id": "torbox:7:bbb"}
    assert match_queue_item([first, second], row, client_id="tb",
                            client_protocol="torrent") is second


def test_torbox_refuses_an_unsafe_collection_path(tmp_path):
    client = _torbox(tmp_path, _Session())
    assert not client.add_magnet_selective(MAGNET, "../../etc/passwd")
    assert "safe relative file path" in client.last_error


def test_real_debrid_selects_only_the_wanted_file(tmp_path):
    info = {"status": "waiting_files_selection", "files": [
        {"id": 1, "path": "/Redump/Sony - PlayStation 3/Other Game (USA).zip"},
        {"id": 2, "path": "/Redump/Sony - PlayStation 3/"
                          "Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es).zip"},
    ]}
    session = _Session(posts={"/torrents/addMagnet": {"id": "RD1"}},
                       gets={"/torrents/info/RD1": info})
    client = RealDebrid(DebridConfig(api_token="k", save_path=str(tmp_path),
                                     base_url=RealDebrid.DEFAULT_URL), session=session)
    assert client.add_magnet_selective(MAGNET, WANTED)
    assert client.last_job_id == "RD1"
    selects = [c for c in session.calls if c[1].endswith("/torrents/selectFiles/RD1")]
    assert selects and selects[0][2] == {"files": "2"}


def test_real_debrid_drops_a_torrent_without_the_wanted_file(tmp_path):
    info = {"status": "waiting_files_selection", "files": [
        {"id": 1, "path": "/Redump/Sony - PlayStation 3/Other Game (USA).zip"}]}
    session = _Session(posts={"/torrents/addMagnet": {"id": "RD1"}},
                       gets={"/torrents/info/RD1": info})
    client = RealDebrid(DebridConfig(api_token="k", save_path=str(tmp_path),
                                     base_url=RealDebrid.DEFAULT_URL), session=session)
    assert not client.add_magnet_selective(MAGNET, WANTED)
    assert "did not match" in client.last_error
    assert ("DELETE", RealDebrid.DEFAULT_URL + "/torrents/delete/RD1", None) in session.calls
    assert client._ours() == []


def _rd(tmp_path, session):
    return RealDebrid(DebridConfig(api_token="k", save_path=str(tmp_path),
                                   base_url=RealDebrid.DEFAULT_URL), session=session)


def test_real_debrid_keeps_retrying_when_select_files_fails(tmp_path):
    info = {"status": "waiting_files_selection", "files": [
        {"id": 2, "path": "/Redump/Sony - PlayStation 3/"
                          "Ratchet & Clank Future - A Crack in Time (USA) (En,Fr,Es).zip"}]}
    session = _Session(posts={"/torrents/selectFiles/RD1": _Resp({}, 503)},
                       gets={"/torrents/info/RD1": info})
    client = _rd(tmp_path, session)
    entry = {"id": "RD1", "select": [client._selection_path(WANTED)]}
    assert client._select_collection_file("RD1", entry) is None


def test_real_debrid_reports_a_late_mismatch_as_a_failed_job(tmp_path):
    info = {"status": "waiting_files_selection", "files": [
        {"id": 1, "path": "/Redump/Sony - PlayStation 3/Other Game (USA).zip"}]}
    session = _Session(gets={"/torrents/info/RD1": info})
    client = _rd(tmp_path, session)
    client._remember("RD1", select=[client._selection_path(WANTED)])
    assert client._finished() == []
    [failure] = client.failed_jobs()
    assert failure["id"] == "RD1" and failure["release_fault"] is True
    assert "did not match" in failure["detail"]
    assert ("DELETE", RealDebrid.DEFAULT_URL + "/torrents/delete/RD1", None) in session.calls
    assert client._finished() == []


def test_a_whole_torrent_job_is_kept_beside_a_selection_on_the_same_torrent(tmp_path):
    session = _Session(posts={"/torrents/createtorrent": {"success": True, "data": {"torrent_id": 7}}},
                       gets={"/torrents/mylist": LISTING})
    client = _torbox(tmp_path, session)
    assert client.add_magnet_selective(MAGNET, WANTED)
    picked = client.last_job_id
    assert client.add(MAGNET)
    assert client.last_job_id == "torbox:7"
    jobs = {job.job_id: job for job in client._finished()}
    assert set(jobs) == {picked, "torbox:7"}
    assert len(jobs["torbox:7"].links) == 2


def test_torbox_reports_a_file_missing_from_a_finished_collection(tmp_path):
    session = _Session(posts={"/torrents/createtorrent": {"success": True, "data": {"torrent_id": 7}}},
                       gets={"/torrents/mylist": LISTING})
    client = _torbox(tmp_path, session)
    assert client.add_magnet_selective(MAGNET, WANTED)
    good = client.last_job_id
    assert client.add_magnet_selective(MAGNET, "./Redump/Sony - PlayStation 3/Not In Here (USA).zip")
    missing = client.last_job_id
    assert [job.job_id for job in client._finished()] == [good]
    [failure] = client.failed_jobs()
    assert failure["id"] == missing and failure["release_fault"] is True
    assert [job.job_id for job in client._finished()] == [good]


def test_a_missing_collection_file_blocks_only_that_file():
    from romarr.profiles import Blocklist, scoped_path
    from romarr.selection import Release

    def row(path):
        return Release("Minerva_Myrient", 20 << 30, 40, (1000,), MAGNET, "torrent",
                       indexer="hub:minerva-archive", torrent_file_path=path,
                       file_selection_required=True)

    blocked = Blocklist()
    blocked.add_entry(f"btih:{'a' * 40}#{scoped_path(WANTED)}", reason="not in the collection")
    assert row(WANTED) in blocked
    assert row(OTHER) not in blocked
    assert blocked.reason_for(row(WANTED)) == "not in the collection"


def test_real_debrid_keeps_the_torrent_until_the_failure_is_recorded(tmp_path, monkeypatch):
    info = {"status": "waiting_files_selection", "files": [
        {"id": 1, "path": "/Redump/Sony - PlayStation 3/Other Game (USA).zip"}]}
    session = _Session(gets={"/torrents/info/RD1": info})
    client = _rd(tmp_path, session)
    client._remember("RD1", select=[client._selection_path(WANTED)])
    monkeypatch.setattr(client, "_update_entry", lambda *a, **k: False)
    client._finished()
    assert not any(c[0] == "DELETE" for c in session.calls)


def test_the_failed_job_names_its_file_for_the_blocklist(tmp_path):
    info = {"status": "waiting_files_selection", "files": [
        {"id": 1, "path": "/Redump/Sony - PlayStation 3/Other Game (USA).zip"}]}
    client = _rd(tmp_path, _Session(gets={"/torrents/info/RD1": info}))
    client._remember("RD1", select=[client._selection_path(WANTED)])
    client._finished()
    [failure] = client.failed_jobs()
    assert failure["scope"] == client._selection_path(WANTED)


def test_retiring_a_missing_file_blocks_that_file_not_the_collection(tmp_path):
    from datetime import datetime, timezone

    from romarr.app import QueueItem, ROMarr
    from romarr.profiles import scoped_path

    class FakeDebrid:
        name = "TorBox"
        protocol = "torrent"
        configured = True
        romarr_id = "tb-1"

        def failed_jobs(self):
            return [{"id": "torbox:7:abc", "name": "7", "release_fault": True,
                     "detail": "the selected collection path did not match a TorBox file",
                     "scope": scoped_path(WANTED)}]

    class FakeProwlarr:
        _config = type("C", (), {"base_url": "http://prowlarr", "api_key": "k"})()

        def search(self, *a, **kw):
            return []

    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.prowlarr = FakeProwlarr()
    service.clients = [FakeDebrid()]
    service.store.enqueue(QueueItem(
        "Ratchet & Clank Future: A Crack in Time", "ps3", "Minerva_Myrient", 0, "grabbed",
        at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        release_id="btih:" + "a" * 40, download_id="torbox:7:abc", download_client="tb-1",
        file_selection_required=True))
    assert service.retire_dead_downloads()["blocklisted"] == 1
    [entry] = service.store.list_items("blocklist")
    assert entry["id"] == f"btih:{'a' * 40}#{scoped_path(WANTED)}"


def test_real_debrid_retries_a_failed_removal(tmp_path, monkeypatch):
    info = {"status": "waiting_files_selection", "files": [
        {"id": 1, "path": "/Redump/Sony - PlayStation 3/Other Game (USA).zip"}]}
    client = _rd(tmp_path, _Session(gets={"/torrents/info/RD1": info}))
    client._remember("RD1", select=[client._selection_path(WANTED)])
    outcomes = iter([False, True])
    tries = []
    monkeypatch.setattr(client, "_delete_torrent", lambda tid: tries.append(tid) or next(outcomes))
    client._finished()
    [entry] = client._ours()
    assert entry.get("failed") and not entry.get("removed")
    client._finished()
    [entry] = client._ours()
    assert entry.get("removed") and tries == ["RD1", "RD1"]
    client._finished()
    assert tries == ["RD1", "RD1"]


def test_the_failure_scope_survives_a_restart_before_retirement(tmp_path):
    from romarr.app import QueueItem, ROMarr
    from romarr.profiles import scoped_path

    first = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    row = first.store.enqueue(QueueItem(
        "Ratchet & Clank Future: A Crack in Time", "ps3", "Minerva_Myrient", 0, "failed",
        release_id="btih:" + "a" * 40, download_id="torbox:7:abc", download_client="tb-1",
        release_fault=True, file_selection_required=True))
    row.failure_scope = scoped_path(WANTED)
    first.store.save()

    again = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    again.clients = []
    again.prowlarr = None
    again.retire_dead_downloads()
    [entry] = again.store.list_items("blocklist")
    assert entry["id"] == f"btih:{'a' * 40}#{scoped_path(WANTED)}"


def test_real_debrid_counts_a_torrent_already_gone_as_removed(tmp_path, monkeypatch):
    info = {"status": "waiting_files_selection", "files": [
        {"id": 1, "path": "/Redump/Sony - PlayStation 3/Other Game (USA).zip"}]}
    session = _Session(gets={"/torrents/info/RD1": info})
    session.deletes = [204, 404]
    client = _rd(tmp_path, session)
    client._remember("RD1", select=[client._selection_path(WANTED)])
    real_update = client._update_entry
    fail_once = iter([True, False])

    def flaky(item_id, select, **fields):
        if fields.get("removed") and next(fail_once, False):
            return False
        return real_update(item_id, select, **fields)

    monkeypatch.setattr(client, "_update_entry", flaky)
    client._finished()                       # deleted, but saving "removed" failed
    [entry] = client._ours()
    assert entry.get("failed") and not entry.get("removed")
    client._finished()                       # Real-Debrid answers 404: already gone
    [entry] = client._ours()
    assert entry.get("removed")
    deletes = [c for c in session.calls if c[0] == "DELETE"]
    client._finished()
    assert [c for c in session.calls if c[0] == "DELETE"] == deletes
