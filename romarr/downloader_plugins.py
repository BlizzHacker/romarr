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
    "torrents",
)

#: Mapping from downloader plugin slug to the client kinds it unlocks in plugin-only mode.
PLUGIN_CLIENT_KINDS: dict[str, frozenset[str]] = {
    "downloaders": frozenset({
        "qbittorrent", "transmission", "deluge", "rtorrent", "aria2", "flood",
        "synology", "direct", "browser", "hub", "jdownloader", "pyload",
        "gopeed", "qnap", "rqbit", "tribler", "vuze", "biglybt", "utorrent",
        "freebox", "hadouken", "porla", "torrentblackhole",
        "usenetblackhole", "nzbvortex",
    }),
    "hosters": frozenset({
        "realdebrid", "alldebrid", "torbox", "premiumize", "debridlink",
        "linksnappy", "offcloud", "putio", "easydebrid", "highway", "megadebrid",
    }),
    "usenet": frozenset({"nzbget", "sabnzbd", "builtin_nzb", "usenetblackhole", "nzbvortex"}),
    "mdm": frozenset({"mdm_http", "mdm_torrent"}),
    "torrents": frozenset({
        "qbittorrent", "transmission", "deluge", "rtorrent", "aria2", "flood",
        "rqbit", "tribler", "vuze", "biglybt", "utorrent", "freebox",
        "hadouken", "porla", "torrentblackhole",
    }),
}

#: Rich catalog metadata returned by `/api/v1/downloaders/plugins` for UI cards.
DOWNLOADER_PLUGIN_CATALOG: tuple[dict, ...] = (
    {
        "slug": "downloaders",
        "name": "Download Clients",
        "summary": "External & desktop download adapters (qBittorrent, JDownloader 2, Transmission, Deluge, pyLoad, Gopeed, aria2, Direct HTTP).",
        "repo": "https://git.moveweight.com/BlizzHacker/rom-hub-downloaders",
        "clients": ["jdownloader", "qbittorrent", "transmission", "deluge", "pyload", "gopeed", "aria2", "direct"],
    },
    {
        "slug": "hosters",
        "name": "File Hosters & Debrid",
        "summary": "Debrid & direct file-host routes (Real-Debrid, AllDebrid, TorBox, Premiumize, EasyDebrid, MegaDebrid).",
        "repo": "https://git.moveweight.com/BlizzHacker/rom-hub-hosters",
        "clients": ["realdebrid", "alldebrid", "torbox", "easydebrid", "megadebrid", "premiumize"],
    },
    {
        "slug": "usenet",
        "name": "Usenet (NNTP / NZB)",
        "summary": "Pure-Python built-in NNTP/NZB engine plus NZBGet and SABnzbd.",
        "repo": "https://git.moveweight.com/BlizzHacker/rom-hub-usenet",
        "clients": ["nzbget", "sabnzbd", "builtin_nzb"],
    },
    {
        "slug": "mdm",
        "name": "Mister Download Manager",
        "summary": "Standalone multi-connection Direct HTTP & BitTorrent engine.",
        "repo": "https://git.moveweight.com/BlizzHacker/rom-hub-mdm",
        "clients": ["mdm_http", "mdm_torrent"],
    },
    {
        "slug": "torrents",
        "name": "Torrent & Magnet Routing",
        "summary": "Modular torrent & magnet delivery plugin with tracker health and selective collection routing.",
        "repo": "https://git.moveweight.com/BlizzHacker/rom-hub-torrents",
        "clients": ["qbittorrent", "transmission", "deluge", "rtorrent", "rqbit"],
    },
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
    """True when running in App Store / plugin-only mode without built-in downloaders."""
    src = os.environ if env is None else env
    for key in (
        "ROMARR_APP_STORE_MODE",
        "ROMARR_APPLE_STANDALONE",
        "ROMARR_DISABLE_DOWNLOADS",
        "ROMARR_PLUGIN_DOWNLOADERS_ONLY",
    ):
        if str(src.get(key, "")).strip().lower() in ("1", "true", "yes"):
            return True
    return False


def allowed_core_client_kinds(*, env: Mapping[str, str] | None = None) -> set[str] | None:
    """Return allowed client kinds in plugin-only mode, or ``None`` when unrestricted."""
    if not is_app_store_build(env):
        return None
    enabled = _enabled_downloader_plugins()
    allowed: set[str] = set()
    for slug in enabled:
        allowed.update(PLUGIN_CLIENT_KINDS.get(slug, ()))
    return allowed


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

    In App Store / plugin-only mode without an enabled downloader plugin, returns ``[]``.
    Never executes arbitrary plugin files inside the server interpreter.
    """
    enabled = _enabled_downloader_plugins()
    if is_app_store_build(env) and not (enabled & {"downloaders", "hosters", "torrents"}):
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
    plugin_only = is_app_store_build(env)
    packs = [
        {**pack, "installed": pack["slug"] in enabled}
        for pack in DOWNLOADER_PLUGIN_CATALOG
    ]
    return {
        "app_store_mode": plugin_only,
        "plugin_only_mode": plugin_only,
        "builtin_engines_present": builtin_engines_present,
        "installed_plugins": installed,
        "missing_plugins": missing,
        "plugin_slugs": list(DOWNLOADER_PLUGIN_SLUGS),
        "packs": packs,
        "plugin_backed": bool(installed),
    }
