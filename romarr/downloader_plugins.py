"""Plugin-first loader for ROMarr's modular download engines.

All standalone download adapters (``dl_*.py``), Usenet NNTP (``nntp.py``),
file hosters & debrid (``hosters.py``, ``premium_hosts.py``), and Mister
Download Manager (``mdm.py``) are published as standalone ROM Hub plugins
(``downloaders``, ``hosters``, ``usenet``, ``mdm``).

Resolution order:
1. If the user has installed and enabled the corresponding ROM Hub plugin
   under ``hub.HOME / "plugins"``, its module is loaded directly so plugin
   updates take effect immediately on every platform — including iOS/macOS
   App Store builds where built-in downloader engines are physically excluded
   from the application bundle.
2. Otherwise, when not running in App Store mode and the in-tree fallback
   module exists on disk, ROMarr falls back to ``romarr.<module_name>``.
3. When absent (for example on a stripped App Store bundle before the user
   installs a downloader plugin), callers receive ``None`` and degrade cleanly.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Mapping

log = logging.getLogger(__name__)

#: ROM Hub plugin slugs that provide download client / acquisition engines.
DOWNLOADER_PLUGIN_SLUGS: tuple[str, ...] = (
    "downloaders",
    "hosters",
    "usenet",
    "mdm",
)

#: Adapter module names loaded dynamically into downloaders.CLIENT_TYPES.
CLIENT_MODULE_NAMES: tuple[str, ...] = (
    "dl_tribler",
    "dl_rqbit",
    "dl_qnap",
    "dl_jdownloader",
    "dl_pyload",
    "dl_gopeed",
    "dl_easydebrid",
    "dl_highway",
    "dl_megadebrid",
)

#: Built-in downloader engine files excluded from App Store bundles.
APPLE_EXCLUDED_MODULES: tuple[str, ...] = (
    *CLIENT_MODULE_NAMES,
    "nntp",
    "hosters",
    "premium_hosts",
    "mdm",
    "arcade_punks",
)

_PLUGIN_PACKAGES: dict[str, str] = {
    "downloaders": "rom_hub_downloaders",
    "hosters": "rom_hub_hosters",
    "usenet": "rom_hub_usenet",
    "mdm": "rom_hub_mdm",
}


def is_app_store_build(env: Mapping[str, str] | None = None) -> bool:
    """True when running in App Store / Apple standalone mode without built-in downloaders."""
    src = os.environ if env is None else env
    for key in ("ROMARR_APP_STORE_MODE", "ROMARR_APPLE_STANDALONE", "ROMARR_DISABLE_DOWNLOADS"):
        if str(src.get(key, "")).strip().lower() in ("1", "true", "yes"):
            return True
    return False


def _enabled_plugin_root(slug: str) -> Path | None:
    """Return the installed root directory of an enabled ROM Hub plugin, or None."""
    try:
        from . import hub
        _, registry = hub._import()
        healthy, _ = hub._inspect_registry(registry)
        plugin = healthy.get(slug)
        if plugin is None or plugin.enabled is not True:
            return None
        root = getattr(plugin, "root", None) or getattr(plugin, "path", None)
        if root is None:
            candidate = Path(hub.HOME) / "plugins" / slug
            return candidate if candidate.is_dir() else None
        p = Path(root)
        return p if p.is_dir() else None
    except Exception:
        return None


def _load_file_as_module(module_file: Path, qualified_name: str, *, package: str = "romarr") -> ModuleType | None:
    """Load a Python source file as a module inside ``package``."""
    if not module_file.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location(qualified_name, str(module_file))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        mod.__package__ = package
        sys.modules[qualified_name] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception as exc:
        sys.modules.pop(qualified_name, None)
        log.warning("failed loading downloader plugin module %s from %s: %s", qualified_name, module_file, exc)
        return None


def _import_builtin_module(module_name: str) -> ModuleType | None:
    """Import an optional in-tree fallback module (explicit branches keep static reachability clear)."""
    try:
        if module_name == "dl_easydebrid":
            from . import dl_easydebrid as mod
            return mod
        if module_name == "dl_gopeed":
            from . import dl_gopeed as mod
            return mod
        if module_name == "dl_highway":
            from . import dl_highway as mod
            return mod
        if module_name == "dl_jdownloader":
            from . import dl_jdownloader as mod
            return mod
        if module_name == "dl_megadebrid":
            from . import dl_megadebrid as mod
            return mod
        if module_name == "dl_pyload":
            from . import dl_pyload as mod
            return mod
        if module_name == "dl_qnap":
            from . import dl_qnap as mod
            return mod
        if module_name == "dl_rqbit":
            from . import dl_rqbit as mod
            return mod
        if module_name == "dl_tribler":
            from . import dl_tribler as mod
            return mod
        return importlib.import_module(f"romarr.{module_name}")
    except ImportError:
        return None


def load_optional_module(
    module_name: str,
    *,
    plugin_slug: str = "downloaders",
    allow_builtin_fallback: bool = True,
    env: Mapping[str, str] | None = None,
) -> ModuleType | None:
    """Load a downloader module from an installed ROM Hub plugin first, then optional in-tree fallback."""
    plugin_root = _enabled_plugin_root(plugin_slug)
    if plugin_root is not None:
        pkg_dir = _PLUGIN_PACKAGES.get(plugin_slug, f"rom_hub_{plugin_slug.replace('-', '_')}")
        for candidate in (
            plugin_root / pkg_dir / f"{module_name}.py",
            plugin_root / f"{module_name}.py",
        ):
            mod = _load_file_as_module(candidate, f"romarr._plugin_{plugin_slug}_{module_name}")
            if mod is not None:
                return mod

    if not allow_builtin_fallback:
        return None
    if is_app_store_build(env) and module_name in CLIENT_MODULE_NAMES:
        return None
    return _import_builtin_module(module_name)


def load_client_modules(*, env: Mapping[str, str] | None = None) -> list[ModuleType]:
    """Load all available ``dl_*.py`` client adapter modules (plugin-first)."""
    modules: list[ModuleType] = []
    for name in CLIENT_MODULE_NAMES:
        mod = load_optional_module(name, plugin_slug="downloaders", env=env)
        if mod is not None and hasattr(mod, "CLIENT_TYPES") and callable(getattr(mod, "build", None)):
            modules.append(mod)
    return modules


def status(*, env: Mapping[str, str] | None = None) -> dict:
    """Report downloader plugin installation state for UI and API callers."""
    installed: list[str] = []
    missing: list[str] = []
    for slug in DOWNLOADER_PLUGIN_SLUGS:
        if _enabled_plugin_root(slug) is not None:
            installed.append(slug)
        else:
            missing.append(slug)
    romarr_dir = Path(__file__).resolve().parent
    builtin_engines_present = any((romarr_dir / f"{m}.py").is_file() for m in CLIENT_MODULE_NAMES)
    return {
        "app_store_mode": is_app_store_build(env),
        "builtin_engines_present": builtin_engines_present,
        "installed_plugins": installed,
        "missing_plugins": missing,
        "plugin_slugs": list(DOWNLOADER_PLUGIN_SLUGS),
        "plugin_backed": bool(installed),
    }
