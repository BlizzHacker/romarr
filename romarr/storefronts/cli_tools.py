"""Discovery and managed installation of open-source storefront CLIs (legendary, gogdl, nile, butler)."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

IS_WINDOWS = platform.system().lower() == "windows"

CLI_PACKAGES: dict[str, dict[str, str]] = {
    "legendary": {
        "pip": "legendary-gl",
        "binary": "legendary.exe" if IS_WINDOWS else "legendary",
        "store": "epic",
        "description": "Open-source Epic Games Store CLI",
    },
    "gogdl": {
        "pip": "heroic-gogdl",
        "binary": "gogdl.exe" if IS_WINDOWS else "gogdl",
        "store": "gog",
        "description": "Open-source GOG Downloader CLI",
    },
    "nile": {
        "pip": "nile",
        "binary": "nile.exe" if IS_WINDOWS else "nile",
        "store": "amazon",
        "description": "Open-source Amazon Games CLI",
    },
}


def tools_venv_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "tools" / "storefronts" / "venv"


def find_cli(tool_name: str, data_dir: Path | None = None) -> Path | None:
    """Locate a storefront CLI inside ROMarr's managed venv, uv tools, or PATH."""
    meta = CLI_PACKAGES.get(tool_name)
    bin_name = meta["binary"] if meta else (f"{tool_name}.exe" if IS_WINDOWS else tool_name)

    if data_dir is not None:
        venv = tools_venv_dir(data_dir)
        scripts = venv / ("Scripts" if IS_WINDOWS else "bin")
        candidate = scripts / bin_name
        if candidate.is_file():
            return candidate

    found = shutil.which(tool_name) or shutil.which(bin_name)
    if found:
        return Path(found)

    # Check common user-local Python Scripts / .local/bin locations.
    home = Path.home()
    extra_dirs = (
        [home / ".local" / "bin", home / "AppData" / "Local" / "Programs" / "Python"]
        if IS_WINDOWS
        else [home / ".local" / "bin"]
    )
    for base in extra_dirs:
        p = base / bin_name
        if p.is_file():
            return p
    return None


def ensure_cli(tool_name: str, data_dir: Path) -> dict[str, Any]:
    """Ensure a managed open-source storefront CLI is installed in ROMarr's isolated venv."""
    existing = find_cli(tool_name, data_dir)
    if existing:
        return {"ok": True, "tool": tool_name, "binary": str(existing), "already_installed": True}

    meta = CLI_PACKAGES.get(tool_name)
    if not meta:
        raise ValueError(f"Unknown storefront CLI tool: {tool_name}")

    venv = tools_venv_dir(data_dir)
    scripts = venv / ("Scripts" if IS_WINDOWS else "bin")
    python_bin = scripts / ("python.exe" if IS_WINDOWS else "python")
    if not python_bin.is_file():
        venv.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, capture_output=True, text=True, timeout=120, shell=False)

    proc = subprocess.run(
        [str(python_bin), "-m", "pip", "install", "--quiet", "--upgrade", meta["pip"]],
        capture_output=True,
        text=True,
        timeout=240,
        shell=False,
    )
    installed = find_cli(tool_name, data_dir)
    if proc.returncode != 0 or not installed:
        raise RuntimeError(f"Failed to install {tool_name} ({meta['pip']}): {proc.stderr.strip()[:300]}")
    return {"ok": True, "tool": tool_name, "binary": str(installed), "already_installed": False}
