"""Tag writes, filters and exports use the same persisted library record."""
from __future__ import annotations

import threading
from http.server import ThreadingHTTPServer
from xml.etree import ElementTree as ET

import pytest
import requests

from romarr.app import ROMarr, make_handler
from romarr.libraries import Game
from romarr.store import Store


def make_service(path):
    service = ROMarr({"ROMARR_DATA": str(path), "ROMARR_API_KEY": "test-tag-key",
                      "LIBRARY_PATH": str(path.parent / "roms")})
    service._library_cache = ([
        Game("1", "Bravo", platform="snes", file_name="b.sfc", source="Same",
             library_id="b"),
        Game("1", "Alpha", platform="snes", file_name="a.sfc", source="Same",
             library_id="a"),
        Game("2", "Charlie", platform="snes", file_name="c.sfc", source="Same",
             library_id="a"),
    ], 0, "")
    return service


@pytest.fixture
def http(tmp_path):
    path = tmp_path / "state.json"
    service = make_service(path)
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with requests.Session() as session:
                session.headers["X-Api-Key"] = "test-tag-key"
                yield session, base, path
        finally:
            server.shutdown()


def test_tagged_games_filter_before_pagination_and_survive_restart(http):
    session, base, path = http
    first = session.get(base + "/api/v1/game/detail",
                        params={"platform": "snes", "id": "1", "library_id": "a"}).json()
    assert first["title"] == "Alpha" and first["tags"] == []
    alpha = first["tag_id"]
    assert session.post(base + "/api/v1/tag", json={
        "id": alpha, "add": [" favourites ", "FAVOURITES"],
    }).json() == {"tags": ["favourites"]}
    page = session.get(base + "/api/v1/game",
                       params={"tag": "Favourites", "limit": 1}).json()
    assert page["total"] == 1 and page["items"][0]["name"] == "Alpha"
    assert page["tag_options"] == ["favourites"]
    rows = {g["name"]: g for g in session.get(base + "/api/v1/game").json()["items"]}
    assert rows["Bravo"]["id"] == rows["Alpha"]["id"]
    assert rows["Bravo"]["tag_id"] != alpha and rows["Bravo"]["tags"] == []

    charlie = rows["Charlie"]["tag_id"]
    bulk = session.post(base + "/api/v1/tag", json={
        "ids": [alpha, charlie, charlie], "add": ["project"], "remove": ["favourites"],
    })
    assert bulk.json() == {"tags": {alpha: ["project"], charlie: ["project"]}}
    second = make_service(path)
    assert [x["name"] for x in second.library_view(tag="project", sort="name")["items"]] == [
        "Alpha", "Charlie",
    ]
    assert second.game_detail("snes", "1", library_id="a")["tags"] == ["project"]
    assert second.game_detail("snes", "1", library_id="b")["tags"] == []
    assert session.post(base + "/api/v1/tag", json={
        "id": alpha, "remove": ["project"],
    }).json() == {"tags": []}
    assert Store(path).item_tags() == {charlie: ["project"]}


def test_exports_keep_tags_only_with_the_right_game(http):
    session, base, _ = http
    first = session.get(base + "/api/v1/game/detail",
                        params={"platform": "snes", "id": "1", "library_id": "a"}).json()
    session.post(base + "/api/v1/tag", json={"id": first["tag_id"], "add": ["playlist"]}).raise_for_status()
    exports = {
        name: session.get(base + "/api/v1/frontend/export", params={"format": name})
        for name in ("playnite", "launchbox", "gamelist", "esde")
    }
    for response in exports.values():
        response.raise_for_status()
    rows = {x["name"]: x for x in exports["playnite"].json()["games"]}
    assert rows["Alpha"]["tags"] == ["playlist"]
    assert "tags" not in rows["Bravo"]
    root = ET.fromstring(exports["launchbox"].content)
    assert [g.findtext("Notes") for g in root] == [None, "ROMarr tags: playlist", None]
    root = ET.fromstring(exports["gamelist"].content)
    assert [g.findtext("desc") for g in root] == [None, "ROMarr tags: playlist", None]
    assert exports["esde"].content == exports["gamelist"].content


@pytest.mark.parametrize("body", [
    {"id": "x", "ids": ["x"], "add": ["a"]},
    {"ids": ["x", 4], "add": ["a"]},
    {"ids": ["x"] * 501, "add": ["a"]},
    {"id": True, "add": ["a"]},
    {"id": "x", "add": "not a list"},
    {"id": "x", "add": ["!!?"]},
    {"id": "x", "remove": ["x" * 65]},
])
def test_bad_tag_requests_change_nothing(http, body):
    session, base, _ = http
    assert session.post(base + "/api/v1/tag", json=body).status_code == 400
    assert session.get(base + "/api/v1/tag").json() == {"tags": {}}


def test_failed_tag_save_restores_every_record(tmp_path, monkeypatch):
    store = Store(tmp_path / "s.json")
    store.update_item_tags(["a"], add=["prior"])

    def no_write(**kwargs):
        raise OSError("write failed")

    monkeypatch.setattr(store, "save", no_write)
    with pytest.raises(OSError):
        store.update_item_tags(["a", "b"], add=["next"], remove=["prior"])
    assert store.item_tags() == {"a": ["prior"]}
    assert Store(store.path).item_tags() == {"a": ["prior"]}


def test_tag_edits_require_normal_authentication(http):
    _, base, _ = http
    denied = requests.post(base + "/api/v1/tag", json={"id": "x", "add": ["private"]},
                           timeout=5)
    assert denied.status_code == 401
