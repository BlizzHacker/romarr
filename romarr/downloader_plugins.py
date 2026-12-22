"""Plugin-gated loader for ROMarr's modular download client adapters.

All modular download client adapters (``dl_*.py``) are tracked alongside the
standalone ROM Hub plugins (``downloaders``, ``hosters``, ``usenet``, ``mdm``).
ROM Hub plugins execute inside the sandboxed plugin boundary — ROMarr never
uses ``exec_module`` to run plugin source inside the server interpreter.

On Apple App Store builds (``ROMARR_APP_STORE_MODE=1`` or
``ROMARR_APPLE_STANDALONE=1``), ``dl_*.py`` adapters are physically excluded
from the application payload by ``scripts/apple/prepare_python.sh`` and never
registered unless a downloader plugin is enabled.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from types import ModuleType
from typing import Mapping

log = logging.getLogger(__name__)

#: ROM Hub plugin slugs that represent download / acquisition engines.
DOWNLOADER_PLUGIN_SLUGS: tuple[str, ...] = (
    "downloaders",
    "hosters",
    "usenet",
    "mdm",
)

#: Modular download client adapter names loaded dynamically into downloaders.CLIENT_TYPES.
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

#: Modular downloader adapter files excluded from Apple App Store bundles.
APPLE_EXCLUDED_MODULES: tuple[str, ...] = CLIENT_MODULE_NAMES


def is_app_store_build(env: Mapping[str, str] | None = None) -> bool:
    """True when running in App Store / Apple standalone mode without built-in downloaders."""
    src = os.environ if env is None else env
    for key in ("ROMARR_APP_STORE_MODE", "ROMARR_APPLE_STANDALONE", "ROMARR_DISABLE_DOWNLOADS"):
        if str(src.get(key, "")).strip().lower() in ("1", "true", "yes"):
            return True
    return False


def _enabled_downloader_plugins() -> set[str]:
    """Return slugs of installed and enabled ROM Hub downloader plugins."""
    try:
        from . import hub
        _, registry = hub._import()
        healthy, _ = hub._inspect_registry(registry)
        allowed = frozenset(DOWNLOADER_PLUGIN_SLUGS)
        return {
            slug for slug, plugin in healthy.items()
            if slug in allowed and getattr(plugin, "enabled", False) is True
        }
    except Exception:
        return set()


def _import_builtin_module(module_name: str) -> ModuleType | None:
    """Import an optional in-tree adapter module (explicit branches preserve static reachability)."""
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
        return None
    except ImportError:
        return None


def load_client_modules(*, env: Mapping[str, str] | None = None) -> list[ModuleType]:
    """Load available ``dl_*.py`` client adapter modules.

    In App Store mode without an enabled ``downloaders`` plugin, returns ``[]``.
    Never executes arbitrary plugin files inside the server interpreter.
    """
    if is_app_store_build(env) and "downloaders" not in _enabled_downloader_plugins():
        return []
    modules: list[ModuleType] = []
    for name in CLIENT_MODULE_NAMES:
        mod = _import_builtin_module(name)
        if mod is not None and hasattr(mod, "CLIENT_TYPES") and callable(getattr(mod, "build", None)):
            modules.append(mod)
    return modules


def status(*, env: Mapping[str, str] | None = None) -> dict:
    """Report downloader plugin installation state for UI and API callers."""
    enabled = _enabled_downloader_plugins()
    installed = [slug for slug in DOWNLOADER_PLUGIN_SLUGS if slug in enabled]
    missing = [slug for slug in DOWNLOADER_PLUGIN_SLUGS if slug not in enabled]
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
