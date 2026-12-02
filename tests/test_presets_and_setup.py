"""Tests for universal system presets, one-click emulator setup, and safe game launching."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from romarr import emulators, libretro, presets, runtime_setup


def test_every_profile_references_valid_core_and_emulator():
    """Every system profile must reference real libretro cores and EmulatorHub slugs."""
    core_ids = {item["id"] for item in libretro.metadata()["items"]}
    emu_ids = {row[0] for row in emulators.CATALOG}
    assert len(presets.SYSTEM_PROFILES) >= 30
    for slug, profile in presets.SYSTEM_PROFILES.items():
        assert profile["platform"] == slug
        assert profile["system_name"]
        assert profile["preferred_mode"] in ("retroarch", "standalone")
        if profile.get("libretro_core"):
            assert profile["libretro_core"] in core_ids, f"{slug} core {profile['libretro_core']} missing"
        if profile.get("standalone_emulator"):
            assert profile["standalone_emulator"] in emu_ids, f"{slug} emu {profile['standalone_emulator']} missing"


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("psx", "ps1"),
        ("playstation", "ps1"),
        ("megadrive", "genesis"),
        ("gc", "gamecube"),
        ("ngc", "gamecube"),
        ("nintendo-64", "n64"),
        ("snes", "snes"),
        ("gba", "gba"),
    ],
)
def test_resolve_platform_aliases(alias, canonical):
    profile = presets.resolve_system(alias)
    assert profile["platform"] == canonical


def test_resolve_unknown_platform_raises():
    with pytest.raises(ValueError, match="Unsupported system"):
        presets.resolve_system("totally-fake-console-99")


def test_apply_preset_invalid_quality_raises(tmp_path):
    with pytest.raises(ValueError, match="Unknown quality preset"):
        presets.apply_preset(tmp_path, "snes", quality="ultra-mega-42k")


def test_apply_preset_retroarch_writes_wired_config(tmp_path):
    result = presets.apply_preset(tmp_path, "snes", quality="high_res", fullscreen=True)
    assert result["ok"] is True
    assert result["platform"] == "snes"
    assert result["emulator"] == "retroarch"
    cfg_path = Path(result["config_files"][0])
    assert cfg_path.is_file()
    text = cfg_path.read_text(encoding="utf-8")
    assert 'system_directory = "' in text
    assert 'savefile_directory = "' in text
    assert 'video_fullscreen = "true"' in text
    assert 'input_autodetect_enable = "true"' in text


@pytest.mark.parametrize(
    ("platform_slug", "expected_emu", "expected_snippet"),
    [
        ("ps2", "pcsx2", "Bios ="),
        ("gamecube", "dolphin", "InternalResolution ="),
        ("ps1", "duckstation", "SearchDirectory ="),
        ("psp", "ppsspp", "InternalResolution ="),
        ("gba", "mgba", "savegamePath="),
        ("nds", "melonds", "BIOS7Path ="),
        ("ps3", "rpcs3", "Renderer:"),
        ("dos", "dosbox-x", "cycles=auto"),
        ("scummvm", "scummvm", "savepath="),
        ("wiiu", "cemu", "<Graphic>"),
    ],
)
def test_apply_preset_standalone_emulators(tmp_path, platform_slug, expected_emu, expected_snippet):
    result = presets.apply_preset(
        tmp_path,
        platform_slug,
        quality="recommended",
        emulator_override=expected_emu,
    )
    assert result["ok"] is True
    assert result["emulator"] == expected_emu
    assert result["config_files"]
    combined = "\n".join(Path(p).read_text(encoding="utf-8") for p in result["config_files"])
    assert expected_snippet in combined


def test_bios_readiness_detects_missing_and_present(tmp_path):
    result = presets.apply_preset(tmp_path, "ps2", emulator_override="pcsx2")
    assert result["bios"]["required"]
    assert result["bios"]["ready"] is False

    bios_dir = Path(result["bios"]["directory"])
    bios_dir.mkdir(parents=True, exist_ok=True)
    (bios_dir / "scph39001.bin").write_bytes(b"\x00" * 16)

    result2 = presets.apply_preset(tmp_path, "ps2", emulator_override="pcsx2")
    assert result2["bios"]["ready"] is True
    assert result2["bios"]["missing"] == []


def test_runtime_setup_list_and_readiness(tmp_path):
    mgr = runtime_setup.RuntimeSetupManager(tmp_path)
    listing = mgr.list_systems()
    assert listing["total"] >= 30
    snes = next(item for item in listing["systems"] if item["platform"] == "snes")
    assert snes["status"] == "needs_setup"
    assert snes["preset_applied"] is False


def test_runtime_setup_find_portable_emulator_binary(tmp_path):
    app_dir = tmp_path / "tools" / "emulators" / "mgba" / "0.10.3-abcdef123456" / "app"
    app_dir.mkdir(parents=True)
    exe = app_dir / ("mGBA.exe" if runtime_setup.IS_WINDOWS else "mGBA.AppImage")
    exe.write_bytes(b"binary")
    (app_dir.parent / "romarr-install.json").write_text(json.dumps({"project": "mgba"}), encoding="utf-8")

    mgr = runtime_setup.RuntimeSetupManager(tmp_path)
    found = mgr.find_emulator_binary("mgba")
    assert found == exe


def test_setup_system_retroarch_mode_installs_core_and_applies_preset(tmp_path):
    fake_emu_hub = MagicMock()
    fake_emu_hub.entry.return_value = {"id": "retroarch"}
    fake_emu_hub.release.return_value = {
        "id": "retroarch",
        "assets": [{"name": "RetroArch-win64.zip", "sha256": "a" * 64, "installable": True}],
    }
    fake_emu_hub.install.return_value = {"ok": True, "path": str(tmp_path / "tools/emulators/retroarch/1.0/app")}

    fake_core_hub = MagicMock()
    fake_core_hub.install.return_value = {"ok": True, "id": "snes9x_libretro"}

    mgr = runtime_setup.RuntimeSetupManager(tmp_path, emulator_hub=fake_emu_hub, core_hub=fake_core_hub)
    res = mgr.setup_system("snes", quality="recommended", install_binary=True, install_core=True)

    assert res["ok"] is True
    assert res["platform"] == "snes"
    fake_core_hub.install.assert_called_once_with("snes9x_libretro", scanner=None)
    assert res["preset"]["ok"] is True
    assert Path(res["preset"]["config_files"][0]).is_file()


def test_build_launch_command_and_dry_run_standalone(tmp_path):
    app_dir = tmp_path / "tools" / "emulators" / "dolphin" / "2409-1234567890ab" / "app"
    app_dir.mkdir(parents=True)
    exe = app_dir / ("Dolphin.exe" if runtime_setup.IS_WINDOWS else "Dolphin.AppImage")
    exe.write_bytes(b"binary")
    (app_dir.parent / "romarr-install.json").write_text(json.dumps({"project": "dolphin"}), encoding="utf-8")

    rom = tmp_path / "Mario Kart Double Dash.rvz"
    rom.write_bytes(b"RVZ\x01")

    mgr = runtime_setup.RuntimeSetupManager(tmp_path)
    presets.apply_preset(tmp_path, "gamecube", emulator_override="dolphin")
    cmd_info = mgr.build_launch_command("gamecube", rom, prefer_standalone=True)
    assert cmd_info["command"][0] == str(exe)
    assert str(rom) in cmd_info["command"]

    dry = mgr.launch_game("gamecube", rom, prefer_standalone=True, dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["launched"] is False

    fake_proc = MagicMock(pid=4242)
    with patch("romarr.runtime_setup.subprocess.Popen", return_value=fake_proc) as popen:
        live = mgr.launch_game("gamecube", rom, prefer_standalone=True, dry_run=False)
    assert live["ok"] is True
    assert live["launched"] is True
    assert live["pid"] == 4242
    popen.assert_called_once()
    assert popen.call_args.kwargs.get("shell") is False


def test_build_launch_command_rejects_missing_rom(tmp_path):
    mgr = runtime_setup.RuntimeSetupManager(tmp_path)
    with pytest.raises(FileNotFoundError, match="ROM file not found"):
        mgr.build_launch_command("snes", tmp_path / "nonexistent.sfc")
