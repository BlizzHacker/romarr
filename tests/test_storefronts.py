"""Tests for unified PC storefront authentication, vault, discovery, install, and launch."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from romarr.storefronts import CredentialVault, StorefrontManager


def test_credential_vault_roundtrip_and_delete(tmp_path):
    vault = CredentialVault(tmp_path)
    assert vault.has("gog") is False
    vault.set("gog", {"authenticated": True, "account": "tester"})
    assert vault.has("gog") is True
    assert vault.get("gog")["account"] == "tester"
    vault.delete("gog")
    assert vault.has("gog") is False


def test_storefront_overview_lists_all_major_stores(tmp_path):
    mgr = StorefrontManager(tmp_path)
    ov = mgr.overview()
    ids = {s["store"] for s in ov["storefronts"]}
    assert {"gog", "epic", "steam", "battlenet", "ea", "ubisoft", "amazon"}.issubset(ids)


from urllib.parse import urlsplit

def test_storefront_auth_urls(tmp_path):
    mgr = StorefrontManager(tmp_path)
    assert urlsplit(mgr.auth_url("gog")["url"]).hostname == "auth.gog.com"
    assert urlsplit(mgr.auth_url("epic")["url"]).hostname == "legendary.gl"
    assert urlsplit(mgr.auth_url("steam")["url"]).hostname == "steamcommunity.com"
    assert urlsplit(mgr.auth_url("battlenet")["url"]).hostname == "download.battle.net"


def test_storefront_unknown_raises(tmp_path):
    mgr = StorefrontManager(tmp_path)
    with pytest.raises(ValueError, match="Unknown storefront"):
        mgr.auth_url("nonexistent-store")


def test_steam_auth_install_and_launch_dry_run(tmp_path):
    mgr = StorefrontManager(tmp_path)
    with pytest.raises(ValueError, match="SteamID64"):
        mgr.authenticate("steam", {"steam_id": "123", "api_key": "abc"})
    res = mgr.authenticate("steam", {"steam_id": "76561198000000001", "api_key": "TESTKEY"})
    assert res["ok"] is True
    assert mgr.vault.has("steam")

    inst = mgr.install_game("steam", "5493900", dry_run=True)
    assert inst["ok"] is True
    assert inst["uri"] == "steam://install/5493900"

    launch = mgr.launch_game("steam", "5493900", dry_run=True)
    assert launch["ok"] is True
    assert launch["uri"] == "steam://rungameid/5493900"


def test_epic_and_gog_dry_run_install_and_launch(tmp_path):
    mgr = StorefrontManager(tmp_path)
    epic_inst = mgr.install_game("epic", "Sugar", dry_run=True)
    assert epic_inst["ok"] is True
    assert "install" in epic_inst["command"]
    assert "Sugar" in epic_inst["command"]

    gog_inst = mgr.install_game("gog", "1207658924", dry_run=True)
    assert gog_inst["ok"] is True
    assert "download" in gog_inst["command"]
    assert "1207658924" in gog_inst["command"]

    with pytest.raises(ValueError, match="Invalid game identifier"):
        mgr.install_game("epic", "bad; rm -rf /", dry_run=True)


def test_battlenet_catalog_and_dry_run(tmp_path):
    mgr = StorefrontManager(tmp_path)
    games = mgr.list_games("battlenet")
    assert games["total"] >= 10
    inst = mgr.install_game("battlenet", "d4", dry_run=True)
    assert inst["ok"] is True
    assert inst["uri"] == "battlenet://Fen"
    launch = mgr.launch_game("battlenet", "di", dry_run=True)
    assert launch["ok"] is True


def test_epic_authenticate_via_mocked_legendary(tmp_path):
    mgr = StorefrontManager(tmp_path)
    fake_proc = MagicMock(returncode=0, stdout="Successfully logged in as \"PlayerOne\"", stderr="")
    with patch("romarr.storefronts.providers.ensure_cli", return_value={"ok": True, "binary": "/bin/legendary"}), \
         patch("romarr.storefronts.providers.subprocess.run", return_value=fake_proc):
        res = mgr.authenticate("epic", {"code": "abc123def456"})
    assert res["ok"] is True
    assert res["authenticated"] is True
    assert mgr.vault.has("epic")
