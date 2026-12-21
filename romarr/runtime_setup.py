"""Turnkey system setup, binary discovery, readiness checks, and safe local game launching."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import emulators, libretro, presets

IS_WINDOWS = platform.system().lower() == "windows"
IS_MACOS = platform.system().lower() == "darwin"

# Verified Windows winget package IDs for emulators that do not publish portable GitHub zips.
WINGET_PACKAGES: dict[str, str] = {
    "retroarch": "Libretro.RetroArch",
    "dolphin": "DolphinEmulator.Dolphin",
    "pcsx2": "PCSX2.PCSX2",
    "mgba": "mGBA.mGBA",
    "ppsspp": "PPSSPPTeam.PPSSPP",
    "scummvm": "ScummVM.ScummVM",
    "dosbox-x": "joncampbell123.DOSBox-X",
    "dosbox-staging": "DOSBoxStaging.DOSBoxStaging",
    "cemu": "Cemu.Cemu",
    "rpcs3": "RPCS3.RPCS3",
    "mame": "MAMEDev.MAME",
    "melonds": "melonDS.melonDS",
}

# Verified Flathub application IDs for Linux fallback.
FLATPAK_PACKAGES: dict[str, str] = {
    "retroarch": "org.libretro.RetroArch",
    "pcsx2": "net.pcsx2.PCSX2",
    "dolphin": "org.DolphinEmu.dolphin-emu",
    "duckstation": "org.duckstation.DuckStation",
    "ppsspp": "org.ppsspp.PPSSPP",
    "mgba": "io.mgba.mGBA",
    "melonds": "net.kuribo64.melonDS",
    "rpcs3": "net.rpcs3.RPCS3",
    "scummvm": "org.scummvm.ScummVM",
    "flycast": "org.flycast.Flycast",
    "cemu": "info.cemu.Cemu",
    "xemu": "app.xemu.xemu",
    "dosbox-x": "com.dosbox_x.DOSBox-X",
}

# Standard Windows install folders checked after ROMarr's portable tools directory.
WINDOWS_INSTALL_HINTS: dict[str, tuple[str, ...]] = {
    "retroarch": (
        r"C:\RetroArch-Win64\retroarch.exe",
        r"C:\Program Files\RetroArch\retroarch.exe",
    ),
    "dolphin": (r"C:\Program Files\Dolphin\Dolphin.exe",),
    "pcsx2": (r"C:\Program Files\PCSX2\pcsx2-qt.exe",),
    "mgba": (r"C:\Program Files\mGBA\mGBA.exe",),
    "ppsspp": (r"C:\Program Files\PPSSPP\PPSSPPWindows64.exe",),
    "scummvm": (r"C:\Program Files\ScummVM\scummvm.exe",),
    "dosbox-x": (r"C:\DOSBox-X\dosbox-x.exe",),
}

# Preferred executable name hints per emulator slug for portable installs and PATH lookup.
BINARY_HINTS: dict[str, tuple[str, ...]] = {
    "retroarch": ("retroarch.exe", "retroarch", "RetroArch.AppImage"),
    "dolphin": ("Dolphin.exe", "dolphin-emu", "Dolphin.AppImage"),
    "pcsx2": ("pcsx2-qt.exe", "pcsx2.exe", "pcsx2-qt", "PCSX2.AppImage"),
    "duckstation": ("duckstation-qt-x64-ReleaseLTCG.exe", "duckstation-qt.exe", "duckstation.exe", "duckstation-qt", "DuckStation.AppImage"),
    "rpcs3": ("rpcs3.exe", "rpcs3", "rpcs3.AppImage"),
    "ppsspp": ("PPSSPPWindows64.exe", "PPSSPPWindows.exe", "PPSSPPQt", "PPSSPPSDL"),
    "mgba": ("mGBA.exe", "mgba-qt.exe", "mgba-qt", "mGBA.AppImage"),
    "melonds": ("melonDS.exe", "melonDS", "melonDS.AppImage"),
    "azahar": ("azahar.exe", "azahar-qt.exe", "azahar", "azahar.AppImage"),
    "cemu": ("Cemu.exe", "Cemu", "Cemu.AppImage"),
    "flycast": ("flycast.exe", "flycast", "flycast.AppImage"),
    "xemu": ("xemu.exe", "xemu", "xemu.AppImage"),
    "xenia": ("xenia.exe", "xenia_canary.exe"),
    "darner": ("victory.exe", "darner.exe", "darner"),
    "vita3k": ("Vita3K.exe", "Vita3K"),
    "dosbox-x": ("dosbox-x.exe", "dosbox-x"),
    "dosbox-staging": ("dosbox.exe", "dosbox-staging", "dosbox"),
    "scummvm": ("scummvm.exe", "scummvm"),
    "mame": ("mame.exe", "mame"),
    "mesen": ("Mesen.exe", "Mesen"),
    "snes9x": ("snes9x-x64.exe", "snes9x.exe", "snes9x-gtk", "snes9x"),
    "rmg": ("RMG.exe", "RMG"),
    "sameboy": ("sameboy.exe", "sameboy"),
    "ares": ("ares.exe", "ares"),
    "stella": ("Stella.exe", "stella"),
    "ymir": ("ymir-sdl3.exe", "ymir.exe", "ymir"),
    "ryubing": ("Ryujinx.exe", "Ryujinx"),
}


class RuntimeSetupManager:
    """Coordinate emulator installation, libretro cores, presets, readiness, and local launch."""

    def __init__(
        self,
        data_dir: Path,
        *,
        emulator_hub: emulators.EmulatorHub | None = None,
        core_hub: libretro.CoreHub | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.tools_dir = self.data_dir / "tools"
        self.emulator_hub = emulator_hub or emulators.EmulatorHub(self.data_dir)
        self.core_hub = core_hub or libretro.CoreHub(self.data_dir)
        #: Optional: takes a missing emulator from a linked ROMarr (your own
        #: server's emulators folder) before anything is fetched from the
        #: internet. Returns an install result, or None to fall through.
        self.peer_installer: Callable[[str], dict[str, Any] | None] | None = None

    def find_emulator_binary(self, slug: str) -> Path | None:
        """Locate an installed portable emulator binary, auto-found binary, or PATH."""
        safe_slug = emulators._component(str(slug))
        dirs = presets.get_directories(self.data_dir)
        saved_bin = (dirs.get("discovered_emulators") or {}).get(safe_slug)
        if saved_bin and Path(saved_bin).is_file():
            return Path(saved_bin)

        hints = BINARY_HINTS.get(safe_slug, (f"{safe_slug}.exe", safe_slug))
        emus_base = os.path.realpath(str(self.tools_dir / "emulators"))
        emu_root_str = os.path.normpath(os.path.join(emus_base, safe_slug))
        if not emu_root_str.startswith(emus_base + os.sep):
            raise ValueError("Invalid emulator directory")
        emu_root = Path(emu_root_str)
        if emu_root.is_dir():
            installs = sorted(
                (p.parent for p in emu_root.glob("*/romarr-install.json")),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for install_dir in installs:
                app_dir = install_dir / "app"
                if not app_dir.is_dir():
                    continue
                found = self._match_binary_in_dir(app_dir, hints)
                if found:
                    return found

        for candidate in hints:
            which = shutil.which(candidate)
            if which:
                return Path(which)

        if IS_WINDOWS:
            for raw in WINDOWS_INSTALL_HINTS.get(slug, ()):
                p = Path(raw)
                if p.is_file():
                    return p
            local_app = os.environ.get("LOCALAPPDATA", "")
            if local_app:
                for base in (Path(local_app) / "Programs", Path(local_app) / "Microsoft" / "WinGet" / "Packages"):
                    if base.is_dir():
                        for h in hints:
                            for match in base.glob(f"**/{h}"):
                                if match.is_file():
                                    return match
        else:
            flatpak_id = FLATPAK_PACKAGES.get(slug)
            if flatpak_id:
                for base in (Path("/var/lib/flatpak/exports/bin"), Path.home() / ".local/share/flatpak/exports/bin"):
                    fp = base / flatpak_id
                    if fp.is_file():
                        return fp
        return None

    @staticmethod
    def _match_binary_in_dir(app_dir: Path, hints: tuple[str, ...]) -> Path | None:
        hint_set = {h.casefold() for h in hints}
        files = [p for p in app_dir.rglob("*") if p.is_file()]
        for p in files:
            if p.name.casefold() in hint_set:
                return p
        for p in files:
            low = p.name.casefold()
            if IS_WINDOWS and low.endswith(".exe") and "unins" not in low and "crash" not in low:
                return p
            if not IS_WINDOWS and (low.endswith(".appimage") or os.access(p, os.X_OK)):
                return p
        return None

    def find_core_binary(self, core_id: str) -> Path | None:
        """Locate an installed libretro core shared library."""
        if not core_id:
            return None
        cores_dir = self.tools_dir / "retroarch" / "cores"
        for suffix in (".dll", ".so", ".dylib"):
            candidate = cores_dir / f"{core_id}{suffix}"
            if candidate.is_file():
                return candidate
        return None

    def _read_system_receipt(self, platform_slug: str) -> dict[str, Any] | None:
        receipt = self.tools_dir / "presets" / f"system-{platform_slug}.json"
        if not receipt.is_file():
            return None
        try:
            return json.loads(receipt.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def system_readiness(self, platform_slug: str) -> dict[str, Any]:
        """Compute full play-readiness report for a single system."""
        profile = presets.resolve_system(platform_slug)
        canon = profile["platform"]
        receipt = self._read_system_receipt(canon)
        dirs = presets.get_directories(self.data_dir)
        bios_dir = Path(dirs["bios_dir"])
        bios = presets.check_bios_readiness(profile, bios_dir)

        ra_bin = self.find_emulator_binary("retroarch")
        core_id = profile.get("libretro_core", "")
        core_bin = self.find_core_binary(core_id)
        standalone_slug = profile.get("standalone_emulator", "")
        standalone_bin = self.find_emulator_binary(standalone_slug) if standalone_slug else None

        preferred_mode = profile["preferred_mode"]
        retroarch_ready = bool(ra_bin and core_bin)
        standalone_ready = bool(standalone_bin)
        emulator_ready = retroarch_ready if preferred_mode == "retroarch" else standalone_ready
        if not emulator_ready:
            emulator_ready = retroarch_ready or standalone_ready

        preset_applied = bool(receipt and all(Path(p).is_file() for p in receipt.get("config_files", [])))

        if emulator_ready and preset_applied and bios["ready"]:
            status = "ready"
            next_action = "Ready to play"
        elif emulator_ready and preset_applied and not bios["ready"]:
            status = "missing_bios"
            next_action = f"Place {', '.join(bios['missing'])} into {bios['directory']}"
        else:
            status = "needs_setup"
            next_action = "Click 1-Click Setup to install & preconfigure this system"

        return {
            "platform": canon,
            "system_name": profile["system_name"],
            "preferred_mode": preferred_mode,
            "selected_emulator": receipt.get("emulator", "") if receipt else (
                "retroarch" if preferred_mode == "retroarch" else standalone_slug
            ),
            "available_emulators": presets.available_emulators_for(profile),
            "status": status,
            "ready": status == "ready",
            "next_action": next_action,
            "preset_applied": preset_applied,
            "quality": receipt.get("quality", "recommended") if receipt else "recommended",
            "retroarch": {
                "binary": str(ra_bin) if ra_bin else "",
                "core_id": core_id,
                "core_path": str(core_bin) if core_bin else "",
                "ready": retroarch_ready,
            },
            "standalone": {
                "emulator": standalone_slug,
                "binary": str(standalone_bin) if standalone_bin else "",
                "ready": standalone_ready,
            },
            "bios": bios,
            "config_files": receipt.get("config_files", []) if receipt else [],
        }

    def list_systems(self) -> dict[str, Any]:
        """Return readiness summary for all supported gaming systems."""
        rows = [self.system_readiness(slug) for slug in presets.SYSTEM_PROFILES]
        ready_count = sum(1 for r in rows if r["ready"])
        return {
            "host": f"{platform.system()} {platform.machine()}",
            "total": len(rows),
            "ready": ready_count,
            "directories": presets.get_directories(self.data_dir),
            "quality_presets": presets.QUALITY_PRESETS,
            "systems": rows,
        }

    def auto_find(self, extra_folders: list[str] | None = None) -> dict[str, Any]:
        """Scan configured and common OS folders to auto-discover emulators and BIOS files."""
        dirs = presets.get_directories(self.data_dir)
        roots: list[Path] = []
        raw_candidates = [
            dirs["emulators_dir"],
            dirs["bios_dir"],
            *(dirs.get("scan_folders") or []),
            *(extra_folders or []),
        ]
        if IS_WINDOWS:
            home = Path.home()
            raw_candidates.extend([
                r"C:\Emulators", r"D:\Emulators", r"C:\RetroArch-Win64",
                str(home / "Games"), str(home / "Emulators"),
                str(home / "AppData" / "Roaming" / "RetroArch" / "system"),
                str(home / "Documents" / "Dolphin Emulator"),
                str(home / "Documents" / "PCSX2" / "bios"),
                str(home / "Documents" / "DuckStation" / "bios"),
            ])
        else:
            home = Path.home()
            raw_candidates.extend([
                "/opt/romarr/tools", "/mnt", "/media",
                str(home / ".config" / "retroarch" / "system"),
                str(home / "Emulation" / "bios"),
                str(home / "ROMs" / "bios"),
            ])

        seen_roots: set[str] = set()
        for raw in raw_candidates:
            if not raw:
                continue
            p = Path(raw).expanduser()
            if p.is_dir():
                key = str(p.resolve()).casefold()
                if key not in seen_roots:
                    seen_roots.add(key)
                    roots.append(p.resolve())

        # Build reverse lookup maps for emulator executables and known BIOS filenames.
        exe_lookup: dict[str, str] = {}
        for slug, hints in BINARY_HINTS.items():
            for h in hints:
                exe_lookup[h.casefold()] = slug

        bios_names: set[str] = set()
        for prof in presets.SYSTEM_PROFILES.values():
            for b in (*prof.get("required_bios", ()), *prof.get("optional_bios", ())):
                bios_names.add(b.casefold())

        found_emulators: dict[str, str] = {}
        found_bios: dict[str, str] = {}
        bios_folders: set[str] = set()

        for root in roots:
            # Bounded depth walk (max 4 levels) so scanning large trees stays fast.
            base_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                cur = Path(dirpath)
                if len(cur.parts) - base_depth >= 4:
                    dirnames[:] = []
                for fname in filenames:
                    low = fname.casefold()
                    if low in exe_lookup and exe_lookup[low] not in found_emulators:
                        found_emulators[exe_lookup[low]] = str(cur / fname)
                    if low in bios_names and fname not in found_bios:
                        found_bios[fname] = str(cur / fname)
                        bios_folders.add(str(cur))

        # Also include any binaries already found via PATH / winget / flatpak.
        for slug in BINARY_HINTS:
            if slug not in found_emulators:
                b = self.find_emulator_binary(slug)
                if b:
                    found_emulators[slug] = str(b)

        updates: dict[str, Any] = {"discovered_emulators": found_emulators}
        if bios_folders and not any(Path(dirs["bios_dir"]).glob("*")):
            updates["bios_dir"] = sorted(bios_folders)[0]
        saved = presets.save_directories(self.data_dir, updates)
        return {
            "ok": True,
            "scanned_folders": [str(r) for r in roots],
            "emulators_found": found_emulators,
            "bios_found": found_bios,
            "bios_folders": sorted(bios_folders),
            "directories": saved,
        }

    def _pick_universal_asset(self, release: dict[str, Any]) -> dict[str, Any] | None:
        """Select the best host-compatible portable archive/binary across GitHub, GitLab, and Forgejo."""
        assets = release.get("assets") or []
        if not assets:
            return None
        sys_name = platform.system().lower()
        machine = platform.machine().lower()
        is_arm64 = machine in ("arm64", "aarch64")
        win_only = release.get("host_platforms") == ["windows"] or "windows" in str(release.get("repo") or "").lower()

        bad_re = re.compile(
            r"(?:^|[^a-z0-9])(source|sources|src|symbols?|debug|pdbs?|dbg|dsyms?|zsync|"
            r"installer|setup|android|ios|tvos|libretro|vfs-dump|test\.log|armhf|arm32|win32|x86(?![-_.]?64))(?:$|[^a-z0-9])"
        )
        os_re = {
            "windows": re.compile(r"(?:^|[^a-z0-9])(windows|win64|win[-_.]?(?:x64|amd64|arm64))(?:$|[^a-z0-9])"),
            "linux": re.compile(r"(?:^|[^a-z0-9])(linux|ubuntu|appimage)(?:$|[^a-z0-9])"),
            "darwin": re.compile(r"(?:^|[^a-z0-9])(macos|mac|osx|darwin|universal2?)(?:$|[^a-z0-9])"),
        }.get(sys_name)

        allowed_exts = (".zip", ".7z", ".tar.gz", ".tar.xz", ".appimage", ".exe") if sys_name == "windows" else (".zip", ".7z", ".tar.gz", ".tar.xz", ".appimage")

        candidates: list[tuple[int, dict[str, Any]]] = []
        for asset in assets:
            name = str(asset.get("name") or "")
            url = str(asset.get("url") or "")
            low = name.lower()
            if not name or not url.startswith("https://"):
                continue
            if not any(low.endswith(ext) for ext in allowed_exts):
                continue
            if bad_re.search(low):
                continue
            named_arm = bool(re.search(r"(?:^|[^a-z0-9])(arm64|aarch64)(?:$|[^a-z0-9])", low))
            if named_arm != is_arm64 and "universal" not in low:
                continue
            os_match = bool(os_re and os_re.search(low))
            if not os_match:
                if not (sys_name == "windows" and win_only and (low.endswith(".zip") or low.endswith(".7z") or low.endswith(".exe"))):
                    continue
            # Prefer archives (.zip/.tar.*/.7z/.appimage) over raw .exe.
            score = 10 if low.endswith(".zip") else 9 if low.endswith((".tar.gz", ".tar.xz")) else 8 if low.endswith(".7z") else 7 if low.endswith(".appimage") else 5
            if os_match:
                score += 5
            candidates.append((score, asset))

        if not candidates:
            return None
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return candidates[0][1]

    def _extract_7z(self, archive: Path, dest: Path) -> None:
        """Extract a .7z archive using 7z or Windows/Linux bsdtar, then verify no symlinks or escapes."""
        sevenz = shutil.which("7z") or shutil.which("7za")
        tar_bin = shutil.which("tar")
        if sevenz:
            cmd = [sevenz, "x", "-y", f"-o{dest}", str(archive)]
        elif tar_bin:
            cmd = [tar_bin, "-xf", str(archive), "-C", str(dest)]
        else:
            raise RuntimeError("Neither 7z nor tar is available to extract .7z archives")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, shell=False)
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to extract {archive.name}: {(proc.stderr or proc.stdout).strip()[:200]}")
        root_real = os.path.realpath(str(dest))
        for item in dest.rglob("*"):
            if item.is_symlink() or not os.path.realpath(str(item)).startswith(root_real + os.sep):
                raise ValueError("Unsafe link or path escape inside .7z archive")

    def _install_universal_forge_asset(
        self, slug: str, release: dict[str, Any], asset: dict[str, Any], scanner: Callable[[Path], None] | None = None
    ) -> dict[str, Any]:
        """Download, hash-record, extract (.zip/.7z/.tar.*/.AppImage/.exe), and atomically publish an emulator."""
        safe_slug = emulators._component(str(release.get("id") or slug))
        safe_tag = emulators._component(str(release.get("tag") or "latest"))
        safe_name = emulators._component(str(asset["name"]))
        url = str(asset["url"])
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("Release asset must use HTTPS")

        emus_base = os.path.realpath(str(self.tools_dir / "emulators"))
        os.makedirs(emus_base, exist_ok=True)
        parent_str = os.path.normpath(os.path.join(emus_base, safe_slug))
        if not parent_str.startswith(emus_base + os.sep):
            raise ValueError("Emulator install path escapes emulators directory")
        parent = Path(parent_str)
        parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".install-", dir=parent))
        try:
            archive = stage / safe_name
            sha = hashlib.sha256()
            downloaded = 0
            with self.emulator_hub.http.get(url, timeout=(15, 180), stream=True) as resp:
                resp.raise_for_status()
                with archive.open("xb") as handle:
                    for chunk in resp.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        downloaded += len(chunk)
                        if downloaded > emulators.MAX_PACKAGE:
                            raise ValueError("Package exceeds the 1 GiB download limit")
                        sha.update(chunk)
                        handle.write(chunk)
            digest = sha.hexdigest()
            expected = str(asset.get("sha256") or "").strip().lower()
            if expected and digest != expected:
                raise ValueError("Release package SHA-256 mismatch")
            if scanner:
                scanner(archive)

            destination = parent / f"{safe_tag}-{digest[:12]}"
            if destination.exists():
                return {"ok": True, "path": str(destination / "app"), "already_installed": True, "asset": safe_name, "method": "universal_release"}

            app = stage / "app"
            app.mkdir()
            low = safe_name.lower()
            if low.endswith((".appimage", ".exe")):
                shutil.move(str(archive), app / safe_name)
                if not IS_WINDOWS:
                    (app / safe_name).chmod(0o755)
            elif low.endswith(".7z"):
                self._extract_7z(archive, app)
                archive.unlink()
            else:
                emulators._extract(archive, app)
                archive.unlink()

            if scanner:
                scanner(app)
            record = {
                "project": safe_slug,
                "tag": safe_tag,
                "asset": safe_name,
                "sha256": digest,
                "source": release.get("website", url),
            }
            (stage / "romarr-install.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
            os.replace(stage, destination)
            return {
                "ok": True,
                "path": str(destination / "app"),
                "tag": safe_tag,
                "asset": safe_name,
                "sha256": digest,
                "method": "universal_release",
                "binary": str(self.find_emulator_binary(safe_slug) or ""),
            }
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def _install_emulator_latest(self, slug: str, scanner: Callable[[Path], None] | None = None) -> dict[str, Any]:
        # Resolve slug against the immutable catalog so downstream paths never use raw user input.
        canonical_slug = str(self.emulator_hub.entry(str(slug).strip().lower())["id"])
        existing = self.find_emulator_binary(canonical_slug)
        if existing:
            return {"ok": True, "already_installed": True, "binary": str(existing)}
        if self.peer_installer is not None:
            try:
                linked = self.peer_installer(canonical_slug)
            except Exception:  # noqa: BLE001 -- a linked server is a shortcut, never a blocker
                linked = None
            if linked and linked.get("ok"):
                return linked
        release: dict[str, Any] = {}
        try:
            release = self.emulator_hub.release(canonical_slug)
            installable = [a for a in release.get("assets", []) if a.get("installable")]
            if installable:
                chosen = installable[0]
                result = self.emulator_hub.install(canonical_slug, chosen["name"], chosen["sha256"], scanner=scanner)
                return {**result, "asset": chosen["name"], "method": "portable_release"}
            universal = self._pick_universal_asset(release)
            if universal:
                return self._install_universal_forge_asset(canonical_slug, release, universal, scanner=scanner)
        except Exception:
            pass

        if IS_WINDOWS and canonical_slug in WINGET_PACKAGES and shutil.which("winget"):
            pkg_id = WINGET_PACKAGES[canonical_slug]
            proc = subprocess.run(
                [
                    "winget", "install", "--id", pkg_id, "--exact",
                    "--silent", "--accept-package-agreements", "--accept-source-agreements",
                ],
                capture_output=True,
                text=True,
                timeout=300,
                shell=False,
            )
            if proc.returncode == 0 or self.find_emulator_binary(canonical_slug):
                return {
                    "ok": True,
                    "method": "winget",
                    "package_id": pkg_id,
                    "binary": str(self.find_emulator_binary(canonical_slug) or ""),
                }

        if not IS_WINDOWS and not IS_MACOS and canonical_slug in FLATPAK_PACKAGES and shutil.which("flatpak"):
            app_id = FLATPAK_PACKAGES[canonical_slug]
            proc = subprocess.run(
                ["flatpak", "install", "-y", "flathub", app_id],
                capture_output=True,
                text=True,
                timeout=300,
                shell=False,
            )
            if proc.returncode == 0 or self.find_emulator_binary(canonical_slug):
                return {
                    "ok": True,
                    "method": "flatpak",
                    "app_id": app_id,
                    "binary": str(self.find_emulator_binary(canonical_slug) or ""),
                }

        return {
            "ok": False,
            "manual_setup": True,
            "note": release.get("note") or "No automatic portable build for this host; download manually.",
            "website": release.get("website", ""),
        }

    def setup_system(
        self,
        platform_slug: str,
        *,
        quality: str = "recommended",
        prefer_standalone: bool | None = None,
        emulator_override: str | None = None,
        install_binary: bool = True,
        install_core: bool = True,
        fullscreen: bool = False,
        scanner: Callable[[Path], None] | None = None,
    ) -> dict[str, Any]:
        """One-click install and preconfigure an emulator/core for the requested system."""
        profile = presets.resolve_system(platform_slug)
        chosen_override = str(emulator_override or "").strip().lower() or None
        if chosen_override == "retroarch":
            use_standalone = False
        elif chosen_override:
            use_standalone = True
        else:
            use_standalone = (
                prefer_standalone
                if prefer_standalone is not None
                else (profile["preferred_mode"] == "standalone" or not profile.get("libretro_core"))
            )

        steps: list[dict[str, Any]] = []
        effective_emulator: str | None = None

        if use_standalone:
            emu_slug = chosen_override or profile.get("standalone_emulator") or ""
            effective_emulator = emu_slug
            if install_binary and emu_slug:
                install_res = self._install_emulator_latest(emu_slug, scanner=scanner)
                steps.append({"step": f"install:{emu_slug}", **install_res})
        else:
            effective_emulator = "retroarch"
            if install_binary:
                ra_res = self._install_emulator_latest("retroarch", scanner=scanner)
                steps.append({"step": "install:retroarch", **ra_res})
            if install_core and profile.get("libretro_core"):
                core_id = profile["libretro_core"]
                if not self.find_core_binary(core_id):
                    core_res = self.core_hub.install(core_id, scanner=scanner)
                    steps.append({"step": f"core:{core_id}", **core_res})
                else:
                    steps.append({"step": f"core:{core_id}", "ok": True, "already_installed": True})

        preset_res = presets.apply_preset(
            self.data_dir,
            profile["platform"],
            quality=quality,
            emulator_override=effective_emulator,
            fullscreen=fullscreen,
        )
        steps.append({"step": "apply_preset", "ok": True, "config_files": preset_res["config_files"]})

        readiness = self.system_readiness(profile["platform"])
        return {
            "ok": True,
            "platform": profile["platform"],
            "system_name": profile["system_name"],
            "emulator": effective_emulator,
            "steps": steps,
            "preset": preset_res,
            "readiness": readiness,
        }

    def build_launch_command(
        self,
        platform_slug: str,
        rom_path: Path | str,
        *,
        prefer_standalone: bool | None = None,
        fullscreen: bool | None = None,
        allowed_roots: list[Path] | None = None,
    ) -> dict[str, Any]:
        """Build an injection-safe argv list to launch a ROM with its configured emulator."""
        raw = str(rom_path or "").strip()
        if not raw or "\x00" in raw or ".." in Path(raw).parts:
            raise ValueError("Invalid ROM path")
        base = os.path.realpath(str(self.data_dir))
        norm_rom = os.path.normpath(os.path.realpath(os.path.expanduser(raw)))
        if not norm_rom.startswith(base + os.sep):
            raise ValueError("ROM path is outside configured ROMarr directories")
        parent_dir = Path(os.path.dirname(norm_rom))
        rom_name = os.path.basename(norm_rom)
        if not parent_dir.is_dir():
            raise FileNotFoundError(f"ROM file not found: {norm_rom}")
        matched = next(
            (p for p in parent_dir.iterdir() if p.name == rom_name and p.is_file() and not p.is_symlink()),
            None,
        )
        if matched is None:
            raise FileNotFoundError(f"ROM file not found: {norm_rom}")
        rom = matched

        profile = presets.resolve_system(platform_slug)
        canon = profile["platform"]
        receipt = self._read_system_receipt(canon) or {}
        use_standalone = (
            prefer_standalone
            if prefer_standalone is not None
            else (
                receipt.get("emulator", "") not in ("", "retroarch")
                if receipt
                else profile["preferred_mode"] == "standalone"
            )
        )
        want_fullscreen = bool(fullscreen) if fullscreen is not None else bool(receipt.get("fullscreen", False))

        if not use_standalone:
            ra_bin = self.find_emulator_binary("retroarch")
            core_bin = self.find_core_binary(profile.get("libretro_core", ""))
            if ra_bin and core_bin:
                cfg = self.tools_dir / "retroarch" / "romarr-retroarch.cfg"
                cmd = [str(ra_bin)]
                if cfg.is_file():
                    cmd.extend(["--appendconfig", str(cfg)])
                if want_fullscreen:
                    cmd.append("--fullscreen")
                cmd.extend(["-L", str(core_bin), str(rom)])
                return {
                    "emulator": "retroarch",
                    "core": profile.get("libretro_core", ""),
                    "config_path": str(cfg) if cfg.is_file() else "",
                    "cwd": str(ra_bin.parent),
                    "command": cmd,
                }
            if prefer_standalone is False:
                raise RuntimeError(
                    f"RetroArch or core '{profile.get('libretro_core')}' is not installed for {canon}. Run 1-Click Setup first."
                )

        emu_slug = profile.get("standalone_emulator", "")
        emu_bin = self.find_emulator_binary(emu_slug) if emu_slug else None
        if not emu_bin:
            raise RuntimeError(f"No emulator installed for {canon}. Run 1-Click Setup first.")

        preset_dir = self.tools_dir / "presets" / emu_slug
        cmd = [str(emu_bin)]
        if emu_slug == "dolphin":
            if (preset_dir / "User").is_dir():
                cmd.extend(["-u", str(preset_dir / "User")])
            cmd.extend(["-b", "-e", str(rom)])
        elif emu_slug == "pcsx2":
            if want_fullscreen:
                cmd.append("-fullscreen")
            cmd.extend(["-batch", "--", str(rom)])
        elif emu_slug == "duckstation":
            if want_fullscreen:
                cmd.append("-fullscreen")
            cmd.extend(["-batch", "--", str(rom)])
        elif emu_slug in ("dosbox-x", "dosbox-staging"):
            conf = preset_dir / "romarr-dosbox.conf"
            if conf.is_file():
                cmd.extend(["-conf", str(conf)])
            cmd.append(str(rom))
        elif emu_slug == "scummvm":
            conf = preset_dir / "romarr-scummvm.ini"
            if conf.is_file():
                cmd.extend(["--config", str(conf)])
            cmd.append(str(rom))
        else:
            cmd.append(str(rom))

        return {
            "emulator": emu_slug,
            "core": "",
            "config_path": str(preset_dir) if preset_dir.is_dir() else "",
            "cwd": str(emu_bin.parent),
            "command": cmd,
        }

    def launch_game(
        self,
        platform_slug: str,
        rom_path: Path | str,
        *,
        prefer_standalone: bool | None = None,
        fullscreen: bool | None = None,
        dry_run: bool = False,
        allowed_roots: list[Path] | None = None,
        on_launch=None,
        launch_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Launch a ROM file locally using its preconfigured emulator.

        `on_launch`, when given, receives the started process (used for
        Discord Rich Presence); its failure never affects the launch.
        """
        info = self.build_launch_command(
            platform_slug,
            rom_path,
            prefer_standalone=prefer_standalone,
            fullscreen=fullscreen,
            allowed_roots=allowed_roots,
        )
        if dry_run:
            return {"ok": True, "launched": False, "dry_run": True, **info}

        options = {"env": launch_env} if launch_env is not None else {}
        proc = subprocess.Popen(info["command"], cwd=info["cwd"], shell=False, **options)
        if on_launch is not None:
            try:
                on_launch(proc)
            except Exception:  # noqa: BLE001 - extras never fail a launch
                pass
        return {"ok": True, "launched": True, "dry_run": False, "pid": proc.pid, **info}
