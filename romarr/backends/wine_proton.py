"""Managed Linux Wine / Proton / umu-launcher prefix recipes and execution backend."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

PREFIX_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Out-of-the-box prefix recipes so Windows storefronts and games work without manual winetricks.
WINE_RECIPES: dict[str, dict[str, Any]] = {
    "generic": {
        "label": "Standard Windows Game (DXVK + VKD3D + VC++ 2022)",
        "arch": "win64",
        "verbs": ("dxvk", "vkd3d", "vcrun2022", "corefonts"),
        "env": {"WINEDEBUG": "-all", "DXVK_LOG_LEVEL": "none"},
    },
    "gog": {
        "label": "GOG Windows Games",
        "arch": "win64",
        "verbs": ("dxvk", "vcrun2022", "corefonts"),
        "env": {"WINEDEBUG": "-all", "DXVK_LOG_LEVEL": "none"},
    },
    "epic": {
        "label": "Epic Games Store (Legendary + Proton/Wine)",
        "arch": "win64",
        "verbs": ("dxvk", "vkd3d", "vcrun2022", "d3dcompiler_47"),
        "env": {"WINEDEBUG": "-all", "DXVK_LOG_LEVEL": "none"},
    },
    "battlenet": {
        "label": "Battle.net Desktop Agent (Blizzard)",
        "arch": "win64",
        "verbs": ("dxvk", "vkd3d", "vcrun2022", "corefonts", "d3dcompiler_47"),
        "env": {"WINEDEBUG": "-all", "DXVK_LOG_LEVEL": "none", "WINEESYNC": "1", "WINEFSYNC": "1"},
        "installer_url": "https://downloader.battle.net/download/getInstaller?os=win&installer=Battle.net-Setup.exe",
    },
    "ea": {
        "label": "EA App",
        "arch": "win64",
        "verbs": ("dxvk", "vkd3d", "vcrun2022", "corefonts"),
        "env": {"WINEDEBUG": "-all", "DXVK_LOG_LEVEL": "none"},
    },
}


class WineProtonRunner:
    """Manage isolated Wine/Proton prefixes and launch Windows games on Linux hosts."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "tools" / "wine"
        self.prefixes_dir = self.root / "prefixes"

    def status(self) -> dict[str, Any]:
        """Detect available Wine, Proton, umu-launcher, winetricks, and streaming tools."""
        is_linux = platform.system().lower() == "linux"
        umu = shutil.which("umu-run") or ""
        wine = shutil.which("wine64") or shutil.which("wine") or ""
        winetricks = shutil.which("winetricks") or ""
        sunshine = shutil.which("sunshine") or ""
        return {
            "supported_host": is_linux,
            "host_os": platform.system().lower(),
            "umu_run": umu,
            "wine": wine,
            "winetricks": winetricks,
            "sunshine": sunshine,
            "ready": is_linux and bool(umu or wine),
            "prefixes_dir": str(self.prefixes_dir.resolve()),
            "recipes": list(WINE_RECIPES.keys()),
        }

    def _validate_prefix_name(self, name: str) -> str:
        clean = str(name or "").strip()
        if not clean or not PREFIX_NAME_RE.fullmatch(clean):
            raise ValueError(f"Invalid Wine prefix name: {name!r}")
        return clean

    def list_prefixes(self) -> list[dict[str, Any]]:
        if not self.prefixes_dir.is_dir():
            return []
        rows = []
        for meta_file in sorted(self.prefixes_dir.glob("*/romarr-prefix.json")):
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                rows.append(data)
            except (OSError, ValueError):
                continue
        return rows

    def create_prefix(
        self,
        name: str,
        *,
        recipe: str = "generic",
        proton_path: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Provision an isolated Wine/Proton prefix using a preconfigured recipe."""
        clean = self._validate_prefix_name(name)
        rec_key = str(recipe or "generic").strip().lower()
        if rec_key not in WINE_RECIPES:
            raise ValueError(f"Unknown Wine recipe: {recipe}")
        rec = WINE_RECIPES[rec_key]

        base_prefixes = os.path.realpath(str(self.prefixes_dir))
        os.makedirs(base_prefixes, exist_ok=True)
        candidate = os.path.normpath(os.path.join(base_prefixes, clean))
        if not candidate.startswith(base_prefixes + os.sep):
            raise ValueError("Wine prefix path escapes prefixes directory")
        prefix_dir = Path(candidate)
        prefix_dir.mkdir(parents=True, exist_ok=True)

        env = {
            **os.environ,
            **rec["env"],
            "WINEPREFIX": str(prefix_dir),
            "WINEARCH": rec["arch"],
        }
        if proton_path:
            env["PROTONPATH"] = str(proton_path)

        commands: list[list[str]] = []
        wineboot = shutil.which("wineboot") or "wineboot"
        commands.append([wineboot, "--init"])
        winetricks = shutil.which("winetricks")
        if rec["verbs"]:
            commands.append([winetricks or "winetricks", "-q", *rec["verbs"]])

        meta = {
            "name": clean,
            "recipe": rec_key,
            "label": rec["label"],
            "path": str(prefix_dir),
            "arch": rec["arch"],
            "verbs": list(rec["verbs"]),
            "proton_path": proton_path,
            "initialized": not dry_run,
        }
        (prefix_dir / "romarr-prefix.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        if dry_run:
            return {"ok": True, "dry_run": True, "prefix": meta, "commands": commands}

        if platform.system().lower() != "linux":
            raise RuntimeError("Wine/Proton prefix initialization requires a Linux host")
        if not shutil.which("wineboot") and not shutil.which("umu-run"):
            raise RuntimeError("Neither wineboot nor umu-run is installed on this Linux host")

        subprocess.run([wineboot, "--init"], env=env, check=True, capture_output=True, text=True, timeout=180, shell=False)
        if winetricks and rec["verbs"]:
            subprocess.run([winetricks, "-q", *rec["verbs"]], env=env, check=False, capture_output=True, text=True, timeout=600, shell=False)
        return {"ok": True, "dry_run": False, "prefix": meta, "commands": commands}

    def launch_windows_exe(
        self,
        prefix_name: str,
        exe_path: str | Path,
        *,
        args: list[str] | None = None,
        use_umu: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Launch a Windows executable inside a managed Wine/Proton prefix."""
        clean = self._validate_prefix_name(prefix_name)
        base_prefixes = os.path.realpath(str(self.prefixes_dir))
        prefix_str = os.path.normpath(os.path.join(base_prefixes, clean))
        if not prefix_str.startswith(base_prefixes + os.sep):
            raise ValueError("Wine prefix path escapes prefixes directory")
        prefix_dir = Path(prefix_str)

        raw_exe = str(exe_path or "").strip()
        if not raw_exe or "\x00" in raw_exe or ".." in Path(raw_exe).parts:
            raise ValueError("Invalid Windows executable path")
        data_base = os.path.realpath(str(self.data_dir))
        norm_exe = os.path.normpath(raw_exe)
        if not dry_run:
            resolved_exe = os.path.realpath(norm_exe)
            if not resolved_exe.startswith(data_base + os.sep):
                raise ValueError("Windows executable must reside under ROMarr data directory")
            # Resolve from directory listing so the executable path is filesystem-derived.
            parent_dir = Path(os.path.dirname(resolved_exe))
            exe_name = os.path.basename(resolved_exe)
            matched = next(
                (p for p in parent_dir.iterdir() if p.name == exe_name and p.is_file() and not p.is_symlink()),
                None,
            )
            if matched is None:
                raise FileNotFoundError(f"Windows executable not found: {resolved_exe}")
            exe_str = str(matched)
            cwd_str = str(matched.parent)
        else:
            exe_str = norm_exe
            cwd_str = str(prefix_dir)

        umu = shutil.which("umu-run") if use_umu else None
        wine = shutil.which("wine64") or shutil.which("wine")
        runner = umu or wine or ("umu-run" if use_umu else "wine64")

        cmd = [runner, exe_str]
        env = {**os.environ, "WINEPREFIX": prefix_str, "WINEDEBUG": "-all"}
        if dry_run:
            return {"ok": True, "launched": False, "dry_run": True, "prefix": prefix_str, "command": cmd}
        if not umu and not wine:
            raise RuntimeError("Neither umu-run nor wine is installed on this host")
        proc = subprocess.Popen(cmd, env=env, cwd=cwd_str, shell=False)
        return {"ok": True, "launched": True, "pid": proc.pid, "prefix": prefix_str, "command": cmd}
