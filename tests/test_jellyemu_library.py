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
        _mock_response({"TotalRecordCount": 2}),
        _mock_response({
            "Items": [
                {
                    "Id": "abc123",
                    "Name": "Super Metroid",
                    "Type": "Game",
                    "Path": "/roms/SNES/Super Metroid (USA).sfc",
                    "ImageTags": {"Primary": "tag1"},
                    "Genres": ["Action", "Adventure"],
                    "ProductionYear": 1994,
                    "CommunityRating": 9.6,
                    "PremiereDate": "1994-03-19T00:00:00Z",
                    "DateCreated": "2026-12-01T12:00:00Z",
                    "Studios": [{"Name": "Nintendo"}],
                    "Tags": ["SNES"],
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
    assert lib.count() == 2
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
