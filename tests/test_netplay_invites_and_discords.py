"""Offline tests for full-suite Netplay Invitations and Discover Discords plugin bridge."""

from __future__ import annotations

import json
import shutil
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from romarr.app import ROMarr, make_handler
from romarr.netplay_invites import (
    SESSION_TYPES,
    NetplayInviteStore,
    query_discover_discords_plugin,
    render_public_invite_html,
)
from romarr.ui import page


def test_all_eight_session_types_and_invite_lifecycle(tmp_path):
    store = NetplayInviteStore(tmp_path / "invites.json")
    assert len(SESSION_TYPES) == 8

    for st in SESSION_TYPES:
        inv = store.create_invite(
            game=f"Test Game ({st['short']})",
            session_type=st["id"],
            platform="gamecube",
            host_name="Wade",
            room_code="ROOM1234",
            join_url="https://parsec.app/g/demo",
            discord_url="https://discord.gg/dolphin-emu",
            max_players=3,
        )
        assert inv["session_type"] == st["id"]
        assert inv["going_count"] == 1
        assert "discord.gg/dolphin-emu" in inv["discord_message"]

    # RSVP up to max_players, then reject when full
    first = store.list_invites()[0]
    updated = store.rsvp(first["id"], player_name="Alex", status="in_lobby")
    assert updated["going_count"] == 2
    assert updated["in_lobby_count"] == 1
    store.rsvp(first["id"], player_name="Sam", status="going")
    with pytest.raises(ValueError, match="full"):
        store.rsvp(first["id"], player_name="ExtraPlayer", status="going")

    # Status transition + delete
    live = store.update_status(first["id"], "live")
    assert live["status"] == "live"
    assert store.delete_invite(first["id"]) is True
    assert store.delete_invite(first["id"]) is False


def test_public_invite_html_escapes_xss_and_sanitizes_urls(tmp_path):
    store = NetplayInviteStore(tmp_path / "invites.json")
    inv = store.create_invite(
        game='<script>alert(1)</script> Melee',
        session_type="dolphin",
        join_url="javascript:alert(1)",
        discord_url="javascript:evil()",
        note="<b>bold</b>",
    )
    assert inv["join_url"] == ""
    assert inv["discord_url"] == ""
    doc = render_public_invite_html(inv)
    assert "<script>alert(1)</script>" not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc


def test_http_netplay_invites_public_rsvp_and_discords_plugin(tmp_path, monkeypatch):
    # Stage the discover-discords plugin into a temp ROM_HUB_HOME
    hub_home = tmp_path / "rom-hub"
    plugin_dst = hub_home / "plugins" / "discover-discords"
    (plugin_dst / "discover_discords").mkdir(parents=True)
    (plugin_dst / "discover_discords" / "directory.py").write_text(
        "def find_discords(**kw):\n"
        "    return {'ok': True, 'plugin': 'discover-discords', 'results': ["
        "{'slug': 'project-slippi', 'name': 'Project Slippi', 'url': 'https://discord.gg/YRzDxT5', 'category': 'franchise', 'netplay': True}"
        "], 'categories': ['franchise', 'netplay']}\n"
        "def for_library(games, limit=15):\n"
        "    return {'ok': True, 'games_analyzed': len(games), 'results': []}\n",
        encoding="utf-8",
    )

    import romarr.hub as hub_mod
    monkeypatch.setattr(hub_mod, "HOME", hub_home)

    service = ROMarr({
        "ROMARR_DATA": str(tmp_path / "state.json"),
        "ROMARR_API_KEY": "secretkey",
    })
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        def call(path, method="GET", payload=None, auth=True):
            req = urllib.request.Request(f"{base}{path}", method=method)
            if auth:
                req.add_header("X-Api-Key", "secretkey")
            if payload is not None:
                req.add_header("Content-Type", "application/json")
                req.data = json.dumps(payload).encode()
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read()

        # 1. Discover Discords API returns real game matches from installed plugin
        code, raw = call("/api/v1/discords/discover?game=Super+Smash+Bros.+Melee&platform=gamecube")
        assert code == 200
        dd = json.loads(raw)
        assert dd["installed"] is True
        slugs = [r["slug"] for r in dd["results"]]
        assert "project-slippi" in slugs

        # 2. Netplay session types
        code, raw = call("/api/v1/netplay/types")
        assert code == 200
        assert len(json.loads(raw)["types"]) == 8

        # 3. Create invite
        code, raw = call("/api/v1/netplay/invites", method="POST", payload={
            "game": "Super Smash Bros. Melee",
            "platform": "gamecube",
            "session_type": "dolphin",
            "room_code": "A1B2C3D4",
            "discord_url": "https://discord.gg/YRzDxT5",
            "max_players": 4,
        })
        assert code == 200
        inv = json.loads(raw)["invite"]
        tok = inv["token"]

        # 4. Friend opens public invite page WITHOUT admin API key
        code, html_bytes = call(f"/netplay/invite/{tok}", auth=False)
        assert code == 200
        assert b"Super Smash Bros. Melee" in html_bytes

        # 5. Friend RSVPs via public token endpoint WITHOUT admin API key
        code, raw = call(f"/api/v1/netplay/public/{tok}/rsvp", method="POST", payload={
            "player_name": "FriendOne",
            "status": "in_lobby",
            "note": "Ready on Slippi",
        }, auth=False)
        assert code == 200
        assert json.loads(raw)["invite"]["going_count"] == 2
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_ui_exposes_netplay_suite_and_discover_discords():
    html = page()
    for elem in ("np-suite-card", "np-type", "np-create", "dd-card", "dd-search", "dd-library"):
        assert elem in html, f"missing {elem} in UI"
