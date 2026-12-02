"""Tests for Phase 3 LocalAgent and Phase 4 Wine/Proton + Proxmox VM backends."""
from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from romarr.backends import ProxmoxVMController, WineProtonRunner
from romarr.local_agent import LocalAgent


def test_local_agent_capabilities_and_save_manifest(tmp_path):
    saves = tmp_path / "tools" / "saves" / "snes"
    saves.mkdir(parents=True)
    (saves / "chrono.srm").write_bytes(b"SAVE-DATA")

    agent = LocalAgent(tmp_path, server_url="http://192.168.0.5:7878")
    caps = agent.capabilities()
    assert caps["server_connected"] is True
    assert caps["systems_total"] >= 30

    manifest = agent.save_manifest("snes")
    assert manifest["count"] == 1
    assert manifest["files"][0]["relative_path"] == "snes/chrono.srm"
    assert manifest["files"][0]["sha256"] == hashlib.sha256(b"SAVE-DATA").hexdigest()


def test_local_agent_stage_rom_and_execute_actions(tmp_path):
    payload = b"ROM-BYTES-1234"
    expected_sha = hashlib.sha256(payload).hexdigest()

    fake_resp = MagicMock()
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.iter_content.return_value = [payload]
    fake_session = MagicMock()
    fake_session.get.return_value = fake_resp

    agent = LocalAgent(tmp_path, server_url="http://192.168.0.5:7878", api_key="secret", session=fake_session)
    staged = agent.stage_rom_from_server(
        "http://192.168.0.5:7878/api/v1/download/1", "snes", "SuperMetroid.sfc", expected_sha256=expected_sha
    )
    assert staged["ok"] is True
    assert Path(staged["path"]).read_bytes() == payload

    preset_res = agent.execute_action("apply_preset", {"platform": "snes", "quality": "handheld"})
    assert preset_res["ok"] is True

    store_res = agent.execute_action("storefront_install", {"store": "steam", "app_id": "5493900", "dry_run": True})
    assert store_res["uri"] == "steam://install/5493900"

    with pytest.raises(ValueError, match="Unsupported agent action"):
        agent.execute_action("rm_rf_root", {})


def test_wine_proton_runner_prefix_recipes_and_launch_dry_run(tmp_path):
    runner = WineProtonRunner(tmp_path)
    st = runner.status()
    assert {"generic", "gog", "epic", "battlenet", "ea"}.issubset(set(st["recipes"]))

    created = runner.create_prefix("battlenet-main", recipe="battlenet", dry_run=True)
    assert created["ok"] is True
    assert created["prefix"]["recipe"] == "battlenet"
    assert "dxvk" in created["prefix"]["verbs"]

    listed = runner.list_prefixes()
    assert len(listed) == 1
    assert listed[0]["name"] == "battlenet-main"

    launch = runner.launch_windows_exe("battlenet-main", "/fake/Battle.net.exe", dry_run=True)
    assert launch["ok"] is True
    assert launch["command"][1].endswith("Battle.net.exe")

    with pytest.raises(ValueError, match="Invalid Wine prefix name"):
        runner.create_prefix("../escape", dry_run=True)


def test_proxmox_vm_controller_list_start_stop_clone_and_dispatch():
    fake_http = MagicMock()

    def fake_request(method, url, **kwargs):
        resp = MagicMock()
        if url.endswith("/nodes"):
            resp.json.return_value = {"data": [{"node": "pve", "status": "online"}]}
        elif url.endswith("/nodes/pve/qemu"):
            resp.json.return_value = {"data": [{"vmid": 200, "name": "win11-gaming", "status": "stopped", "template": 0}]}
        elif url.endswith("/status/start"):
            resp.json.return_value = {"data": "UPID:pve:start:200"}
        elif url.endswith("/status/shutdown"):
            resp.json.return_value = {"data": "UPID:pve:shutdown:200"}
        elif url.endswith("/clone"):
            resp.json.return_value = {"data": "UPID:pve:clone:201"}
        return resp

    fake_http.request.side_effect = fake_request
    fake_post_resp = MagicMock()
    fake_post_resp.json.return_value = {"ok": True, "launched": True}
    fake_http.post.return_value = fake_post_resp

    ctrl = ProxmoxVMController("192.168.0.5", "root@pam!romarr", "tokensecret", session=fake_http)
    assert ctrl.list_nodes()[0]["node"] == "pve"
    assert ctrl.list_vms("pve")[0]["vmid"] == 200
    assert ctrl.start_vm("pve", 200)["upid"] == "UPID:pve:start:200"
    assert ctrl.stop_vm("pve", 200)["upid"] == "UPID:pve:shutdown:200"
    assert ctrl.clone_gaming_vm("pve", 900, 201, "win11-guest")["new_vmid"] == 201
    assert ctrl.dispatch_to_vm_agent("http://192.168.0.99:6868", "storefront_launch", {"store": "battlenet", "app_id": "d4"})["ok"] is True
