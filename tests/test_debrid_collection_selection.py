"""TorBox and Real-Debrid can take one file out of a MiNERVA collection (Discord, Dec 2026).

Before, a collection row on a TorBox-only setup failed with "this collection
source requires qBittorrent or Standalone MDM CLI for exact file selection".
"""

import json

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
            raise RuntimeError(self.status_code)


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
                return _Resp(body)
        return _Resp({})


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
    assert client.last_job_id == "torbox:7"
    [job] = client._finished()
    assert [link[1] for link in job.links] == ["1"]


def test_torbox_adds_a_second_game_from_the_same_collection(tmp_path):
    session = _Session(posts={"/torrents/createtorrent": {"success": True, "data": {"torrent_id": 7}}})
    client = _torbox(tmp_path, session)
    assert client.add_magnet_selective(MAGNET, WANTED)
    assert client.add_magnet_selective(MAGNET, "./Redump/Sony - PlayStation 3/Other Game (USA).zip")
    [entry] = client._ours()
    assert len(entry["select"]) == 2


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
    assert any(c[1].endswith("/torrents/delete/RD1") for c in session.calls)
    assert client._ours() == []
