"""Tests for the native Jellyfin / JellyEmu library backend."""

from __future__ import annotations

from unittest.mock import MagicMock

from romarr.libraries import (
    LIBRARY_KINDS,
    LIBRARY_TYPES,
    JellyEmuConfig,
    JellyEmuLibrary,
    Library,
    build_library,
    build_library_from_config,
)


def _mock_response(payload=None, status_code=200):
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = payload if payload is not None else {}
    r.raise_for_status.return_value = None
    return r


def test_jellyemu_registered_in_kinds_and_types():
    assert "jellyemu" in LIBRARY_KINDS
    assert "jellyemu" in LIBRARY_TYPES
    assert LIBRARY_TYPES["jellyemu"]["label"] == "Jellyfin / JellyEmu"
    assert LIBRARY_TYPES["jellyemu"]["default_port"] == 8096


def test_jellyemu_satisfies_library_protocol():
    lib = JellyEmuLibrary(JellyEmuConfig(base_url="http://jellyfin:8096", api_key="tok123"))
    assert isinstance(lib, Library)
    assert lib.configured is True
    assert JellyEmuLibrary(JellyEmuConfig(base_url="http://jellyfin:8096")).configured is False


def test_jellyemu_reachable_and_detect_plugin():
    sess = MagicMock()
    sess.get.side_effect = [
        _mock_response({"ServerName": "HomeJelly", "Version": "10.11.0"}),
        _mock_response([{"Name": "JellyEmu", "Version": "1.4.0", "Status": "Active"}]),
    ]
    lib = JellyEmuLibrary(
        JellyEmuConfig(base_url="http://jellyfin:8096/", api_key="secret"),
        session=sess,
    )
    assert lib.reachable() is True
    plugin = lib.detect_plugin()
    assert plugin == {"name": "JellyEmu", "version": "1.4.0", "status": "Active"}


def test_jellyemu_count_games_and_play_url():
    sess = MagicMock()
    sess.get.side_effect = [
        _mock_response({"TotalRecordCount": 1}),
        _mock_response({
            "Items": [
                {
                    "Id": "abc123",
                    "Name": "Super Metroid",
                    "Type": "Book",
                    "Path": "/roms/SNES/Super Metroid (USA).sfc",
                    "ImageTags": {"Primary": "tag1"},
                    "Genres": ["Action", "Adventure"],
                    "ProductionYear": 1994,
                    "CommunityRating": 9.6,
                    "PremiereDate": "1994-03-19T00:00:00Z",
                    "DateCreated": "2026-12-01T12:00:00Z",
                    "Studios": [{"Name": "Nintendo"}],
                    "Tags": ["JellyEmu", "SNES"],
                },
                {
                    "Id": "folder1",
                    "Name": "SNES",
                    "IsFolder": True,
                },
            ],
        }),
    ]
    lib = JellyEmuLibrary(
        JellyEmuConfig(
            base_url="http://192.168.0.10:8096",
            api_key="key1",
            library_id="games-lib-id",
            public_url="https://play.example.com",
        ),
        session=sess,
    )
    assert lib.count() == 1
    games = lib.games(limit=10, offset=0)
    assert len(games) == 1
    g = games[0]
    assert g.id == "abc123"
    assert g.name == "Super Metroid"
    assert g.platform == "snes"
    assert g.cover == "https://play.example.com/Items/abc123/Images/Primary"
    assert g.year == 1994
    assert g.genres == ("Action", "Adventure")
    assert g.companies == ("Nintendo",)
    assert g.file_name == "Super Metroid (USA).sfc"
    assert lib.play_url(g.id) == "https://play.example.com/jellyemu/play/abc123"


def test_jellyemu_rescan_targeted_and_global():
    sess = MagicMock()
    sess.post.return_value = _mock_response(status_code=204)

    targeted = JellyEmuLibrary(
        JellyEmuConfig(base_url="http://jf:8096", api_key="k", library_id="lib42"),
        session=sess,
    )
    assert targeted.rescan() is True
    assert sess.post.call_args[0][0] == "http://jf:8096/Items/lib42/Refresh"

    global_lib = JellyEmuLibrary(
        JellyEmuConfig(base_url="http://jf:8096", api_key="k"),
        session=sess,
    )
    assert global_lib.rescan() is True
    assert sess.post.call_args[0][0] == "http://jf:8096/Library/Refresh"


def test_build_jellyemu_from_env_and_config():
    lib_env = build_library("jellyemu", {
        "LIBRARY_URL": "http://jf:8096",
        "LIBRARY_API_KEY": "secret",
        "JELLYFIN_LIBRARY_ID": "lib9",
    })
    assert isinstance(lib_env, JellyEmuLibrary)
    assert lib_env.cfg.library_id == "lib9"

    lib_cfg = build_library_from_config({
        "type": "jellyemu",
        "url": "http://jf:8096",
        "api_key": "secret",
        "library_id": "lib9",
        "public_url": "https://jf.example.com",
    })
    assert isinstance(lib_cfg, JellyEmuLibrary)
    assert lib_cfg.play_url("id1") == "https://jf.example.com/jellyemu/play/id1"


def test_jellyemu_real_http_uses_jellyfin_book_contract_in_both_library_scopes():
    """Exercise Requests against the Jellyfin 10.11 + JellyEmu wire shape."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    from threading import Thread
    from urllib.parse import parse_qs, urlsplit

    # JellyEmu's RomResolver returns a Book tagged JellyEmu for both a ROM
    # file and a directory of discs (not a Jellyfin Folder or Game DTO).
    games_id = "a" * 32
    other_id = "b" * 32
    entries = [
        (games_id, {"Type": "Book", "Id": "1" * 32, "Name": "Fixture SNES",
                    "Path": "/roms/SNES/Fixture.sfc", "Tags": ["JellyEmu", "SNES"],
                    "ImageTags": {"Primary": "cover"}, "ProductionYear": 1994}),
        (games_id, {"Type": "Book", "Id": "2" * 32, "Name": "Fixture multidisc",
                    "Path": r"G:\Games\PS1\Fixture multidisc", "Tags": ["JellyEmu", "PlayStation"],
                    "IsFolder": False}),
        (other_id, {"Type": "Book", "Id": "3" * 32, "Name": "Fixture NES",
                    "Path": "/roms/NES/Fixture.nes", "Tags": ["JellyEmu", "NES"]}),
        (games_id, {"Type": "Book", "Id": "4" * 32, "Name": "Manual",
                    "Path": "/roms/Manual.pdf", "Tags": ["Reference"]}),
        (games_id, {"Type": "Video", "Id": "5" * 32, "Name": "Trailer",
                    "Path": "/roms/Trailer.mp4", "Tags": ["JellyEmu"]}),
    ]
    queries = []

    class Handler(BaseHTTPRequestHandler):
        def _respond(self, status, data):
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if (not (self.headers.get("Authorization") or "").startswith("MediaBrowser ")
                    or 'Token="fixture-key"' not in self.headers["Authorization"]
                    or self.headers.get("X-Emby-Token") is not None):
                return self._respond(401, {})
            if url.path == "/jf/System/Info":
                return self._respond(200, {"ServerName": "Fixture", "Version": "10.11.8"})
            if url.path == "/jf/Plugins":
                return self._respond(200, [{"Name": "JellyEmu", "Status": "Active"}])
            if url.path != "/jf/Items":
                return self._respond(404, {})
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            queries.append(q)
            allowed = {"Path", "Genres", "Overview", "DateCreated", "Studios", "Tags"}
            if set(filter(None, q.get("Fields", "").split(","))) - allowed:
                return self._respond(400, {"error": "Invalid ItemFields enum value"})
            items = [
                item for lib, item in entries
                if (not q.get("ParentId") or lib == q["ParentId"])
                and (not q.get("IncludeItemTypes") or item["Type"] == q["IncludeItemTypes"])
                and (not q.get("Tags") or q["Tags"] in item["Tags"])
            ]
            start, limit = int(q.get("StartIndex", 0)), int(q.get("Limit", 1))
            total = len(items) if q.get("EnableTotalRecordCount") == "true" else 0
            return self._respond(200, {"Items": items[start:start + limit], "TotalRecordCount": total})

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}/jf"
            all_games = JellyEmuLibrary(JellyEmuConfig(base, "fixture-key"))
            scoped = JellyEmuLibrary(JellyEmuConfig(
                base, "fixture-key", games_id, "https://play.example.com/jellyfin",
            ))
            assert all_games.reachable()
            assert all_games.detect_plugin()["status"] == "Active"
            assert all_games.count() == 3
            assert scoped.count() == 2
            assert [g.name for g in all_games.games(limit=10)] == [
                "Fixture SNES", "Fixture multidisc", "Fixture NES",
            ]
            first, = scoped.games(limit=1)
            multidisc, = scoped.games(limit=1, offset=1)
            assert scoped.games(limit=1, offset=2) == []
            assert first.platform == "snes" and first.year == 1994
            assert first.cover == f"https://play.example.com/jellyfin/Items/{first.id}/Images/Primary"
            assert multidisc.platform == "psx" and multidisc.file_name == "Fixture multidisc"
            assert scoped.play_url(multidisc.id) == f"https://play.example.com/jellyfin/jellyemu/play/{multidisc.id}"
        finally:
            server.shutdown()
            thread.join()

    assert all(q["IncludeItemTypes"] == "Book" and q["Tags"] == "JellyEmu" for q in queries)
    assert all("fixture-key" not in str(q) for q in queries)
    assert [q.get("ParentId") for q in queries] == [None, games_id, None, games_id, games_id, games_id]
    assert all(q["Limit"] == "1" and "Fields" not in q for q in queries[:2])
    assert all(q["EnableTotalRecordCount"] == "true" for q in queries[:2])
    assert all(q["EnableTotalRecordCount"] == "false" for q in queries[2:])


def test_jellyemu_rejects_untagged_books_and_nonbooks_even_if_upstream_ignores_filters():
    """Never show unrelated media when an intermediary returns unexpected rows."""
    sess = MagicMock()
    sess.get.return_value = _mock_response({"Items": [
        {"Type": "Book", "Name": "Unrelated", "Id": "1", "Path": "/tmp/cover.png"},
        {"Type": "Video", "Name": "Trailer", "Id": "2", "Tags": ["JellyEmu"]},
        {"Type": "Book", "Name": "Tagged folder", "Id": "3", "Tags": ["JellyEmu"], "IsFolder": True},
        {"Type": "Book", "Name": "Similar tag", "Id": "4", "Tags": ["JellyEmu-other"]},
        {"Type": "Book", "Name": "Game", "Id": "5", "Tags": ["jellyemu", "NES"]},
    ]})
    library = JellyEmuLibrary(JellyEmuConfig("http://jf:8096", "key", "scope"), session=sess)
    assert [game.id for game in library.games()] == ["5"]


def test_jellyfin_api_key_uses_modern_auth_and_rejects_header_delimiters():
    """Keep configured tokens from becoming an extra header parameter."""
    import pytest

    from romarr.libraries import jellyfin_auth_headers

    token = "valid_api-key.0123+/="
    assert jellyfin_auth_headers(token) == {
        "Authorization": (
            'MediaBrowser Client="ROMarr", Device="Server", '
            'DeviceId="romarr-library", Version="1.0", Token="valid_api-key.0123+/="'
        )
    }
    for invalid in ('"' + token, token + ",Extra=x", token + "\r\nHeader: injected", "a" * 513):
        with pytest.raises(ValueError, match="^Invalid Jellyfin API key format$"):
            jellyfin_auth_headers(invalid)
    sess = MagicMock()
    lib = JellyEmuLibrary(JellyEmuConfig("http://jellyfin:8096", 'bad"token'), session=sess)
    assert not lib.reachable()
    sess.get.assert_not_called()
