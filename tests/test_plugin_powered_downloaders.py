"""Tests for plugin-powered downloaders across all platforms and stripped Apple bundles."""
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
    monkeypatch.setattr(downloader_plugins, "_enabled_plugin_root", lambda slug: None)
    mods = downloader_plugins.load_client_modules(env={"ROMARR_APP_STORE_MODE": "1"})
    assert mods == []


def test_installed_downloaders_plugin_dynamically_registers_clients_even_in_app_store_mode(
    tmp_path, monkeypatch
):
    """Installing rom-hub-downloaders dynamically loads and registers dl_*.py adapters at runtime."""
    pkg = tmp_path / "rom_hub_downloaders"
    pkg.mkdir()
    (pkg / "dl_jdownloader.py").write_text(
        'CLIENT_TYPES = {"jdownloader_plugin_test": {"label": "JD Plugin", "protocol": "direct", "fields": []}}\n'
        'def build(cfg, data_dir=None):\n'
        '    return {"kind": "jdownloader_plugin_test", "cfg": cfg}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        downloader_plugins,
        "_enabled_plugin_root",
        lambda slug: tmp_path if slug == "downloaders" else None,
    )
    try:
        loaded = downloaders.refresh_client_modules(env={"ROMARR_APP_STORE_MODE": "1"})
        assert "jdownloader_plugin_test" in loaded
        assert "jdownloader_plugin_test" in downloaders.CLIENT_TYPES
        assert downloaders._MODULE_BUILDERS["jdownloader_plugin_test"]({"x": 1})["kind"] == "jdownloader_plugin_test"
    finally:
        downloaders.CLIENT_TYPES.pop("jdownloader_plugin_test", None)
        downloaders._MODULE_BUILDERS.pop("jdownloader_plugin_test", None)


def test_stripped_apple_bundle_boots_cleanly_without_any_downloader_engines(tmp_path):
    """ROMarr imports and boots cleanly when all dl_*, nntp, hosters, premium_hosts, mdm, arcade_punks are absent."""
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
        "import os, romarr.app as app, romarr.downloader_plugins as dp; "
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


def test_apple_prepare_script_excludes_all_downloader_engines():
    script = (ROOT / "scripts" / "apple" / "prepare_python.sh").read_text(encoding="utf-8")
    for pattern in ("dl_*.py", "nntp.py", "hosters.py", "premium_hosts.py", "mdm.py", "arcade_punks.py"):
        assert f"--exclude '{pattern}'" in script
