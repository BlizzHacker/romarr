"""Tests for upgraded AI Chat agent tools covering all ROMarr features and plugins."""
from __future__ import annotations

import json
from pathlib import Path

from romarr import chat_agent
from romarr.app import ROMarr


def test_chat_agent_exposes_full_feature_and_plugin_toolset():
    names = {t["name"] for t in chat_agent.tools()}
    expected = {
        "library_doctor_scan",
        "revision_upgrades_scan",
        "audit_status",
        "start_library_audit",
        "igir_status",
        "igir_preview",
        "system_health_report",
        "list_libraries",
        "list_emulators",
        "plugin_hub_status",
        "plugin_detail",
        "manage_plugin",
        "add_unofficial_catalog",
        "run_plugin_search",
        "retroachievements_status",
        "save_sync_status",
        "switch_updates_status",
        "netplay_invites",
        "discover_community",
    }
    missing = expected - names
    assert not missing, f"Missing AI chat tools: {sorted(missing)}"

    # Destructive / state-changing tools must still require user confirmation
    by_name = {t["name"]: t for t in chat_agent.tools()}
    assert by_name["start_library_audit"]["confirm"] == "write"
    assert by_name["add_unofficial_catalog"]["confirm"] == "write"
    assert "repair" in by_name["manage_plugin"]["parameters"]["properties"]["action"]["enum"]
    assert "update" in by_name["manage_plugin"]["parameters"]["properties"]["action"]["enum"]


def test_chat_agent_new_readonly_tools_execute_cleanly(tmp_path: Path):
    lib = tmp_path / "library"
    (lib / "snes").mkdir(parents=True)
    (lib / "snes" / "Super Mario World (USA).sfc").write_bytes(b"\x00" * 512)
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "data"), "ROMARR_LIBRARY_DIR": str(lib)}, defer_dats=True)
    svc.library = lib

    by_name = {t["name"]: t for t in chat_agent.tools()}
    for tool_name, args in [
        ("library_doctor_scan", {}),
        ("audit_status", {}),
        ("igir_status", {}),
        ("igir_preview", {"prefer_revision": "owned", "platform": "arcade"}),
        ("list_libraries", {}),
        ("retroachievements_status", {}),
        ("netplay_invites", {}),
    ]:
        ok, text = chat_agent.execute(svc, by_name[tool_name], args, "owner")
        assert ok, f"{tool_name} failed: {text}"
        parsed = json.loads(text)
        assert isinstance(parsed, dict)
