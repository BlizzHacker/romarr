"""Local execution agent for Windows/Linux/macOS clients and Proxmox Gaming VMs."""
from __future__ import annotations

import hashlib
import os
import platform
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from . import presets, runtime_setup
from .storefronts import StorefrontManager

SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._() -]{0,180}$")


class LocalAgent:
    """Executes local emulator/storefront actions and syncs ROMs/saves with a central ROMarr server."""

    def __init__(
        self,
        data_dir: Path,
        *,
        server_url: str = "",
        api_key: str = "",
        session: requests.Session | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.server_url = server_url.rstrip("/")
        self.api_key = api_key
        self.http = session or requests.Session()
        self.runtime = runtime_setup.RuntimeSetupManager(self.data_dir)
        self.storefronts = StorefrontManager(self.data_dir, session=self.http)
        self.cache_dir = self.data_dir / "cache" / "roms"

    def capabilities(self) -> dict[str, Any]:
        """Report local host OS, ready systems, connected storefronts, and agent cache status."""
        systems = self.runtime.list_systems()
        stores = self.storefronts.overview()
        return {
            "host_os": platform.system().lower(),
            "host_arch": platform.machine().lower(),
            "hostname": platform.node(),
            "server_connected": bool(self.server_url),
            "server_url": self.server_url,
            "cache_dir": str(self.cache_dir.resolve()),
            "systems_total": systems["total"],
            "systems_ready": systems["ready"],
            "storefronts_connected": stores["connected"],
            "storefronts_total": stores["total_storefronts"],
        }

    def stage_rom_from_server(
        self,
        download_url: str,
        platform_slug: str,
        filename: str,
        *,
        expected_sha256: str = "",
    ) -> dict[str, Any]:
        """Download and optionally verify a ROM from the connected ROMarr server into local cache."""
        profile = presets.resolve_system(platform_slug)
        clean_name = Path(str(filename or "")).name
        if not clean_name or not SAFE_NAME_RE.fullmatch(clean_name):
            raise ValueError(f"Unsafe ROM filename: {filename!r}")

        parsed = urlsplit(download_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("Download URL must be http or https")

        dest_dir = self.cache_dir / profile["platform"]
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = (dest_dir / clean_name).resolve()
        if not dest.is_relative_to(dest_dir.resolve()):
            raise ValueError("ROM path escapes cache directory")

        headers = {"X-Api-Key": self.api_key} if self.api_key else {}
        sha = hashlib.sha256()
        total = 0
        fd, tmp = tempfile.mkstemp(dir=dest_dir, prefix=".stage-")
        try:
            with self.http.get(download_url, headers=headers, stream=True, timeout=(10, 120)) as resp:
                resp.raise_for_status()
                with os.fdopen(fd, "wb") as handle:
                    for chunk in resp.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        sha.update(chunk)
                        handle.write(chunk)
            digest = sha.hexdigest()
            if expected_sha256 and digest.lower() != expected_sha256.lower():
                raise ValueError("Staged ROM SHA-256 mismatch")
            os.replace(tmp, dest)
        finally:
            Path(tmp).unlink(missing_ok=True)

        return {
            "ok": True,
            "platform": profile["platform"],
            "path": str(dest),
            "bytes": total,
            "sha256": digest,
        }

    def save_manifest(self, platform_slug: str = "") -> dict[str, Any]:
        """Build a SHA-256 + mtime manifest of local save files for conflict-safe server sync."""
        saves_root = self.data_dir / "tools" / "saves"
        saves_root.mkdir(parents=True, exist_ok=True)
        target_root = saves_root / presets.resolve_system(platform_slug)["platform"] if platform_slug else saves_root
        files = []
        if target_root.is_dir():
            for p in sorted(target_root.rglob("*")):
                if p.is_file():
                    h = hashlib.sha256(p.read_bytes()).hexdigest()
                    files.append({
                        "relative_path": str(p.relative_to(saves_root)).replace("\\", "/"),
                        "bytes": p.stat().st_size,
                        "mtime": int(p.stat().st_mtime),
                        "sha256": h,
                    })
        return {"root": str(saves_root.resolve()), "count": len(files), "files": files}

    def execute_action(self, action: str, payload: dict[str, Any] | None = None, *,
                       on_launch=None) -> dict[str, Any]:
        """Dispatch a validated remote or local orchestration action."""
        act = str(action or "").strip().lower()
        body = dict(payload or {})

        if act == "capabilities":
            return {"ok": True, **self.capabilities()}
        if act == "setup_system":
            return self.runtime.setup_system(
                str(body.get("platform") or ""),
                quality=str(body.get("quality") or "recommended"),
                prefer_standalone=body.get("prefer_standalone"),
                install_binary=body.get("install_binary", True) is not False,
                install_core=body.get("install_core", True) is not False,
                fullscreen=bool(body.get("fullscreen", False)),
            )
        if act == "apply_preset":
            return presets.apply_preset(
                self.data_dir,
                str(body.get("platform") or ""),
                quality=str(body.get("quality") or "recommended"),
                emulator_override=(str(body.get("emulator") or "").strip() or None),
                fullscreen=bool(body.get("fullscreen", False)),
            )
        if act == "launch_rom":
            return self.runtime.launch_game(
                str(body.get("platform") or ""),
                str(body.get("rom_path") or ""),
                prefer_standalone=body.get("prefer_standalone"),
                fullscreen=body.get("fullscreen"),
                dry_run=bool(body.get("dry_run", False)),
                on_launch=on_launch,
            )
        if act == "storefront_install":
            return self.storefronts.install_game(
                str(body.get("store") or ""),
                str(body.get("app_id") or ""),
                install_dir=body.get("install_dir"),
                dry_run=bool(body.get("dry_run", False)),
            )
        if act == "storefront_launch":
            return self.storefronts.launch_game(
                str(body.get("store") or ""),
                str(body.get("app_id") or ""),
                wine_prefix=body.get("wine_prefix"),
                dry_run=bool(body.get("dry_run", False)),
            )
        if act == "save_manifest":
            return {"ok": True, **self.save_manifest(str(body.get("platform") or ""))}
        raise ValueError(f"Unsupported agent action: {action}")
