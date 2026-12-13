"""Tests for companion media shells (Komga, Plex, Jellyfin Books/Music, GG Requestz) and SSO proxy."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from romarr import libraries, media_companions
from romarr.app import ROMarr


class _FakeStore:
    def __init__(self, libs: list[dict], settings: dict | None = None):
        self._libs = libs
        self.settings = settings or {}

    def list_items(self, key: str):
        return list(self._libs) if key == "libraries" else []


def test_companion_library_types_registered_and_excluded_from_rom_routing():
    for kind in ("komga", "kavita", "plex", "navidrome", "ggrequestz", "webapp"):
        assert kind in libraries.LIBRARY_TYPES
        assert kind in libraries.COMPANION_LIBRARY_TYPES
        backend = libraries.build_library_from_config({
            "type": kind,
            "url": "http://192.168.0.50:8080",
            "api_key": "test-key",
        })
        assert isinstance(backend, libraries.CompanionShellLibrary)
        assert backend.configured() is True
        assert backend.count() == 0
        assert backend.games() == []

    # ROM routing must skip companion servers and pick the actual ROM library
    configs = [
        {"id": "k1", "type": "komga", "url": "http://192.168.0.97:25600", "enable": True},
        {"id": "p1", "type": "plex", "url": "http://192.168.0.95:32400", "enable": True},
        {"id": "r1", "type": "romm", "url": "http://192.168.0.94:8080", "enable": True},
    ]
    chosen = libraries.route_library(configs, "snes")
    assert chosen is not None and chosen["id"] == "r1"


def test_books_comics_and_manuals_aggregation(tmp_path):
    (tmp_path / "snes").mkdir()
    (tmp_path / "snes" / "Chrono Trigger.pdf").write_bytes(b"%PDF-1.4\n")
    svc = SimpleNamespace(store=_FakeStore(
        libs=[
            {"id": "komga-1", "name": "Komga", "type": "komga", "url": "http://komga.local:25600", "api_key": "kkey", "enable": True},
        ],
        settings={"library_path": str(tmp_path)},
    ))

    def fake_get(url, **kwargs):
        resp = MagicMock(status_code=200)
        if url.endswith("/api/v1/libraries"):
            resp.json.return_value = [{"id": "LIB1", "name": "Comics"}]
        elif url.endswith("/api/v1/series"):
            resp.json.return_value = {
                "content": [{
                    "id": "SER1",
                    "name": "Nintendo Power",
                    "libraryId": "LIB1",
                    "booksCount": 12,
                    "metadata": {"title": "Nintendo Power", "publisher": "Nintendo"},
                }]
            }
        return resp

    with patch("romarr.media_companions.requests.get", side_effect=fake_get):
        res = media_companions.list_books_comics_manuals(svc)

    assert len(res["libraries"]) == 1
    assert res["libraries"][0]["name"] == "Comics"
    assert len(res["items"]) == 1
    assert res["items"][0]["title"] == "Nintendo Power"
    assert res["items"][0]["cover_url"].startswith("/api/v1/media/cover?source=komga")
    assert any(m["title"] == "Chrono Trigger" for m in res["manuals"])


def test_music_soundtracks_plex_and_jellyfin_aggregation():
    svc = SimpleNamespace(store=_FakeStore(
        libs=[
            {"id": "plex-1", "name": "Plex", "type": "plex", "url": "http://plex.local:32400", "api_key": "ptok", "enable": True},
            {"id": "jf-1", "name": "Jellyfin", "type": "jellyemu", "url": "http://jf.local:8096", "api_key": "jfkey", "enable": True},
        ]
    ))

    def fake_get(url, params=None, **kwargs):
        resp = MagicMock(status_code=200)
        if url.endswith("/library/sections"):
            resp.json.return_value = {"MediaContainer": {"Directory": [{"key": "3", "title": "Music", "type": "artist"}]}}
        elif "/library/sections/3/all" in url:
            if params and params.get("type") == "9":
                resp.json.return_value = {"MediaContainer": {"Metadata": [{"ratingKey": "101", "title": "Final Fantasy VII OST", "parentTitle": "Nobuo Uematsu", "year": 1997}]}}
            else:
                resp.json.return_value = {"MediaContainer": {"Metadata": [{"ratingKey": "202", "title": "Aerith Theme", "grandparentTitle": "Nobuo Uematsu", "parentTitle": "FFVII OST", "duration": 240000}]}}
        elif url.endswith("/Library/VirtualFolders"):
            resp.json.return_value = [{"Name": "Music", "CollectionType": "music", "ItemId": "JFM1"}]
        elif url.endswith("/Items"):
            if params and params.get("IncludeItemTypes") == "MusicAlbum":
                resp.json.return_value = {"Items": [{"Id": "ALB1", "Name": "Chrono Cross OST", "AlbumArtist": "Yasunori Mitsuda"}]}
            else:
                resp.json.return_value = {"Items": [{"Id": "TRK1", "Name": "Time's Scar", "AlbumArtist": "Yasunori Mitsuda", "Album": "Chrono Cross OST", "RunTimeTicks": 1500000000}]}
        return resp

    with patch("romarr.media_companions.requests.get", side_effect=fake_get):
        res = media_companions.list_music_soundtracks(svc)

    assert len(res["albums"]) == 2
    assert len(res["tracks"]) == 2
    assert any(t["stream_url"].startswith("/api/v1/media/stream?source=plex&id=202") for t in res["tracks"])
    assert any(t["stream_url"].startswith("/api/v1/media/stream?source=jellyfin&id=TRK1") for t in res["tracks"])


def test_proxy_media_rejects_path_traversal_ids():
    svc = SimpleNamespace(store=_FakeStore(libs=[]))
    code, _, _ = media_companions.proxy_media_cover(svc, source="komga", item_id="../etc/passwd")
    assert code == 400
    code2, _, _, _ = media_companions.proxy_media_stream(svc, source="plex", item_id="../../secret")
    assert code2 == 400


def test_portal_shim_breaks_out_sso_links():
    raw = ROMarr._inject_portal_shim(b"<html><head></head><body><a href='/api/auth/login'>Login</a></body></html>", "http://192.168.0.181:3000", "/login")
    text = raw.decode("utf-8")
    assert "/sso/" in text
    assert "/api/auth/login" in text
    assert "/oauth2/authorization/" in text
    assert 'var INIT_PATH="/login";' in text
