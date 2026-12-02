"""Discovery and managed installation of open-source storefront CLIs (legendary, gogdl, nile)."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import requests

IS_WINDOWS = platform.system().lower() == "windows"
IS_MACOS = platform.system().lower() == "darwin"

CLI_PACKAGES: dict[str, dict[str, str]] = {
    "legendary": {
        "kind": "pip",
        "pip": "legendary-gl",
        "binary": "legendary.exe" if IS_WINDOWS else "legendary",
        "store": "epic",
        "description": "Open-source Epic Games Store CLI",
    },
    "gogdl": {
        "kind": "github",
        "repo": "Heroic-Games-Launcher/heroic-gogdl",
        "binary": "gogdl.exe" if IS_WINDOWS else "gogdl",
        "store": "gog",
        "description": "Open-source GOG Downloader CLI",
    },
    "nile": {
        "kind": "pip",
        "pip": "nile",
        "binary": "nile.exe" if IS_WINDOWS else "nile",
        "store": "amazon",
        "description": "Open-source Amazon Games CLI",
    },
}


def tools_venv_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "tools" / "storefronts" / "venv"


def tools_bin_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "tools" / "storefronts" / "bin"


def _gogdl_asset_name() -> str:
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x86_64"
    if IS_WINDOWS:
        return f"gogdl_windows_{arch}.exe"
    if IS_MACOS:
        return f"gogdl_macos_{arch}"
    return f"gogdl_linux_{arch}"


def find_cli(tool_name: str, data_dir: Path | None = None) -> Path | None:
    """Locate a storefront CLI inside ROMarr's managed bin/venv or PATH."""
    meta = CLI_PACKAGES.get(tool_name)
    bin_name = meta["binary"] if meta else (f"{tool_name}.exe" if IS_WINDOWS else tool_name)

    if data_dir is not None:
        direct = tools_bin_dir(data_dir) / bin_name
        if direct.is_file():
            return direct
        venv = tools_venv_dir(data_dir)
        scripts = venv / ("Scripts" if IS_WINDOWS else "bin")
        candidate = scripts / bin_name
        if candidate.is_file():
            return candidate

    found = shutil.which(tool_name) or shutil.which(bin_name)
    if found:
        return Path(found)
    return None


def _install_github_binary(tool_name: str, repo: str, asset_name: str, dest: Path) -> Path:
    resp = requests.get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=15)
    resp.raise_for_status()
    assets = resp.json().get("assets", [])
    match = next((a for a in assets if a.get("name") == asset_name), None)
    if not match or not match.get("browser_download_url"):
        raise RuntimeError(f"No {asset_name} asset found in {repo} latest release")

    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{tool_name}-")
    try:
        with requests.get(match["browser_download_url"], stream=True, timeout=(10, 120)) as dl:
            dl.raise_for_status()
            with os.fdopen(fd, "wb") as handle:
                for chunk in dl.iter_content(1024 * 1024):
                    if chunk:
                        handle.write(chunk)
        if not IS_WINDOWS:
            os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return dest


def ensure_cli(tool_name: str, data_dir: Path) -> dict[str, Any]:
    """Ensure a managed open-source storefront CLI is installed under ROMarr's tools directory."""
    existing = find_cli(tool_name, data_dir)
    if existing:
        return {"ok": True, "tool": tool_name, "binary": str(existing), "already_installed": True}

    meta = CLI_PACKAGES.get(tool_name)
    if not meta:
        raise ValueError(f"Unknown storefront CLI tool: {tool_name}")

    if meta.get("kind") == "github":
        dest = tools_bin_dir(data_dir) / meta["binary"]
        installed = _install_github_binary(tool_name, meta["repo"], _gogdl_asset_name(), dest)
        return {"ok": True, "tool": tool_name, "binary": str(installed), "already_installed": False}

    venv = tools_venv_dir(data_dir)
    scripts = venv / ("Scripts" if IS_WINDOWS else "bin")
    python_bin = scripts / ("python.exe" if IS_WINDOWS else "python")
    if not python_bin.is_file():
        venv.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [sys.executable, "-m", "venv", str(venv)],
            check=True, capture_output=True, text=True, timeout=120, shell=False,
        )

    proc = subprocess.run(
        [str(python_bin), "-m", "pip", "install", "--quiet", "--upgrade", meta["pip"]],
        capture_output=True, text=True, timeout=240, shell=False,
    )
    installed = find_cli(tool_name, data_dir)
    if proc.returncode != 0 or not installed:
        raise RuntimeError(f"Failed to install {tool_name} ({meta['pip']}): {proc.stderr.strip()[:300]}")
    return {"ok": True, "tool": tool_name, "binary": str(installed), "already_installed": False}
