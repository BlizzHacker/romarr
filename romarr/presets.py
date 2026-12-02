"""Universal system profiles and out-of-the-box emulator configuration presets."""
from __future__ import annotations

import json
import os
import platform
import tempfile
from pathlib import Path
from typing import Any

QUALITY_PRESETS: dict[str, dict[str, Any]] = {
    "recommended": {
        "label": "Recommended",
        "description": "Balanced sharpness, smooth frame pacing, and automatic GPU/controller defaults.",
        "resolution_scale": 2,
        "integer_scaling": False,
        "vsync": True,
        "run_ahead": False,
        "pgxp": True,
        "async_shaders": True,
    },
    "performance": {
        "label": "Performance",
        "description": "Native resolution and low-overhead settings for older or integrated GPUs.",
        "resolution_scale": 1,
        "integer_scaling": False,
        "vsync": True,
        "run_ahead": False,
        "pgxp": False,
        "async_shaders": True,
    },
    "high_res": {
        "label": "High-Res (4K / Upscaled)",
        "description": "3x–4x internal rendering scale with enhanced geometry and texture filtering.",
        "resolution_scale": 4,
        "integer_scaling": False,
        "vsync": True,
        "run_ahead": True,
        "pgxp": True,
        "async_shaders": True,
    },
    "handheld": {
        "label": "Handheld / Crisp Pixels",
        "description": "Integer scaling, crisp pixel grid, and battery-friendly frame pacing.",
        "resolution_scale": 1,
        "integer_scaling": True,
        "vsync": True,
        "run_ahead": False,
        "pgxp": False,
        "async_shaders": True,
    },
}

# Canonical system registry: 32 systems covering classic consoles, handhelds, arcade, and retro PCs.
SYSTEM_PROFILES: dict[str, dict[str, Any]] = {
    "nes": {
        "platform": "nes",
        "system_name": "Nintendo Entertainment System",
        "preferred_mode": "retroarch",
        "libretro_core": "fceumm_libretro",
        "standalone_emulator": "mesen",
        "extensions": (".nes", ".unf", ".fds", ".zip"),
        "required_bios": (),
        "optional_bios": ("disksys.rom",),
    },
    "snes": {
        "platform": "snes",
        "system_name": "Super Nintendo Entertainment System",
        "preferred_mode": "retroarch",
        "libretro_core": "snes9x_libretro",
        "standalone_emulator": "snes9x",
        "extensions": (".sfc", ".smc", ".bs", ".zip"),
        "required_bios": (),
        "optional_bios": (),
    },
    "n64": {
        "platform": "n64",
        "system_name": "Nintendo 64",
        "preferred_mode": "retroarch",
        "libretro_core": "mupen64plus_next_libretro",
        "standalone_emulator": "rmg",
        "extensions": (".z64", ".n64", ".v64", ".zip"),
        "required_bios": (),
        "optional_bios": (),
    },
    "gb": {
        "platform": "gb",
        "system_name": "Game Boy",
        "preferred_mode": "retroarch",
        "libretro_core": "gambatte_libretro",
        "standalone_emulator": "sameboy",
        "extensions": (".gb", ".zip"),
        "required_bios": (),
        "optional_bios": ("gb_bios.bin",),
    },
    "gbc": {
        "platform": "gbc",
        "system_name": "Game Boy Color",
        "preferred_mode": "retroarch",
        "libretro_core": "gambatte_libretro",
        "standalone_emulator": "sameboy",
        "extensions": (".gbc", ".zip"),
        "required_bios": (),
        "optional_bios": ("gbc_bios.bin",),
    },
    "gba": {
        "platform": "gba",
        "system_name": "Game Boy Advance",
        "preferred_mode": "retroarch",
        "libretro_core": "mgba_libretro",
        "standalone_emulator": "mgba",
        "extensions": (".gba", ".zip"),
        "required_bios": (),
        "optional_bios": ("gba_bios.bin",),
    },
    "nds": {
        "platform": "nds",
        "system_name": "Nintendo DS",
        "preferred_mode": "retroarch",
        "libretro_core": "melonds_libretro",
        "standalone_emulator": "melonds",
        "extensions": (".nds", ".zip"),
        "required_bios": (),
        "optional_bios": ("bios7.bin", "bios9.bin", "firmware.bin"),
    },
    "3ds": {
        "platform": "3ds",
        "system_name": "Nintendo 3DS",
        "preferred_mode": "standalone",
        "libretro_core": "citra_libretro",
        "standalone_emulator": "azahar",
        "extensions": (".3ds", ".cci", ".cxi", ".cia"),
        "required_bios": (),
        "optional_bios": (),
    },
    "gamecube": {
        "platform": "gamecube",
        "system_name": "Nintendo GameCube",
        "preferred_mode": "standalone",
        "libretro_core": "dolphin_libretro",
        "standalone_emulator": "dolphin",
        "extensions": (".rvz", ".iso", ".gcm", ".ciso", ".gcz"),
        "required_bios": (),
        "optional_bios": (),
    },
    "wii": {
        "platform": "wii",
        "system_name": "Nintendo Wii",
        "preferred_mode": "standalone",
        "libretro_core": "dolphin_libretro",
        "standalone_emulator": "dolphin",
        "extensions": (".rvz", ".wbfs", ".iso", ".wia"),
        "required_bios": (),
        "optional_bios": (),
    },
    "wiiu": {
        "platform": "wiiu",
        "system_name": "Nintendo Wii U",
        "preferred_mode": "standalone",
        "libretro_core": "",
        "standalone_emulator": "cemu",
        "extensions": (".wua", ".wux", ".wud", ".rpx"),
        "required_bios": (),
        "optional_bios": ("keys.txt",),
    },
    "switch": {
        "platform": "switch",
        "system_name": "Nintendo Switch",
        "preferred_mode": "standalone",
        "libretro_core": "",
        "standalone_emulator": "ryubing",
        "extensions": (".nsp", ".xci", ".nca"),
        "required_bios": ("prod.keys",),
        "optional_bios": ("title.keys",),
    },
    "ps1": {
        "platform": "ps1",
        "system_name": "Sony PlayStation",
        "preferred_mode": "retroarch",
        "libretro_core": "swanstation_libretro",
        "standalone_emulator": "duckstation",
        "extensions": (".chd", ".cue", ".bin", ".pbp", ".m3u"),
        "required_bios": ("scph5501.bin",),
        "optional_bios": ("scph5500.bin", "scph5502.bin"),
    },
    "ps2": {
        "platform": "ps2",
        "system_name": "Sony PlayStation 2",
        "preferred_mode": "standalone",
        "libretro_core": "pcsx2_libretro",
        "standalone_emulator": "pcsx2",
        "extensions": (".chd", ".iso", ".cso", ".gz"),
        "required_bios": ("scph39001.bin",),
        "optional_bios": ("scph70012.bin", "SCPH-70004_BIOS_V12_EUR_200.BIN"),
    },
    "ps3": {
        "platform": "ps3",
        "system_name": "Sony PlayStation 3",
        "preferred_mode": "standalone",
        "libretro_core": "",
        "standalone_emulator": "rpcs3",
        "extensions": (".pkg", ".iso", ".bin"),
        "required_bios": ("PS3UPDAT.PUP",),
        "optional_bios": (),
    },
    "psp": {
        "platform": "psp",
        "system_name": "PlayStation Portable",
        "preferred_mode": "standalone",
        "libretro_core": "ppsspp_libretro",
        "standalone_emulator": "ppsspp",
        "extensions": (".chd", ".iso", ".cso", ".pbp"),
        "required_bios": (),
        "optional_bios": (),
    },
    "vita": {
        "platform": "vita",
        "system_name": "PlayStation Vita",
        "preferred_mode": "standalone",
        "libretro_core": "",
        "standalone_emulator": "vita3k",
        "extensions": (".vpk", ".zip"),
        "required_bios": ("PSP2UPDAT.PUP",),
        "optional_bios": (),
    },
    "genesis": {
        "platform": "genesis",
        "system_name": "Sega Genesis / Mega Drive",
        "preferred_mode": "retroarch",
        "libretro_core": "genesis_plus_gx_libretro",
        "standalone_emulator": "ares",
        "extensions": (".md", ".gen", ".bin", ".smd", ".zip"),
        "required_bios": (),
        "optional_bios": (),
    },
    "sms": {
        "platform": "sms",
        "system_name": "Sega Master System",
        "preferred_mode": "retroarch",
        "libretro_core": "genesis_plus_gx_libretro",
        "standalone_emulator": "gearsystem",
        "extensions": (".sms", ".zip"),
        "required_bios": (),
        "optional_bios": (),
    },
    "gamegear": {
        "platform": "gamegear",
        "system_name": "Sega Game Gear",
        "preferred_mode": "retroarch",
        "libretro_core": "genesis_plus_gx_libretro",
        "standalone_emulator": "gearsystem",
        "extensions": (".gg", ".zip"),
        "required_bios": (),
        "optional_bios": (),
    },
    "saturn": {
        "platform": "saturn",
        "system_name": "Sega Saturn",
        "preferred_mode": "retroarch",
        "libretro_core": "mednafen_saturn_libretro",
        "standalone_emulator": "ymir",
        "extensions": (".chd", ".cue", ".m3u"),
        "required_bios": ("sega_101.bin",),
        "optional_bios": ("mpr-17933.bin",),
    },
    "dreamcast": {
        "platform": "dreamcast",
        "system_name": "Sega Dreamcast",
        "preferred_mode": "retroarch",
        "libretro_core": "flycast_libretro",
        "standalone_emulator": "flycast",
        "extensions": (".chd", ".cdi", ".gdi", ".m3u"),
        "required_bios": (),
        "optional_bios": ("dc_boot.bin", "dc_flash.bin"),
    },
    "xbox": {
        "platform": "xbox",
        "system_name": "Microsoft Xbox",
        "preferred_mode": "standalone",
        "libretro_core": "",
        "standalone_emulator": "xemu",
        "extensions": (".xiso", ".iso"),
        "required_bios": ("mcpx_1.0.bin", "Complex_4627v1.03.bin"),
        "optional_bios": (),
    },
    "xbox360": {
        "platform": "xbox360",
        "system_name": "Microsoft Xbox 360",
        "preferred_mode": "standalone",
        "libretro_core": "",
        "standalone_emulator": "xenia",
        "extensions": (".iso", ".xex", ".zar"),
        "required_bios": (),
        "optional_bios": (),
    },
    "xboxseries": {
        "platform": "xboxseries",
        "system_name": "Microsoft Xbox Series X|S",
        "preferred_mode": "standalone",
        "libretro_core": "",
        "standalone_emulator": "darner",
        "extensions": (".xvc", ".iso"),
        "required_bios": (),
        "optional_bios": (),
    },
    "arcade": {
        "platform": "arcade",
        "system_name": "Arcade (FBNeo / MAME)",
        "preferred_mode": "retroarch",
        "libretro_core": "fbneo_libretro",
        "standalone_emulator": "mame",
        "extensions": (".zip", ".7z"),
        "required_bios": (),
        "optional_bios": ("neogeo.zip",),
    },
    "neogeo": {
        "platform": "neogeo",
        "system_name": "SNK Neo Geo",
        "preferred_mode": "retroarch",
        "libretro_core": "fbneo_libretro",
        "standalone_emulator": "fbneo",
        "extensions": (".zip", ".7z"),
        "required_bios": ("neogeo.zip",),
        "optional_bios": (),
    },
    "pce": {
        "platform": "pce",
        "system_name": "PC Engine / TurboGrafx-16",
        "preferred_mode": "retroarch",
        "libretro_core": "mednafen_pce_fast_libretro",
        "standalone_emulator": "ares",
        "extensions": (".pce", ".chd", ".cue", ".zip"),
        "required_bios": (),
        "optional_bios": ("syscard3.pce",),
    },
    "atari2600": {
        "platform": "atari2600",
        "system_name": "Atari 2600",
        "preferred_mode": "retroarch",
        "libretro_core": "stella_libretro",
        "standalone_emulator": "stella",
        "extensions": (".a26", ".bin", ".zip"),
        "required_bios": (),
        "optional_bios": (),
    },
    "dos": {
        "platform": "dos",
        "system_name": "MS-DOS",
        "preferred_mode": "retroarch",
        "libretro_core": "dosbox_pure_libretro",
        "standalone_emulator": "dosbox-x",
        "extensions": (".zip", ".dosz", ".exe", ".com", ".bat", ".conf"),
        "required_bios": (),
        "optional_bios": (),
    },
    "scummvm": {
        "platform": "scummvm",
        "system_name": "ScummVM Adventures",
        "preferred_mode": "standalone",
        "libretro_core": "scummvm_libretro",
        "standalone_emulator": "scummvm",
        "extensions": (".scummvm", ".zip"),
        "required_bios": (),
        "optional_bios": (),
    },
    "c64": {
        "platform": "c64",
        "system_name": "Commodore 64",
        "preferred_mode": "retroarch",
        "libretro_core": "vice_x64_libretro",
        "standalone_emulator": "vice",
        "extensions": (".d64", ".t64", ".prg", ".crt", ".zip"),
        "required_bios": (),
        "optional_bios": (),
    },
    "amiga": {
        "platform": "amiga",
        "system_name": "Commodore Amiga",
        "preferred_mode": "retroarch",
        "libretro_core": "puae_libretro",
        "standalone_emulator": "fs-uae",
        "extensions": (".adf", ".lha", ".hdf", ".zip"),
        "required_bios": ("kick34005.A500",),
        "optional_bios": ("kick40068.A1200",),
    },
}

PLATFORM_ALIASES: dict[str, str] = {
    "psx": "ps1",
    "playstation": "ps1",
    "ps": "ps1",
    "playstation-2": "ps2",
    "playstation-3": "ps3",
    "psvita": "vita",
    "megadrive": "genesis",
    "md": "genesis",
    "sega-genesis": "genesis",
    "gg": "gamegear",
    "master-system": "sms",
    "gc": "gamecube",
    "ngc": "gamecube",
    "nintendo-64": "n64",
    "super-nintendo": "snes",
    "sfc": "snes",
    "famicom": "nes",
    "nintendo-ds": "nds",
    "ds": "nds",
    "nintendo-3ds": "3ds",
    "n3ds": "3ds",
    "wii-u": "wiiu",
    "turbografx16": "pce",
    "tg16": "pce",
    "pcengine": "pce",
    "msdos": "dos",
    "mame": "arcade",
    "fbneo": "arcade",
    "dc": "dreamcast",
}


def get_directories(data_dir: Path) -> dict[str, Any]:
    """Return configured or default directories for BIOS, saves, emulators, and ROMs."""
    tools_root = Path(data_dir) / "tools"
    defaults = {
        "bios_dir": str((tools_root / "retroarch" / "system").resolve()),
        "saves_dir": str((tools_root / "saves").resolve()),
        "emulators_dir": str((tools_root / "emulators").resolve()),
        "scan_folders": [],
        "discovered_emulators": {},
    }
    cfg_path = tools_root / "presets" / "directories.json"
    if cfg_path.is_file():
        try:
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                return {**defaults, **{k: v for k, v in saved.items() if v is not None}}
        except (OSError, ValueError):
            pass
    return defaults


def _safe_user_dir(raw: str, data_dir: Path) -> str:
    """Validate a user-supplied directory path stays within ROMarr data or user home."""
    cleaned = str(raw or "").strip()
    if not cleaned or "\x00" in cleaned or ".." in Path(cleaned).parts:
        raise ValueError("Invalid directory path")
    resolved = os.path.normpath(os.path.realpath(os.path.expanduser(cleaned)))
    allowed = [os.path.realpath(str(data_dir)), os.path.realpath(str(Path.home()))]
    if not any(resolved == base or resolved.startswith(base + os.sep) for base in allowed):
        raise ValueError("Directory must reside inside ROMarr data or user home folder")
    return resolved


def save_directories(data_dir: Path, updates: dict[str, Any]) -> dict[str, Any]:
    """Persist user-configured BIOS, saves, emulators, and scan directories."""
    current = get_directories(data_dir)
    merged = dict(current)
    for key in ("bios_dir", "saves_dir", "emulators_dir"):
        val = str(updates.get(key) or "").strip()
        if val:
            merged[key] = _safe_user_dir(val, data_dir)
    if isinstance(updates.get("scan_folders"), list):
        merged["scan_folders"] = [_safe_user_dir(str(p), data_dir) for p in updates["scan_folders"] if str(p).strip()]
    if isinstance(updates.get("discovered_emulators"), dict):
        merged["discovered_emulators"] = {**current.get("discovered_emulators", {}), **updates["discovered_emulators"]}
    presets_root = (Path(data_dir) / "tools" / "presets").resolve()
    presets_root.mkdir(parents=True, exist_ok=True)
    _write_atomic(presets_root / "directories.json", json.dumps(merged, indent=2) + "\n")
    return merged


def available_emulators_for(profile: dict[str, Any]) -> list[dict[str, str]]:
    """Return selectable emulator options for a system profile."""
    opts: list[dict[str, str]] = []
    if profile.get("libretro_core"):
        opts.append({"id": "retroarch", "label": f"RetroArch ({profile['libretro_core'].removesuffix('_libretro')})"})
    if profile.get("standalone_emulator"):
        emu = str(profile["standalone_emulator"])
        opts.append({"id": emu, "label": f"{emu} (standalone)"})
    extras: dict[str, list[tuple[str, str]]] = {
        "nes": [("fceux", "FCEUX (standalone)"), ("ares", "ares (standalone)")],
        "snes": [("bsnes", "bsnes (standalone)"), ("mesen", "Mesen (standalone)")],
        "n64": [("simple64", "simple64 (standalone)"), ("ares", "ares (standalone)")],
        "gba": [("vbam", "VBA-M (standalone)"), ("skyemu", "SkyEmu (standalone)")],
        "nds": [("desmume", "DeSmuME (standalone)")],
        "switch": [("eden", "Eden (standalone)"), ("citron", "Citron (standalone)")],
        "ps2": [("play", "Play! (standalone)")],
        "xbox360": [("xenia-canary", "Xenia Canary (standalone)")],
        "saturn": [("kronos", "Kronos (standalone)")],
        "dos": [("dosbox-staging", "DOSBox Staging (standalone)")],
    }
    seen = {o["id"] for o in opts}
    for eid, label in extras.get(profile["platform"], []):
        if eid not in seen:
            opts.append({"id": eid, "label": label})
            seen.add(eid)
    return opts


def resolve_system(platform_slug: str) -> dict[str, Any]:
    """Resolve a platform name or alias to its canonical immutable system profile."""
    raw = str(platform_slug or "").strip().lower().replace("_", "-")
    canonical = PLATFORM_ALIASES.get(raw, raw)
    profile = SYSTEM_PROFILES.get(canonical)
    if not profile:
        raise ValueError(f"Unsupported system: {platform_slug}")
    return dict(profile)


def _posix_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/")


def _write_atomic(target: Path, content: str) -> Path:
    """Write text atomically to avoid partial or corrupted config files."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".preset-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_name, target)
    finally:
        Path(tmp_name).unlink(missing_ok=True)
    return target


def _default_video_driver() -> str:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        return "d3d12"
    if sys_name == "darwin":
        return "metal"
    return "vulkan"


def check_bios_readiness(profile: dict[str, Any], bios_dir: Path) -> dict[str, Any]:
    """Check whether required and optional BIOS files exist in the shared BIOS directory."""
    bios_dir.mkdir(parents=True, exist_ok=True)
    existing = {p.name.casefold(): p for p in bios_dir.rglob("*") if p.is_file() and p.stat().st_size > 0}
    required = list(profile.get("required_bios") or ())
    optional = list(profile.get("optional_bios") or ())
    missing = [name for name in required if name.casefold() not in existing]
    present = [name for name in required + optional if name.casefold() in existing]
    return {
        "directory": str(bios_dir.resolve()),
        "required": required,
        "optional": optional,
        "present": present,
        "missing": missing,
        "ready": len(missing) == 0,
    }


def _generate_retroarch_files(
    root: Path, bios_dir: Path, saves_dir: Path, q: dict[str, Any], fullscreen: bool
) -> list[Path]:
    ra_root = root / "retroarch"
    cores_dir = ra_root / "cores"
    states_dir = ra_root / "states"
    autoconfig_dir = ra_root / "autoconfig"
    for d in (cores_dir, bios_dir, saves_dir, states_dir, autoconfig_dir):
        d.mkdir(parents=True, exist_ok=True)

    driver = _default_video_driver()
    lines = [
        f'video_driver = "{driver}"',
        f'libretro_directory = "{_posix_path(cores_dir)}"',
        f'system_directory = "{_posix_path(bios_dir)}"',
        f'savefile_directory = "{_posix_path(saves_dir)}"',
        f'savestate_directory = "{_posix_path(states_dir)}"',
        f'joypad_autoconfig_dir = "{_posix_path(autoconfig_dir)}"',
        f'video_fullscreen = "{"true" if fullscreen else "false"}"',
        f'video_vsync = "{"true" if q["vsync"] else "false"}"',
        f'video_scale_integer = "{"true" if q["integer_scaling"] else "false"}"',
        f'run_ahead_enabled = "{"true" if q["run_ahead"] else "false"}"',
        'input_autodetect_enable = "true"',
        'savestate_auto_save = "false"',
        'savestate_auto_load = "false"',
        'config_save_on_exit = "false"',
        'menu_show_core_updater = "true"',
    ]
    return [_write_atomic(ra_root / "romarr-retroarch.cfg", "\n".join(lines) + "\n")]


def _generate_standalone_files(
    emulator: str,
    preset_dir: Path,
    bios_dir: Path,
    saves_dir: Path,
    q: dict[str, Any],
    fullscreen: bool,
) -> list[Path]:
    scale = int(q["resolution_scale"])
    renderer_vk = "Vulkan" if platform.system().lower() != "darwin" else "Metal"

    if emulator == "pcsx2":
        content = (
            "[Folders]\n"
            f"Bios = {_posix_path(bios_dir)}\n"
            f"MemoryCards = {_posix_path(saves_dir / 'pcsx2')}\n"
            f"SaveStates = {_posix_path(saves_dir / 'pcsx2-states')}\n\n"
            "[EmuCore/GS]\n"
            "Renderer = 14\n"
            f"upscale_multiplier = {scale}\n"
            f"VsyncEnable = {1 if q['vsync'] else 0}\n\n"
            "[UI]\n"
            f"StartFullscreen = {'true' if fullscreen else 'false'}\n"
            "ConfirmShutdown = false\n"
        )
        return [_write_atomic(preset_dir / "inis" / "PCSX2.ini", content)]

    if emulator == "dolphin":
        dolphin_ini = (
            "[Core]\n"
            "CPUThread = True\n"
            "SkipIPL = True\n\n"
            "[Display]\n"
            f"Fullscreen = {'True' if fullscreen else 'False'}\n\n"
            "[General]\n"
            f"DumpPath = {_posix_path(saves_dir / 'dolphin')}\n"
        )
        gfx_ini = (
            "[Settings]\n"
            f"InternalResolution = {max(1, min(scale, 6))}\n"
            f"VSync = {'True' if q['vsync'] else 'False'}\n"
            f"WaitForShadersBeforeStarting = {'False' if q['async_shaders'] else 'True'}\n"
            "[Hardware]\n"
            f"GFXBackend = {renderer_vk}\n"
        )
        return [
            _write_atomic(preset_dir / "User" / "Config" / "Dolphin.ini", dolphin_ini),
            _write_atomic(preset_dir / "User" / "Config" / "GFX.ini", gfx_ini),
        ]

    if emulator == "duckstation":
        content = (
            "[BIOS]\n"
            f"SearchDirectory = {_posix_path(bios_dir)}\n\n"
            "[MemoryCards]\n"
            f"Directory = {_posix_path(saves_dir / 'duckstation')}\n\n"
            "[GPU]\n"
            f"Renderer = {renderer_vk}\n"
            f"ResolutionScale = {scale}\n"
            f"PGXPEnable = {'true' if q['pgxp'] else 'false'}\n\n"
            "[Main]\n"
            f"StartFullscreen = {'true' if fullscreen else 'false'}\n"
        )
        return [_write_atomic(preset_dir / "settings.ini", content)]

    if emulator == "ppsspp":
        content = (
            "[Graphics]\n"
            f"InternalResolution = {scale}\n"
            f"VSyncInterval = {'True' if q['vsync'] else 'False'}\n"
            f"FullScreen = {'True' if fullscreen else 'False'}\n"
            "[General]\n"
            f"CurrentDirectory = {_posix_path(saves_dir / 'ppsspp')}\n"
        )
        return [_write_atomic(preset_dir / "memstick" / "PSP" / "SYSTEM" / "ppsspp.ini", content)]

    if emulator == "mgba":
        content = (
            "[ports.qt]\n"
            f"savegamePath={_posix_path(saves_dir / 'mgba')}\n"
            f"savestatePath={_posix_path(saves_dir / 'mgba-states')}\n"
            f"fullscreen={'1' if fullscreen else '0'}\n"
            f"lockIntegerScaling={'1' if q['integer_scaling'] else '0'}\n"
            "audioSync=1\n"
        )
        return [_write_atomic(preset_dir / "config.ini", content)]

    if emulator == "melonds":
        content = (
            f'BIOS7Path = "{_posix_path(bios_dir / "bios7.bin")}"\n'
            f'BIOS9Path = "{_posix_path(bios_dir / "bios9.bin")}"\n'
            f'FirmwarePath = "{_posix_path(bios_dir / "firmware.bin")}"\n'
            f'SaveFilePath = "{_posix_path(saves_dir / "melonds")}"\n'
            f'ScaleFactor = {max(1, min(scale, 4))}\n'
        )
        return [_write_atomic(preset_dir / "melonDS.toml", content)]

    if emulator == "rpcs3":
        content = (
            "Video:\n"
            f"  Renderer: {renderer_vk}\n"
            f"  Resolution Scale: {scale * 100}\n"
            f"  VSync: {'true' if q['vsync'] else 'false'}\n"
            "  Asynchronous Texture Streaming 2: true\n"
            "Core:\n"
            "  SPU Decoder: Recompiler (LLVM)\n"
        )
        return [_write_atomic(preset_dir / "config" / "config.yml", content)]

    if emulator in ("dosbox-x", "dosbox-staging"):
        content = (
            "[sdl]\n"
            f"fullscreen={'true' if fullscreen else 'false'}\n"
            "autolock=true\n\n"
            "[render]\n"
            "aspect=true\n\n"
            "[cpu]\n"
            "cycles=auto\n"
        )
        return [_write_atomic(preset_dir / "romarr-dosbox.conf", content)]

    if emulator == "scummvm":
        content = (
            "[scummvm]\n"
            f"savepath={_posix_path(saves_dir / 'scummvm')}\n"
            f"fullscreen={'true' if fullscreen else 'false'}\n"
            "aspect_ratio=true\n"
        )
        return [_write_atomic(preset_dir / "romarr-scummvm.ini", content)]

    if emulator == "cemu":
        content = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<content>\n"
            f"  <fullscreen>{'true' if fullscreen else 'false'}</fullscreen>\n"
            f"  <mlc_path>{_posix_path(saves_dir / 'cemu-mlc')}</mlc_path>\n"
            "  <Graphic>\n"
            "    <api>1</api>\n"
            f"    <VSync>{1 if q['vsync'] else 0}</VSync>\n"
            f"    <AsyncCompile>{'true' if q['async_shaders'] else 'false'}</AsyncCompile>\n"
            "  </Graphic>\n"
            "</content>\n"
        )
        return [_write_atomic(preset_dir / "settings.xml", content)]

    manifest = {
        "emulator": emulator,
        "bios_dir": _posix_path(bios_dir),
        "saves_dir": _posix_path(saves_dir / emulator),
        "fullscreen": fullscreen,
        "quality": q,
    }
    return [_write_atomic(preset_dir / "romarr-preset.json", json.dumps(manifest, indent=2) + "\n")]


def apply_preset(
    data_dir: Path,
    platform_slug: str,
    *,
    quality: str = "recommended",
    emulator_override: str | None = None,
    bios_dir: Path | None = None,
    saves_dir: Path | None = None,
    fullscreen: bool = False,
) -> dict[str, Any]:
    """Generate and persist ready-to-play emulator config files for a system."""
    profile = resolve_system(platform_slug)
    q_key = str(quality or "recommended").strip().lower()
    if q_key not in QUALITY_PRESETS:
        raise ValueError(f"Unknown quality preset: {quality}")
    q = QUALITY_PRESETS[q_key]

    dirs = get_directories(data_dir)
    tools_root = Path(data_dir) / "tools"
    effective_bios = Path(bios_dir) if bios_dir else Path(dirs["bios_dir"])
    effective_saves = Path(saves_dir) if saves_dir else Path(dirs["saves_dir"])
    effective_bios.mkdir(parents=True, exist_ok=True)
    effective_saves.mkdir(parents=True, exist_ok=True)

    valid_emulators = {
        "retroarch",
        *(str(p["standalone_emulator"]) for p in SYSTEM_PROFILES.values() if p.get("standalone_emulator")),
        "fceux", "bsnes", "simple64", "vbam", "skyemu", "desmume", "eden", "citron", "play", "xenia-canary", "kronos", "dosbox-staging",
    }
    if emulator_override:
        candidate = str(emulator_override).strip().lower()
        if candidate not in valid_emulators:
            raise ValueError(f"Unsupported emulator override: {emulator_override}")
        chosen = next(e for e in valid_emulators if e == candidate)
    elif profile["preferred_mode"] == "retroarch" and profile.get("libretro_core"):
        chosen = "retroarch"
    else:
        chosen = str(profile.get("standalone_emulator") or "retroarch")

    presets_root = (tools_root / "presets").resolve()
    presets_root.mkdir(parents=True, exist_ok=True)
    if chosen == "retroarch":
        written = _generate_retroarch_files(tools_root, effective_bios, effective_saves, q, fullscreen)
    else:
        preset_dir = (presets_root / chosen).resolve()
        if not preset_dir.is_relative_to(presets_root):
            raise ValueError("Emulator preset path escapes presets directory")
        written = _generate_standalone_files(chosen, preset_dir, effective_bios, effective_saves, q, fullscreen)

    bios = check_bios_readiness(profile, effective_bios)
    receipt = {
        "platform": profile["platform"],
        "system_name": profile["system_name"],
        "emulator": chosen,
        "libretro_core": profile.get("libretro_core", ""),
        "quality": q_key,
        "fullscreen": bool(fullscreen),
        "config_files": [str(p.resolve()) for p in written],
        "bios_directory": bios["directory"],
        "saves_directory": str(effective_saves.resolve()),
    }
    receipt_path = (presets_root / f"system-{profile['platform']}.json").resolve()
    if not receipt_path.is_relative_to(presets_root):
        raise ValueError("Preset receipt path escapes presets directory")
    _write_atomic(receipt_path, json.dumps(receipt, indent=2) + "\n")

    return {
        "ok": True,
        **receipt,
        "receipt": str(receipt_path.resolve()),
        "bios": bios,
    }
