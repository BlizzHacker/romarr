"""Tests for plugin-gated downloaders across all platforms and stripped Apple bundles."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from romarr import downloader_plugins, downloaders, hub

ROOT = Path(__file__).resolve().parent.parent


def test_has_download_plugin_accepts_downloader_core_plugins(monkeypatch):
    """Installing downloaders/hosters/usenet/mdm plugins unlocks downloads even with cores capability."""
    for slug in ("downloaders", "hosters", "usenet", "mdm"):
        plugin = SimpleNamespace(
            slug=slug,
            enabled=True,
            manifest=SimpleNamespace(capabilities={"cores": True}),
        )
        monkeypatch.setattr(hub, "_import", lambda: (None, object()))
        monkeypatch.setattr(hub, "_inspect_registry", lambda reg: ({slug: plugin}, []))
        assert hub.has_download_plugin() is True


def test_app_store_mode_loads_no_builtin_dl_modules_without_plugin(monkeypatch):
    monkeypatch.setattr(downloader_plugins, "_enabled_downloader_plugins", lambda: set())
    mods = downloader_plugins.load_client_modules(env={"ROMARR_APP_STORE_MODE": "1"})
    assert mods == []


def test_refresh_client_modules_unregisters_stale_adapters_when_disabled(monkeypatch):
    """Disabling downloaders in App Store mode unregisters modular dl_* client kinds."""
    monkeypatch.setattr(downloader_plugins, "_enabled_downloader_plugins", lambda: set())
    try:
        loaded = downloaders.refresh_client_modules(env={"ROMARR_APP_STORE_MODE": "1"})
        assert loaded == []
        assert "jdownloader" not in downloaders.CLIENT_TYPES
        assert "jdownloader" not in downloaders._MODULE_BUILDERS
    finally:
        # Restore normal non-App-Store registrations for subsequent tests.
        downloaders.refresh_client_modules(env={})
        assert "jdownloader" in downloaders.CLIENT_TYPES


def test_stripped_apple_bundle_boots_cleanly_without_any_dl_adapters(tmp_path):
    """ROMarr imports and boots cleanly when all modular dl_*.py adapters are absent."""
    stripped_pkg = tmp_path / "romarr"
    excluded = {f"{m}.py" for m in downloader_plugins.APPLE_EXCLUDED_MODULES}

    def _ignore(directory, names):
        ignored = [n for n in names if n == "__pycache__" or n.endswith(".pyc")]
        if Path(directory) == ROOT / "romarr":
            ignored.extend(n for n in names if n in excluded or n.startswith("dl_"))
        return ignored

    shutil.copytree(ROOT / "romarr", stripped_pkg, ignore=_ignore)
    for name in excluded:
        assert not (stripped_pkg / name).exists()

    probe = (
        "import romarr.app as app, romarr.downloader_plugins as dp; "
        "st = dp.status(); "
        "assert st['app_store_mode'] is True; "
        "assert st['builtin_engines_present'] is False; "
        "print('STRIPPED_BOOT_OK')"
    )
    env = {
        **dict(__import__("os").environ),
        "PYTHONPATH": str(tmp_path),
        "ROMARR_APP_STORE_MODE": "1",
    }
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Stripped boot failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "STRIPPED_BOOT_OK" in proc.stdout


def test_apple_prepare_script_excludes_all_dl_adapters():
    script = (ROOT / "scripts" / "apple" / "prepare_python.sh").read_text(encoding="utf-8")
    assert "--exclude 'dl_*.py'" in script
